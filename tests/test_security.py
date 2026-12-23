"""Security-Regressionstests für die Audit-Fixes (2026-12-14)."""

import os

import bcrypt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_core import instances, security
from classroom_core.config import Settings, parse_peer_apis
from classroom_core.lti_core import NonceStore
from classroom_core.routes import register_learning_routes
from classroom_core.runtime import learning_lifespan
from classroom_core.stats import load_manifest

SECRET_KEYS = ("CODE_PEPPER", "TEACHER_PASSWORD_HASH", "PUBLISH_KEY")


def _clear_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("OM_", "LTI_")) or key in SECRET_KEYS or key.endswith("_FILE"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def env(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("OM_PRODUCT", "material")
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OM_BASE_URL", "https://material.example.org")
    monkeypatch.setenv("CODE_PEPPER", "test-pepper")
    monkeypatch.setenv("TEACHER_PASSWORD_HASH", "test-hash")
    monkeypatch.setenv("PUBLISH_KEY", "test-key")
    return tmp_path


def _app(tmp_path, monkeypatch, env):
    settings = Settings.from_env()
    instances.provision(settings, tmp_path / "initial", split=False)
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "initial" / settings.product))
    app = FastAPI(lifespan=learning_lifespan)
    app.state.settings = Settings.from_env()
    register_learning_routes(app)
    return app


def test_lehrkraft_session(tmp_path, monkeypatch, env):
    password_hash = bcrypt.hashpw(b'test', bcrypt.gensalt(rounds=4))
    monkeypatch.setenv('TEACHER_PASSWORD_HASH', password_hash.decode())
    monkeypatch.setenv('OM_WEBROOT', str(tmp_path / 'webroot'))
    origin = 'https://material.example.org'
    with TestClient(_app(tmp_path, monkeypatch, env), base_url=origin, follow_redirects=False) as client:
        assert client.get('/lehrkraft/api/uebersicht').status_code == 401
        response = client.post('/lehrkraft/login', json={'password': 'test'}, headers={'Origin': origin})
        assert response.json() == {'ok': True}
        for page in ('', 'codes', 'foerder', 'loesungen', 'hervorheben', 'diagnose', 'feedback', 'vorschau'):
            assert client.get('/lehrkraft/' + page).status_code == 200, page
        assert client.get('/lehrkraft/api/uebersicht').status_code == 200
        assert client.post('/lehrkraft/logout', headers={'Origin': origin}).status_code == 303
        assert client.get('/lehrkraft/api/uebersicht').status_code == 401


def test_nonce_store_einmalig():
    store = NonceStore(ttl_seconds=300)
    assert store.consume("abc", now=1000.0) is True
    assert store.consume("abc", now=1001.0) is False
    assert store.consume("andere", now=1001.0) is True
    assert store.consume("abc", now=1000.0 + 301) is True  # nach TTL verfallen


def test_lti_erzwingt_https(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    for key, value in {"CODE_PEPPER": "p", "TEACHER_PASSWORD_HASH": "h", "PUBLISH_KEY": "k",
                       "OM_PRODUCT": "material", "OM_DATA_DIR": str(tmp_path),
                       "OM_BASE_URL": "http://material.example.org",
                       "LTI_STATE_KEY": "AAAA", "LTI_TOOL_KEY": "x", "LTI_SALT_CURRENT": "s",
                       "LTI_PLATFORMS": '{"https://moodle.example": {"client_id": "c",'
                                        ' "auth_login_url": "https://moodle.example/login",'
                                        ' "jwks_url": "https://moodle.example/jwks",'
                                        ' "deployment_ids": ["d1"]}}'}.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match="HTTPS"):
        Settings.from_env()
    monkeypatch.setenv("OM_BASE_URL", "https://material.example.org")
    assert Settings.from_env().lti_configured
    monkeypatch.setenv("OM_BASE_URL", "http://localhost:8000")
    assert Settings.from_env().lti_configured  # lokale Entwicklung ausgenommen
    monkeypatch.setenv("OM_BASE_URL", "http://localhost.evil.example")
    with pytest.raises(RuntimeError, match="HTTPS"):
        Settings.from_env()


