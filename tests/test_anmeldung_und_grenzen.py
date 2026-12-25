"""Token-Rechte, Header mit Umlauten, Speichergrenzen und Bremse (Audit 2026-12-25)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_core import anmeldebremse, instances, mengen, userstorage
from classroom_core.codes import create_code
from classroom_core.config import Settings
from classroom_core.routes import register_learning_routes
from classroom_core.runtime import learning_lifespan


@pytest.fixture
def client(tmp_path, monkeypatch):
    for key, value in {"OM_PRODUCT": "classroom", "OM_DATA_DIR": str(tmp_path / "x"), "CODE_PEPPER": "pepper",
                       "TEACHER_PASSWORD_HASH": "x", "PUBLISH_KEY": "schreiben", "TEACHER_API_TOKEN": "lesen",
                       "STATISTIK_TOKEN": "summen", "OM_WEBROOT": str(tmp_path)}.items():
        monkeypatch.setenv(key, value)
    instances.provision(Settings.from_env(), tmp_path / "ziel", split=False)
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "ziel" / "classroom"))
    app = FastAPI(lifespan=learning_lifespan)
    app.state.settings, app.state.product = Settings.from_env(), "classroom"
    register_learning_routes(app)
    with TestClient(app, raise_server_exceptions=False, follow_redirects=False) as c:
        yield c


def _code(client, kind="einzeln"):
    s = client.app.state.settings
    return create_code(client.app.state.db, klasse="klasse-05", lerngruppe="5a", pepper=s.code_pepper, kind=kind,
                       expires="2999-01-01", seal_key=s.seal_key)


def test_lese_token_oeffnet_keine_klartextcodes(client):
    code = _code(client)
    antwort = client.get("/lehrkraft/code/1", headers={"Authorization": "Bearer lesen"})
    assert antwort.status_code == 303 and code not in antwort.text
    assert client.get("/lehrkraft/api/uebersicht", headers={"Authorization": "Bearer lesen"}).status_code == 200


def test_statistik_token_oeffnet_nur_die_statistik(client):
    for pfad in ("/lehrkraft/api/uebersicht", "/lehrkraft/export.json", "/lehrkraft/"):
        assert client.get(pfad, headers={"Authorization": "Bearer summen"}).status_code in (303, 401), pfad
    from classroom_core import teacher
    app = client.app

    @app.get("/statistik")
    async def statistik(request: teacher.Request):
        return teacher.api_statistik(request, app, fuer_classroom=True)
    for token, status in (("summen", 200), ("lesen", 200), ("schreiben", 401), ("", 401)):
        assert client.get("/statistik", headers={"Authorization": f"Bearer {token}"}).status_code == status, token


def test_umlaute_im_token_sind_kein_serverfehler(client):
    for methode, pfad in (("POST", "/api/admin/cleanup"), ("GET", "/api/admin/codes"), ("POST", "/api/releases/klasse-05"),
                          ("GET", "/lehrkraft/api/uebersicht")):
        assert client.request(methode, pfad, headers={b"Authorization": b"Bearer \xfc"}).status_code == 401, pfad


def test_userstorage_ist_begrenzt(client, monkeypatch):
    kopf = {"X-Code": _code(client)}
    stand = [client.put("/api/userstorage", json={"key": f"k{i}", "value": "x"}, headers=kopf).status_code for i in range(70)]
    assert stand.count(200) == userstorage.MAX_SCHLUESSEL and stand[-1] == 413
    assert client.put("/api/userstorage", json={"key": "k0", "value": "neu"}, headers=kopf).status_code == 200
    monkeypatch.setattr(userstorage, "MAX_GESAMT_BYTES", 100_000)
    voll = {"X-Code": _code(client)}
    stand = [client.put("/api/userstorage", json={"key": f"k{i}", "value": "ä" * 8000}, headers=voll).status_code for i in range(10)]
    assert 413 in stand and stand[0] == 200
    summe = client.app.state.db.execute("SELECT sum(length(CAST(value AS BLOB))) FROM user_storage WHERE code_id=2").fetchone()[0]
    assert summe <= userstorage.MAX_GESAMT_BYTES


def test_tagesgrenze_je_code(client, monkeypatch):
    monkeypatch.setattr(mengen, "EINZELN", 5000)
    kopf, anderer = {"X-Code": _code(client)}, {"X-Code": _code(client)}
    aussage = {"verb": {"id": "v"}, "object": {"id": "o"}, "context": {"x": "y" * 2000}}
    stand = [client.post("/xapi/statements", json=aussage | {"id": f"s{i}"}, headers=kopf).status_code for i in range(4)]
    assert stand == [200, 200, 429, 429]
    assert client.post("/xapi/statements", json=aussage | {"id": "a"}, headers=anderer).status_code == 200


def test_bremse_abbau_und_speicher():
    b, stufe = anmeldebremse.Bremse(), anmeldebremse.Stufe(2, 10, abbau=10)
    assert [b.fehlschlag("a", 0, stufe) for _ in range(5)] == [1, 2, 3, 4, 5]
    assert b.wartezeit("a", 0, stufe) == 8
    assert b.fehlschlag("a", 40, stufe) == 2 and b.wartezeit("a", 40, stufe) == 0
    for i in range(b.MAX_EINTRAEGE + 50):
        b.fehlschlag(f"k{i}", 100 + i / 1e6)
    assert len(b._eintraege) <= b.MAX_EINTRAEGE and "k0" not in b._eintraege


def test_ipv6_gilt_je_netz():
    assert anmeldebremse._netz("2001:db8:1:2::5") == anmeldebremse._netz("2001:db8:1:2:9::1")
    assert anmeldebremse._netz("2001:db8:1:3::5") != anmeldebremse._netz("2001:db8:1:2::5")
    assert anmeldebremse._netz("::ffff:192.0.2.1") == "192.0.2.1"
