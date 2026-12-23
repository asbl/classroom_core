"""Phase 3a: Host-Endpunkte des Player-Vertrags (Versuche, Events, Legacy-Rohdaten)."""

import hashlib
import json
import os
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_core import db, instances
from classroom_core.classroom_basis import create_auftrag, make_token, token_ablauf, upsert_pseudonym
from classroom_core.config import Settings
from classroom_core.routes import register_learning_routes
from classroom_core.runtime import learning_lifespan

SECRET_KEYS = ("CODE_PEPPER", "TEACHER_PASSWORD_HASH", "PUBLISH_KEY")
APP_HTML = b"<html><body>test-app</body></html>"


@pytest.fixture
def host(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("OM_", "LTI_")) or key in SECRET_KEYS or key.endswith("_FILE"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OM_PRODUCT", "classroom")
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CODE_PEPPER", "test-pepper")
    monkeypatch.setenv("TEACHER_PASSWORD_HASH", "test-hash")
    monkeypatch.setenv("PUBLISH_KEY", "test-key")
    webroot = tmp_path / "webroot"
    app_dir = webroot / "klasse-05" / "apps"
    app_dir.mkdir(parents=True)
    (app_dir / "a1_test.html").write_bytes(APP_HTML)
    kurs_dir = webroot / "klasse-05" / "kurse" / "oop-2026"
    kurs_dir.mkdir(parents=True)
    (kurs_dir / "index.html").write_bytes(b"<html>kurs</html>")
    (kurs_dir / "content.h5p").write_bytes(b"{}")
    monkeypatch.setenv("OM_WEBROOT", str(webroot))
    settings = Settings.from_env()
    instances.provision(settings, tmp_path / "initial", split=False)
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "initial" / "classroom"))
    settings = Settings.from_env()
    app = FastAPI(lifespan=learning_lifespan)
    app.state.settings = settings
    register_learning_routes(app)
    with TestClient(app) as client:
        database = client.app.state.db
        database.execute(
            "INSERT INTO classroom_lehrer(username, passwort_hash, created) VALUES ('admin', 'x', '2026-01-01')")
        database.commit()
        auftrag, _code = create_auftrag(
            database, settings, lehrer_id=1, titel="Test", modus="code",
            positionen=[{"klasse": "klasse-05", "stunde": "s1", "set": "s1", "url": "apps/a1_test.html",
                         "titel": "Test-App", "v": "7"},
                        {"klasse": "klasse-05", "stunde": "s1", "set": "s2", "url": "kurse/oop-2026/",
                         "titel": "OOP-Kurs"}],
            expires="2099-12-31")
        pid = upsert_pseudonym(database, auftrag["id"], "Testfuchs", "code")
        token = make_token(settings, auftrag["id"], "Testfuchs", token_ablauf(settings, auftrag["expires"]))
        yield client, settings, database, auftrag, {"Authorization": "Bearer " + token}, pid


def _attempt(client, auth, pos=0, href="/klasse-05/apps/a1_test.html"):
    res = client.post("/api/player/attempts", headers=auth, json={"pos": pos, "href": href})
    assert res.status_code == 200, res.text
    return res.json()


def test_attempt_legen(host):
    client, settings, database, auftrag, auth, pid = host
    launch = _attempt(client, auth)
    assert launch["protocol"] == "classroom.player/1"
    assert launch["material"]["player"] == "lernapp"
    assert launch["material"]["ref"]["sha256"] == hashlib.sha256(APP_HTML).hexdigest()
    assert launch["activity"]["material"] == launch["material"]["ref"]
    row = database.execute("SELECT pseudonym_id, activity_id FROM player_attempts WHERE attempt_id = ?",
                           (launch["attempt_id"],)).fetchone()
    assert row == (pid, f"{auftrag['id']}:0")
    # ohne Ticket 401, mit falschem href 400
    assert client.post("/api/player/attempts", json={"pos": 0, "href": "/klasse-05/apps/a1_test.html"}).status_code == 401
    assert client.post("/api/player/attempts", headers=auth,
                       json={"pos": 0, "href": "/klasse-05/apps/unbekannt.html"}).status_code == 400
    assert client.post("/api/player/attempts", headers=auth,
                       json={"pos": 9, "href": "/klasse-05/apps/a1_test.html"}).status_code == 400


