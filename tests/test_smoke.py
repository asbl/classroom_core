"""Smoke-Tests für eine frisch installierte Kopie des Pakets.

Ablauf wie in der README: Secrets in die Umgebung, Instanz provisionieren,
App mit `learning_lifespan` und `register_learning_routes` starten.
"""

import os
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_core import classroom_basis, cleanup, codes, db, instances, stats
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


@pytest.mark.parametrize('product', ['material', 'classroom', 'courses'])
def test_lern_app(tmp_path, monkeypatch, env, product):
    monkeypatch.setenv('OM_PRODUCT', product)
    monkeypatch.setenv('TEACHER_API_TOKEN', 'test-token')
    monkeypatch.setenv('OM_WEBROOT', str(tmp_path / 'webroot'))
    settings = Settings.from_env()
    instances.provision(settings, tmp_path / "initial", split=False)
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "initial" / settings.product))
    settings = Settings.from_env()
    assert settings.release_root == settings.data_dir / "releases"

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
        assert client.put('/api/userstorage', headers={'X-Code': klasse},
                          json={'key': 'done', 'value': {}}).status_code == 403
        other = codes.create_code(app.state.db, klasse='klasse-06', lerngruppe='6a',
                                  pepper=settings.code_pepper, expires='2099-02-01',
                                  kind='einzeln', seal_key=settings.seal_key)
        assert client.get('/api/userstorage', headers={'X-Code': other}).json() == {'items': {}}
        event = {'id': 'first', 'v': 1, 'ts': 1, 'type': 'task', 'data': {'ok': True}}
        result = client.post('/api/events', headers=headers,
                             json={'events': [event, event, {}], 'receipts': True})
        assert result.json()['receipts'] == ['accepted', 'duplicate', 'rejected']
        assert app.state.db.execute('SELECT count(*) FROM events').fetchone() == (1,)
        rows = stats.code_rows(app.state.db, settings.webroot, klasse='klasse-05')
        assert sum(row['stats']['ok0'] for row in rows) == 1
        assert stats.code_rows(app.state.db, settings.webroot, klasse='klasse-06')[0]['stats']['n'] == 0
        token = {'Authorization': 'Bearer test-token'}
        assert client.get('/lehrkraft.css').headers['content-type'].startswith('text/css')
        for path in ('/lehrkraft/', '/lehrkraft/export.json', '/lehrkraft/export.csv'):
            assert client.get(path, headers=token, follow_redirects=False).status_code == 200
        assert client.get('/lehrkraft/codes', headers=token, follow_redirects=False).status_code == 303
        assert cleanup.cleanup_expired(app.state.db, '2099-01-02')['deleted_codes'] == 2
        assert client.get('/api/userstorage', headers=headers).status_code == 401
        assert client.get('/api/userstorage', headers={'X-Code': other}).status_code == 200
        assert app.state.db.execute('SELECT count(*) FROM events').fetchone() == (0,)
        assert app.state.db.execute('SELECT count(*) FROM user_storage').fetchone() == (0,)
        # event_id ist nur je Code eindeutig: dieselbe Event-ID unter einem anderen Code wird accepted
        again = client.post('/api/events', headers={'X-Code': other},
                            json={'events': [event], 'receipts': True})
        assert again.json()['receipts'] == ['accepted']


def test_auftraege_pro_lehrkraft(env):
    settings = Settings.from_env()
    with closing(db.connect(settings.database)) as database:
        for owner in (1, 2):
            database.execute("INSERT INTO classroom_lehrer(id, username, passwort_hash, created) "
                             "VALUES (?, ?, 'test', '2026-01-01')", (owner, f'test{owner}'))
            classroom_basis.create_auftrag(database, settings, lehrer_id=owner, titel=f'Kurs {owner}',
                                            modus='code', positionen=[], expires='2099-01-01')
        for owner in (1, 2):
            rows = classroom_basis.list_auftraege(database, owner)
            assert [row['titel'] for row in rows] == [f'Kurs {owner}']


def test_leere_instanz_wird_abgelehnt(tmp_path, monkeypatch, env):
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "leer"))
    with pytest.raises(RuntimeError, match="Separate Instanz fehlt"):
        instances.check_instance(Settings.from_env())


def test_asset_version_fuer_beide_image_namen(monkeypatch):
    from classroom_core.classroom_basis import asset_version

    for image in ("online-material", "classroom"):
        monkeypatch.setenv("OM_IMAGE", f"{image}:abcdef1234")
        assert asset_version() == "abcdef1234"
    monkeypatch.setenv("OM_IMAGE", "classroom:latest")
    assert asset_version() == "dev"
