"""Query-Grenzen und Verhaltensgleichheit der gebündelten Statistikauswertungen."""

import json
from contextlib import closing

import pytest

from classroom_core import db as datenbank
from classroom_core import lernstatistik, rueckmeldungen, stats


class CountingConnection:
    def __init__(self, db):
        self.db = db
        self.queries = []

    def execute(self, sql, parameters=()):
        self.queries.append(sql)
        return self.db.execute(sql, parameters)


@pytest.fixture
def code_db(tmp_path, monkeypatch):
    monkeypatch.setattr(stats, "load_manifest", lambda reader, name: {"stunden": []})
    with closing(datenbank.connect(tmp_path / "codes.db")) as db:
        db.executescript("""
            INSERT INTO codes(id,hash,label,klasse,lerngruppe,expires,created,kind,revoked) VALUES
              (1,'h1','A','klasse-05','5a','2099-01-01','2026','einzeln',0),
              (2,'h2','B','klasse-05','5b','2099-01-01','2026','einzeln',0),
              (3,'h3','C','klasse-05','5c','2099-01-01','2026','einzeln',1),
              (4,'h4','D','klasse-06','6a','2099-01-01','2026','klasse',0);
            INSERT INTO events(code_id,ts,received,type,set_id,stunde,data) VALUES
              (1,10,'2026','task','s1','std-1','{"ok":true,"hint":0,"ms":100}'),
              (1,11,'2026','session',NULL,NULL,'{}'),
              (2,12,'2026','task','s1','std-1','{"ok":false,"hint":0,"ms":200}'),
              (3,13,'2026','task','s1','std-1','{"ok":true,"hint":0,"ms":300}'),
              (4,14,'2026','task','s1','std-1','{"ok":true,"hint":1,"ms":400}');
        """)
        yield db


def test_code_rows_bundles_events_without_changing_code_filter(code_db):
    db = CountingConnection(code_db)
    rows = stats.code_rows(db, None)
    assert len(db.queries) == 2
    assert [row["id"] for row in rows] == [1, 2, 3, 4]
    assert rows[2]["revoked"] is True and rows[2]["stats"]["n"] == 1
    assert rows[0]["stats"]["logins"] == 1

    db.queries.clear()
    rows = stats.code_rows(db, None, "klasse-05")
    assert len(db.queries) == 2
    assert [row["id"] for row in rows] == [1, 2, 3]


def test_set_overview_bundles_tasks_and_keeps_revoked_filter(code_db):
    db = CountingConnection(code_db)
    rows = stats.set_overview(db, None)
    assert len(db.queries) == 3  # Codes, Events und UserStorage
    assert sum(row["n"] for row in rows) == 3  # der revoked Code 3 fehlt

    db.queries.clear()
    rows = stats.set_overview(db, None, "klasse-05")
    assert len(db.queries) == 3
    assert sum(row["n"] for row in rows) == 2
    assert {row["klasse"] for row in rows} == {"klasse-05"}


@pytest.fixture
def auftrag_db(tmp_path):
    with closing(datenbank.connect(tmp_path / "auftraege.db")) as db:
        positionen = json.dumps([{
            "klasse": "klasse-05", "stunde": "std-1", "set": "s1",
            "titel": "Übung", "v": "v1",
        }])
        db.execute("INSERT INTO classroom_lehrer(id,username,passwort_hash,created) VALUES(1,'admin','x','2026')")
        for ident in (1, 2, 3):
            db.execute("""INSERT INTO classroom_auftraege
                (id,lehrer_id,code_hash,titel,modus,positionen,expires,created)
                VALUES(?,?,?,?, 'code',?,'2099-01-01','2026-01-01T00:00:00+00:00')""",
                       (ident, 1, f"hash{ident}", f"Auftrag {ident}", positionen))
            db.execute("INSERT INTO classroom_pseudonyme(id,auftrag_id,pseudonym,quelle,created) "
                       "VALUES(?,?, 'Fuchs','code','2026')", (ident, ident))
            db.execute("""INSERT INTO classroom_runden(pseudonym_id,pos,runde,erstellt,daten)
                VALUES(?,0,'runde',?,?)""", (ident, f"2026-01-0{ident}T10:00:00+00:00", json.dumps({
                    "bearbeitet": 4, "selbst": 2, "geloest": 3, "falsch": 1,
                    "fehler": {"TYP": 1}, "ms": 400, "wiederholungen": 1,
                })))
            db.execute("""INSERT INTO classroom_fortschritt(pseudonym_id,pos,status,zaehler,updated)
                VALUES(?,0,'erledigt','{}','2026-01-01T10:00:00+00:00')""", (ident,))
            db.execute("""INSERT INTO classroom_feedback(pseudonym_id,pos,wert,kommentar,grund)
                VALUES(?,0,'hilfreich','Hinweis','technik')""", (ident,))
        yield db


def test_auftragsgruppen_mit_puffer_entspricht_einzelabfragen(auftrag_db):
    expected = {}
    for ident in (1, 2, 3):
        positionen = json.loads(auftrag_db.execute(
            "SELECT positionen FROM classroom_auftraege WHERE id=?", (ident,)).fetchone()[0])
        expected[ident] = lernstatistik.auftragsgruppen(auftrag_db, ident, positionen, lokal=True)
    runden, fortschritt = lernstatistik.auftragsdaten(auftrag_db)
    for ident in (1, 2, 3):
        positionen = json.loads(auftrag_db.execute(
            "SELECT positionen FROM classroom_auftraege WHERE id=?", (ident,)).fetchone()[0])
        actual = lernstatistik.auftragsgruppen(
            auftrag_db, ident, positionen, lokal=True,
            runden=runden.get(ident, ()), fortschritt=fortschritt.get(ident, ()))
        assert actual == expected[ident]


def test_classroom_export_query_count_is_independent_of_auftraege(auftrag_db):
    db = CountingConnection(auftrag_db)
    result = lernstatistik.classroom_export(db)
    assert len(result["pro_set"]) == 3
    assert len(db.queries) == 6  # Aufträge, zwei Puffer und drei Export-Kennzahlen


def test_rueckmeldungen_auftraege_use_one_buffer(auftrag_db):
    db = CountingConnection(auftrag_db)
    daten = {}
    rueckmeldungen._auftraege(db, daten, lehrer=1)
    assert len(db.queries) == 3  # Aufträge, Runden und Fortschritt
    assert len(daten) == 1