def test_legacy_roundtrip_und_dedup(host):
    client, settings, database, auftrag, auth, pid = host
    launch = _attempt(client, auth)
    attempt_id = launch["attempt_id"]
    result = dict(type="ggs-lernapp-result", version=1, app="a1", mode="blitz", level=1,
                  correct=7, total=8, withHelp=1, errors={}, durationMs=5000)
    task = dict(v=1, id="e1", ts=1700000000, type="task",
                data=dict(task="a1-2", answer=[" geheim "], ok=True))
    body = {"attempt_id": attempt_id, "messages": [result, task]}
    antwort = client.post("/api/player/legacy", headers=auth, json=body).json()
    assert antwort == {"accepted": 3, "duplicate": 0, "rejected": 0}   # scored+completed+answered
    # erneutes Senden derselben Nachrichten bleibt idempotent
    antwort = client.post("/api/player/legacy", headers=auth, json=body).json()
    assert antwort == {"accepted": 0, "duplicate": 3, "rejected": 0}
    rows = database.execute(
        "SELECT event_id, type, data FROM player_events WHERE attempt_id = ? ORDER BY event_id",
        (attempt_id,)).fetchall()
    assert sorted(r[1] for r in rows) == ["answered", "completed", "scored"]
    assert "geheim" not in json.dumps([r[2] for r in rows])          # Rohantwort nie gespeichert
    scored = next(r for r in rows if r[1] == "scored")
    assert json.loads(scored[2]) == {"type": "scored", "earned": 7, "maximum": 8}


def test_events_und_fremder_versuch(host):
    client, settings, database, auftrag, auth, pid = host
    launch = _attempt(client, auth)
    attempt_id = launch["attempt_id"]
    event = dict(protocol="classroom.player/1", attempt_id=attempt_id, event_id="e9",
                 data={"type": "scored", "earned": 1, "maximum": 2})
    antwort = client.post("/api/player/events", headers=auth,
                          json={"attempt_id": attempt_id, "events": [event]}).json()
    assert antwort == {"accepted": 1, "duplicate": 0, "rejected": 0}
    # Kapazität nicht deklariert -> rejected; fremder Versuch -> 404
    bad = dict(event, event_id="e10", data={"type": "submitted"})
    assert client.post("/api/player/events", headers=auth,
                       json={"attempt_id": attempt_id, "events": [bad]}).json()["rejected"] == 1
    assert client.post("/api/player/events", headers=auth,
                       json={"attempt_id": "try-fremd", "events": [event]}).status_code == 404
    assert client.post("/api/player/legacy", headers=auth,
                       json={"attempt_id": "try-fremd", "messages": ["{}"]}).status_code == 404
    # ungültige Legacy-Nachricht zählt als rejected, beschädigt den Versuch nicht
    antwort = client.post("/api/player/legacy", headers=auth,
                          json={"attempt_id": attempt_id, "messages": ["kaputt", '{"v":1}']}).json()
    assert antwort["rejected"] == 2 and antwort["accepted"] == 0


def test_kurs_material_und_xapi(host):
    client, settings, database, auftrag, auth, pid = host
    launch = _attempt(client, auth, pos=1, href="/klasse-05/kurse/oop-2026/")
    assert launch["material"]["player"] == "h5p"
    assert launch["material"]["ref"]["material_id"] == "h5p:oop-2026"
    attempt_id = launch["attempt_id"]
    stmt = dict(id="s1", verb={"id": "http://adlnet.gov/expapi/verbs/completed"},
                object={"id": "https://h5p.test/kurse/oop-2026"}, result={"success": True})
    antwort = client.post("/api/player/xapi", headers=auth,
                          json={"attempt_id": attempt_id, "statements": [stmt, "kaputt"]}).json()
    assert antwort == {"accepted": 1, "duplicate": 0, "rejected": 1}
    row = database.execute("SELECT type, data FROM player_events WHERE attempt_id = ?",
                           (attempt_id,)).fetchone()
    assert row[0] == "completed" and json.loads(row[1])["passed"] is True
    # xAPI gegen einen lernapp-Versuch ist 400
    legacy_launch = _attempt(client, auth, href="/klasse-05/apps/a1_test.html")
    res = client.post("/api/player/xapi", headers=auth,
                       json={"attempt_id": legacy_launch["attempt_id"], "statements": [stmt]})
    assert res.status_code == 400


def test_attempt_href_muss_zur_position_passen(host):
    client, settings, database, auftrag, auth, pid = host
    # href einer anderen Position -> 400
    assert client.post("/api/player/attempts", headers=auth,
                       json={"pos": 0, "href": "/klasse-05/kurse/oop-2026/"}).status_code == 400
    # Katalog-Version v=7 landet in der Material-Version
    launch = _attempt(client, auth)
    assert launch["material"]["ref"]["version"] == "7"


