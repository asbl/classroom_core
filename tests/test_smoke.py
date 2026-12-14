"""Smoke-Tests für eine frisch installierte Kopie des Pakets.

Ablauf wie in der README: Secrets in die Umgebung, Instanz provisionieren,
App mit `learning_lifespan` und `register_learning_routes` starten.
"""

import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_core import codes, db, instances
from classroom_core.config import Settings
from classroom_core.routes import register_learning_routes
from classroom_core.runtime import learning_lifespan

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
    monkeypatch.setenv("CODE_PEPPER", "test-pepper")
    monkeypatch.setenv("TEACHER_PASSWORD_HASH", "test-hash")
    monkeypatch.setenv("PUBLISH_KEY", "test-key")
    return tmp_path


def test_settings_ohne_secrets(monkeypatch):
    _clear_env(monkeypatch)
    with pytest.raises(RuntimeError, match="Fehlende Secrets"):
        Settings.from_env()


def test_code_roundtrip(tmp_path):
    database = db.connect(tmp_path / "test.sqlite3")
    try:
        code = codes.create_code(database, klasse="klasse-05", lerngruppe="5a", pepper="pepper",
                                 expires="2099-01-01", kind="einzeln", seal_key=b"schluessel")
        assert codes.is_valid_format(code)
        assert codes.verify_code(database, code, "pepper")["klasse"] == "klasse-05"
        assert codes.verify_code(database, code, "anderer-pepper") is None
        assert codes.verify_code(database, "AAAA-BBBB", "pepper") is None
    finally:
        database.close()


def test_lern_app(tmp_path, monkeypatch, env):
    settings = Settings.from_env()
    instances.provision(settings, tmp_path / "initial", split=False)
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "initial" / settings.product))
    settings = Settings.from_env()

    app = FastAPI(lifespan=learning_lifespan)
    app.state.settings = settings
    register_learning_routes(app)

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        assert client.get("/api/userstorage").status_code == 401
        headers = {"X-Code": codes.create_code(app.state.db, klasse="klasse-05", lerngruppe="5a",
                                               pepper=settings.code_pepper, expires="2099-01-01",
                                               kind="einzeln", seal_key=settings.seal_key)}
        klasse = codes.create_code(app.state.db, klasse="klasse-05", lerngruppe="5a",
                                   pepper=settings.code_pepper, expires="2099-01-01",
                                   kind="klasse", seal_key=settings.seal_key)
        assert client.get("/api/userstorage", headers={"X-Code": klasse}).status_code == 403
        assert client.get("/api/userstorage", headers=headers).json() == {"items": {}}
        assert client.put("/api/userstorage", headers=headers,
                          json={"key": "done", "value": {"addition": {"stars": 3}}}).json()["ok"]
        items = client.get("/api/userstorage", headers=headers).json()["items"]
        assert items["done"]["addition"]["stars"] == 3


def test_leere_instanz_wird_abgelehnt(tmp_path, monkeypatch, env):
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "leer"))
    with pytest.raises(RuntimeError, match="Separate Instanz fehlt"):
        instances.check_instance(Settings.from_env())