def test_peer_apis_erzwingen_https_und_exakten_loopback():
    assert parse_peer_apis("lokal=http://127.0.0.1:8000")["lokal"] == "http://127.0.0.1:8000"
    for ungueltig in ("peer=http://localhost.evil.example", "peer=http://127.0.0.1.evil.example",
                      "peer=https://user:pw@example.org", "peer=https://example.org/?x=1"):
        with pytest.raises(RuntimeError, match="Peer-URL"):
            parse_peer_apis(ungueltig)


def test_client_key_ignoriert_x_real_ip_ohne_proxy_flag(monkeypatch):
    monkeypatch.delenv("OM_TRUST_PROXY", raising=False)

    class _Client:
        host = "10.9.9.9"

    class _Req:
        headers = {"x-real-ip": "1.2.3.4"}
        client = _Client()

    assert security.client_key(_Req()) == "10.9.9.9"
    monkeypatch.setenv("OM_TRUST_PROXY", "1")
    assert security.client_key(_Req()) == "1.2.3.4"


def test_csrf_origin_check_und_logout_post(tmp_path, monkeypatch, env):
    with TestClient(_app(tmp_path, monkeypatch, env)) as client:
        # fremde Origin bei POST -> 403 (auch mit gültigen Daten)
        response = client.post("/lehrkraft/login", data={"password": "x"},
                               headers={"Origin": "https://evil.example"})
        assert response.status_code == 403
        # eigene Origin -> normaler Verlauf (401 bei falschem Passwort)
        response = client.post("/lehrkraft/login", data={"password": "x"},
                               headers={"Origin": "https://material.example.org"})
        assert response.status_code == 401
        # Firefox sendet bei no-referrer „Origin: null“, aber Sec-Fetch-Site: same-origin
        response = client.post("/lehrkraft/login", data={"password": "x"},
                               headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
        assert response.status_code == 401
        response = client.post("/lehrkraft/login", data={"password": "x"},
                               headers={"Origin": "null", "Sec-Fetch-Site": "cross-site"})
        assert response.status_code == 403
        # Referer mit Pfad bzw. Origin mit explizitem Default-Port sind dieselbe Herkunft
        response = client.post("/lehrkraft/login", data={"password": "x"},
                               headers={"Referer": "https://material.example.org/lehrkraft/login"})
        assert response.status_code == 401
        response = client.post("/lehrkraft/login", data={"password": "x"},
                               headers={"Origin": "https://material.example.org:443"})
        assert response.status_code == 401
        # Origin "null" (Sandbox-Iframe) bleibt abgelehnt
        response = client.post("/lehrkraft/login", data={"password": "x"},
                               headers={"Origin": "null"})
        assert response.status_code == 403
        # Logout nur noch per POST
        assert client.get("/lehrkraft/logout").status_code == 405
        assert client.post("/classroom/logout").status_code == 404  # Route existiert nur im Frontend
        assert client.post("/lehrkraft/logout", follow_redirects=False).status_code == 303


def test_html_seiten_tragen_security_header(tmp_path, monkeypatch, env):
    with TestClient(_app(tmp_path, monkeypatch, env)) as client:
        response = client.get("/lehrkraft/login")
        assert response.status_code == 200
        assert response.headers["content-security-policy"].startswith("default-src 'self'")
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"


def test_load_manifest_prueft_klasse_und_pfad(tmp_path):
    webroot = tmp_path / "webroot"
    (webroot / "klasse-05").mkdir(parents=True)
    (webroot / "klasse-05" / "manifest.json").write_text('{"schema": 1}')
    assert load_manifest(webroot, "klasse-05") == {"schema": 1}
    assert load_manifest(webroot, "../etc") is None
    assert load_manifest(webroot, "klasse-5") is None
    assert load_manifest(webroot, "klasse-99") is None  # existiert nicht


def test_like_escape_sonderzeichen():
    from classroom_core.klasse import _like_escape
    assert _like_escape("a_b%c\\d") == "a\\_b\\%c\\\\d"