def test_legacy_route_bleibt_fuer_andere_player_kompatibel(host):
    client, settings, database, auftrag, auth, pid = host
    launch = _attempt(client, auth, pos=1, href="/klasse-05/kurse/oop-2026/")
    result = dict(type="ggs-lernapp-result", version=1, app="a1", mode="blitz", level=1,
                  correct=1, total=1, withHelp=0, errors={}, durationMs=1)

    response = client.post("/api/player/legacy", headers=auth, json={
        "attempt_id": launch["attempt_id"], "messages": [result],
    })

    assert response.status_code == 200
    assert response.json() == {"accepted": 2, "duplicate": 0, "rejected": 0}


def test_nachrichtengroesse_begrenzt(host):
    client, settings, database, auftrag, auth, pid = host
    launch = _attempt(client, auth)
    gross = dict(type="ggs-lernapp-result", version=1, app="a1", correct=1, total=1,
                 withHelp=0, errors={}, durationMs=1, padding="x" * (20 * 1024))
    antwort = client.post("/api/player/legacy", headers=auth,
                          json={"attempt_id": launch["attempt_id"], "messages": [gross]}).json()
    assert antwort == {"accepted": 0, "duplicate": 0, "rejected": 1}


def test_cleanup_verwirft_nur_versuche_ohne_events(host):
    from datetime import datetime, timedelta, timezone
    from classroom_core.cleanup import cleanup_expired
    client, settings, database, auftrag, auth, pid = host
    alt = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
    # alter Versuch ohne Events + alter Versuch mit Event + frischer Versuch ohne Events
    database.execute("INSERT INTO player_attempts VALUES ('try-alt-leer', ?, '1:0', '{}', ?)",
                     (pid, alt))
    database.execute("INSERT INTO player_attempts VALUES ('try-alt-mit', ?, '1:0', '{}', ?)",
                     (pid, alt))
    database.execute("INSERT INTO player_events VALUES ('try-alt-mit', 'e1', 'started', '{}', ?)",
                     (alt,))
    launch = _attempt(client, auth)   # frischer Versuch ohne Events
    database.commit()
    ergebnis = cleanup_expired(database)
    assert ergebnis["deleted_player_attempts"] == 1
    verbleibend = {r[0] for r in database.execute("SELECT attempt_id FROM player_attempts")}
    assert "try-alt-leer" not in verbleibend
    assert "try-alt-mit" in verbleibend          # Lernstatistik bleibt erhalten
    assert launch["attempt_id"] in verbleibend   # frische Versuche bleiben


def test_attempt_bindet_query_und_embed(host):
    client, settings, database, _, _, _ = host
    auftrag, _ = create_auftrag(
        database, settings, lehrer_id=1, titel="Query", modus="code",
        positionen=[{"klasse": "klasse-05", "stunde": "s1", "set": "s1",
                     "url": "apps/a1_test.html?kompetenzen=1&modus=blitz",
                     "titel": "Test-App", "v": "7"}], expires="2099-12-31")
    upsert_pseudonym(database, auftrag["id"], "Queryfuchs", "code")
    token = make_token(settings, auftrag["id"], "Queryfuchs", token_ablauf(settings, auftrag["expires"]))
    auth = {"Authorization": "Bearer " + token}

    def status(href):
        return client.post("/api/player/attempts", headers=auth, json={"pos": 0, "href": href}).status_code

    assert status("/klasse-05/apps/a1_test.html?kompetenzen=1&modus=blitz") == 200
    assert status("/klasse-05/apps/a1_test.html?modus=blitz&embed=1&kompetenzen=1") == 200
    for href in (
            "/klasse-05/apps/a1_test.html?kompetenzen=2&modus=blitz",
            "/klasse-05/apps/a1_test.html?modus=blitz",
            "/klasse-05/apps/a1_test.html?kompetenzen=1&modus=blitz&embed=0",
            "/klasse-05/apps/a1_test.html?kompetenzen=1&kompetenzen=1&modus=blitz",
            "/klasse-05/apps/a1_test.html?kompetenzen=1&modus=blitz#cr=ticket",
            "https://classroom.example.org/klasse-05/apps/a1_test.html?kompetenzen=1&modus=blitz"):
        assert status(href) == 400, href
