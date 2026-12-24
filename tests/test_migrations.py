import re
import sqlite3
from contextlib import closing

import pytest

from classroom_core import db


def test_legacy_upgrade_keeps_progress(tmp_path):
    path = tmp_path / 'legacy.db'
    with closing(sqlite3.connect(path)) as legacy:
        schema = db.SCHEMA.replace('UNIQUE (auftrag_id, quelle, pseudonym)',
                                   'UNIQUE (auftrag_id, pseudonym)')
        # Altstand vor Deep Linking: Aufträge ohne lti_*-Spalten.
        schema = re.sub(r'(created TEXT NOT NULL),\n  lti_ref.*?\n\);', r'\1\n);', schema, flags=re.S)
        legacy.executescript('\n'.join(line for line in schema.splitlines()
                                       if line != '  lehrer_id INTEGER NOT NULL REFERENCES classroom_lehrer(id),'
                                       and not line.startswith(('  totp_counter ', '  event_id ', '  label ', '  version ', '  lti_'))))
        legacy.executescript("""
            INSERT INTO classroom_lehrer(id, username, passwort_hash, created, rolle)
                VALUES (1, 'admin', 'test', '2026', 'admin');
            INSERT INTO classroom_auftraege VALUES (1, 'hash', 'Test', 'code', '[]', '2099', '2026');
            INSERT INTO classroom_pseudonyme VALUES (1, 1, 'Test', 'code', '2026');
            INSERT INTO classroom_fortschritt VALUES (1, 0, 'erledigt', '{}', '2026');
        """)
    for attempt in range(2):
        with closing(db.connect(path)) as database:
            assert database.execute('PRAGMA user_version').fetchone() == (len(db.MIGRATIONS),)
            assert database.execute('PRAGMA foreign_keys').fetchone() == (1,)
            assert database.execute('SELECT status FROM classroom_fortschritt').fetchone() == ('erledigt',)
            assert database.execute('SELECT totp_counter FROM classroom_lehrer').fetchone() == (-1,)
            assert database.execute('SELECT lehrer_id FROM classroom_auftraege').fetchone() == (1,)
            database.execute('SELECT event_id FROM events')
            database.execute('SELECT label FROM codes')
            database.execute('SELECT version FROM events')
            database.execute('SELECT lti_ref, lti_memberships_url FROM classroom_auftraege')
            database.execute('SELECT foerder_id FROM foerder_empfaenger')
            database.execute('SELECT token_hash FROM classroom_sessions')
            if not attempt:
                database.execute("INSERT INTO classroom_pseudonyme VALUES (2, 1, 'Test', 'lti', '2026')")
                database.commit()
            else:
                assert database.total_changes == 0
                assert database.execute('SELECT count(*) FROM classroom_pseudonyme').fetchone() == (2,)


def test_failed_upgrade_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / 'failed.db'

    def fail(database):
        database.execute('CREATE TABLE incomplete(id INTEGER)')
        raise RuntimeError('Abbruch')

    monkeypatch.setattr(db, 'MIGRATIONS', (*db.MIGRATIONS, fail))
    with pytest.raises(RuntimeError, match='Abbruch'):
        db.connect(path)
    with closing(sqlite3.connect(path)) as database:
        assert database.execute('PRAGMA user_version').fetchone() == (0,)
        assert not database.execute('SELECT name FROM sqlite_master').fetchall()


def test_migration_3_ersetzt_globalen_event_index(tmp_path):
    """Altbestand mit globalem UNIQUE(event_id) (Schema <= 2) -> UNIQUE(code_id, event_id)."""
    path = tmp_path / 'alt.db'
    with closing(sqlite3.connect(path)) as alt:
        alt.executescript(db.SCHEMA)
        alt.execute("CREATE UNIQUE INDEX idx_events_event_id ON events(event_id)")
        alt.execute("PRAGMA user_version=2")
        alt.commit()
    with closing(db.connect(path)) as database:
        assert database.execute('PRAGMA user_version').fetchone() == (len(db.MIGRATIONS),)
        sql = database.execute("SELECT sql FROM sqlite_master WHERE name='idx_events_event_id'").fetchone()[0]
        assert 'code_id, event_id' in sql


def test_plugin_upgrade_auf_kopie_mit_bestandsdaten(tmp_path, monkeypatch):
    """Von v5 über eine belegte v6 zur neuen Fremdschlüsselregel."""
    path = tmp_path / "kopie.db"
    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:5])
        with closing(db.connect(tmp_path / "bestand.db")) as bestand:
            bestand.execute("""INSERT INTO classroom_lehrer
                (id, username, passwort_hash, created, rolle)
                VALUES (42, 'admin', 'test', '2026', 'admin')""")
            bestand.commit()
            with closing(sqlite3.connect(path)) as kopie:
                bestand.backup(kopie)

    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:6])
        with closing(db.connect(path)) as alt:
            alt.execute("""INSERT INTO classroom_plugins VALUES
                (17, 'demo', 'Demo', '1', 'https://example.org/manifest',
                 'https://example.org/api', 'https://example.org/',
                 '["status"]', 'verschluesselt', 42, '2026')""")
            alt.commit()
            vorher = alt.execute("SELECT * FROM classroom_plugins").fetchall()

    with closing(db.connect(path)) as neu:
        # Migration 23 ergänzt nur die leere Repository-Spalte.
        assert neu.execute("SELECT * FROM classroom_plugins").fetchall() == [(*z, "") for z in vorher]
        neu.execute("DELETE FROM classroom_lehrer WHERE id=42")
        neu.commit()
    with closing(db.connect(path)) as neu:
        assert neu.execute("SELECT id, lehrer_id FROM classroom_plugins").fetchall() == [(17, None)]
        assert not neu.execute("PRAGMA foreign_key_check").fetchall()
        assert neu.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    with closing(sqlite3.connect(tmp_path / "bestand.db")) as bestand:
        assert bestand.execute("PRAGMA user_version").fetchone() == (5,)
        assert bestand.execute("SELECT id FROM classroom_lehrer").fetchall() == [(42,)]


def test_migration_8_ergaenzt_views_und_erhaelt_bestand(tmp_path, monkeypatch):
    path = tmp_path / "vor-views.db"
    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:7])
        with closing(db.connect(path)) as alt:
            alt.execute("INSERT INTO classroom_lehrer(id, username, passwort_hash, created, rolle)"
                        " VALUES (7, 'bestand', 'test', '2026-01-01', 'lehrer')")
            alt.commit()
            assert alt.execute("PRAGMA user_version").fetchone() == (7,)
    with closing(db.connect(path)) as database:
        assert database.execute("PRAGMA user_version").fetchone() == (len(db.MIGRATIONS),)
        assert database.execute("SELECT username FROM classroom_lehrer WHERE id=7").fetchone() == ("bestand",)
        spalten = {row[1] for row in database.execute("PRAGMA table_info(classroom_views)")}
        assert {"lehrer_id", "kind", "scope", "release_id"} <= spalten
        assert not database.execute("PRAGMA foreign_key_check").fetchall()


def test_future_version_rejected(tmp_path):
    path = tmp_path / 'future.db'
    with closing(sqlite3.connect(path)) as database:
        database.execute('PRAGMA user_version=999')
    with pytest.raises(RuntimeError, match='999'):
        db.connect(path)


def test_migration_9_uebernimmt_bisherige_view_als_entwurf(tmp_path, monkeypatch):
    path = tmp_path / "v8.db"
    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:8])
        with closing(db.connect(path)) as old, old:
            old.execute("""INSERT INTO classroom_lehrer(id, username, passwort_hash, created)
                           VALUES (7, 'bestand', 'x', '2026')""")
            old.execute("""INSERT INTO classroom_views VALUES
                           (3, 7, 'course', 'Kurs', 'oop', ?, '2026', '2026')""", ("a" * 64,))
    with closing(db.connect(path)) as new:
        assert new.execute("SELECT id, lehrer_id, release_id, public_id FROM classroom_views").fetchone() == (
            3, 7, "a" * 64, None)
        assert not new.execute("SELECT * FROM classroom_view_access").fetchall()


def test_migration_10_erhaelt_oeffentliche_ansicht_und_freigabe(tmp_path, monkeypatch):
    path = tmp_path / "v9.db"
    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:9])
        with closing(db.connect(path)) as old, old:
            old.execute("""INSERT INTO classroom_lehrer(id, username, passwort_hash, created)
                           VALUES (7, 'bestand', 'x', '2026')""")
            old.execute("""INSERT INTO classroom_views VALUES
                           (12, 7, 'course', 'Kurs', 'oop', ?, '2026', '2026', 'link')""", ("a" * 64,))
            old.execute("INSERT INTO classroom_view_access VALUES (7, 'course', 'oop', 'publish')")
    with closing(db.connect(path)) as new:
        assert new.execute("SELECT id, public_id, revision FROM classroom_views").fetchone() == (12, "link", 1)
        assert new.execute("SELECT permission FROM classroom_view_access").fetchone() == ("publish",)
        new.execute("DELETE FROM classroom_views")
        cursor = new.execute("""INSERT INTO classroom_views
            (lehrer_id, kind, name, scope, release_id, created, updated)
            VALUES (7, 'course', 'Kurs', 'oop', ?, '2026', '2026')""", ("b" * 64,))
        assert cursor.lastrowid > 12
        assert not new.execute("PRAGMA foreign_key_check").fetchall()


def test_migration_12_trennt_veroeffentlichung_und_stabile_public_id(tmp_path, monkeypatch):
    path = tmp_path / "v11.db"
    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:11])
        with closing(db.connect(path)) as old, old:
            old.execute("""INSERT INTO classroom_lehrer(id, username, passwort_hash, created)
                           VALUES (7, 'bestand', 'x', '2026')""")
            old.execute("""INSERT INTO classroom_views
                (id, lehrer_id, kind, name, scope, release_id, created, updated, public_id)
                VALUES (12, 7, 'material', 'Öffentlich', 'klasse-05', ?, '2026', '2026', 'link')""",
                       ("a" * 64,))
            old.execute("""INSERT INTO classroom_views
                (id, lehrer_id, kind, name, scope, release_id, created, updated)
                VALUES (13, 7, 'material', 'Entwurf', 'klasse-06', ?, '2026', '2026')""",
                       ("b" * 64,))
    with closing(db.connect(path)) as new:
        assert new.execute(
            "SELECT id, public_id, published FROM classroom_views ORDER BY id").fetchall() == [
                (12, "link", 1), (13, None, 0),
            ]


def test_lerngruppen_upgrade_und_auftragsbindung(tmp_path, monkeypatch):
    from classroom_core import gruppen
    path = tmp_path / 'klasse.db'
    with monkeypatch.context() as mp:
        mp.setattr(db, 'MIGRATIONS', db.MIGRATIONS[:13])
        with closing(db.connect(path)) as old:
            old.execute("""INSERT INTO classroom_lehrer(id,username,passwort_hash,created,rolle)
                           VALUES(1,'admin','test','2026','admin')""")
            old.execute("""INSERT INTO classroom_auftraege(id,lehrer_id,code_hash,titel,positionen,expires,created)
                           VALUES(1,1,'hash','Test','[]','2099','2026')""")
    with closing(db.connect(path)) as conn:
        for table in gruppen.TABELLEN:
            assert not conn.execute(f'SELECT * FROM {table}').fetchall()
        conn.execute("INSERT INTO classroom_gruppen(lehrer_id,name) VALUES(1,'6a')")
        conn.execute("INSERT INTO classroom_gruppenauftraege(auftrag,gruppe) VALUES(1,1)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM classroom_gruppen")
        conn.execute("DELETE FROM classroom_auftraege")
        assert not conn.execute("SELECT * FROM classroom_gruppenauftraege").fetchall()
        conn.execute("DELETE FROM classroom_gruppen")
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_upgrade_13_bestehende_auftraege_bleiben_ohne_portal(tmp_path, monkeypatch):
    from classroom_core import gruppen
    path = tmp_path / 'unterricht.db'
    with monkeypatch.context() as mp:
        mp.setattr(db, 'MIGRATIONS', db.MIGRATIONS[:14])
        with closing(db.connect(path)) as old:
            old.execute("""INSERT INTO classroom_lehrer(id,username,passwort_hash,created,rolle)
                           VALUES(1,'admin','test','2026','admin')""")
            old.execute("""INSERT INTO classroom_auftraege(id,lehrer_id,code_hash,titel,positionen,expires,created)
                           VALUES(1,1,'hash','Test','[]','2099','2026')""")
            old.execute("INSERT INTO classroom_gruppen(lehrer_id,name) VALUES(1,'6a')")
            old.execute("INSERT INTO classroom_gruppenauftraege(auftrag,gruppe) VALUES(1,1)")
            old.execute("""INSERT INTO classroom_mitglieder(gruppe,kuerzel,code_hash,ticket)
                           VALUES(1,'Fuchs','hash','ticket')""")
    with closing(db.connect(path)) as conn:
        for table in gruppen.UNTERRICHT:
            assert not conn.execute(f'SELECT * FROM {table}').fetchall()
        assert conn.execute("SELECT auftrag FROM classroom_gruppenauftraege").fetchall() == [(1,)]
        conn.execute("INSERT INTO classroom_portal VALUES('probe',1,123)")
        conn.execute("INSERT INTO classroom_archiv VALUES(1)")
        assert not conn.execute("SELECT * FROM classroom_portal").fetchall()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_upgrade_14_text_bleibt_ohne_dateifreigabe(tmp_path, monkeypatch):
    from classroom_core import gruppen
    path = tmp_path / 'unterricht.db'
    with monkeypatch.context() as mp:
        mp.setattr(db, 'MIGRATIONS', db.MIGRATIONS[:15])
        with closing(db.connect(path)) as old:
            old.execute("""INSERT INTO classroom_lehrer(id,username,passwort_hash,created,rolle)
                           VALUES(1,'admin','test','2026','admin')""")
            old.execute("""INSERT INTO classroom_auftraege(id,lehrer_id,code_hash,titel,positionen,expires,created)
                           VALUES(1,1,'hash','Test','[]','2099','2026')""")
            old.execute("INSERT INTO classroom_gruppen(lehrer_id,name) VALUES(1,'6a')")
            old.execute("INSERT INTO classroom_gruppenauftraege(auftrag,gruppe) VALUES(1,1)")
            old.execute("INSERT INTO classroom_mitglieder(gruppe,kuerzel) VALUES(1,'Igel')")
            old.execute("INSERT INTO classroom_ausgaben VALUES(1,0,1,'','Frage','')")
            old.execute("INSERT INTO classroom_abgaben VALUES(1,1,'Text','2026','Gut',2)")
    with closing(db.connect(path)) as conn:
        for table in gruppen.ABGABE_SYNC:
            assert not conn.execute(f'SELECT * FROM {table}').fetchall()
        assert conn.execute("SELECT antwort,rueckmeldung FROM classroom_abgaben").fetchone() == ('Text', 'Gut')
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO classroom_dateien VALUES(1,1,'test.txt',x'41')")
        conn.execute("INSERT INTO classroom_dateiaufgaben VALUES(1)")
        conn.execute("INSERT INTO classroom_dateien VALUES(1,1,'test.txt',x'41')")
        conn.execute("DELETE FROM classroom_auftraege")
        assert not conn.execute("SELECT * FROM classroom_dateien").fetchall()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_upgrade_15_lernstand_mitglied(tmp_path, monkeypatch):
    path = tmp_path / 'gruppe.db'
    with monkeypatch.context() as mp:
        mp.setattr(db, 'MIGRATIONS', db.MIGRATIONS[:16])
        with closing(db.connect(path)) as old:
            old.execute("""INSERT INTO classroom_lehrer(id,username,passwort_hash,created,rolle)
                           VALUES(1,'admin','test','2026','admin')""")
            old.execute("INSERT INTO classroom_gruppen(lehrer_id,name) VALUES(1,'6a')")
            old.execute("INSERT INTO classroom_mitglieder(gruppe,kuerzel) VALUES(1,'Igel')")
    with closing(db.connect(path)) as conn:
        sql = """INSERT INTO classroom_lernstand5
            (mitglied,datum,subtraktion,multiplikation,division,operationen,zahlen)
            VALUES(1,'2026-09-10',1,2,3,14,?)"""
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, (15,))
        conn.execute(sql, (0,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, (1,))
        conn.execute("DELETE FROM classroom_gruppen")
        assert not conn.execute("SELECT * FROM classroom_lernstand5").fetchall()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_unversionierter_gruppenbestand_behaelt_lernstand(tmp_path):
    path = tmp_path / 'alt.db'
    with closing(db.connect(path)) as old:
        old.execute("""INSERT INTO classroom_lehrer(id,username,passwort_hash,created,rolle)
                       VALUES(1,'admin','test','2026','admin')""")
        old.execute("INSERT INTO classroom_gruppen(lehrer_id,name) VALUES(1,'5a')")
        old.execute("INSERT INTO classroom_mitglieder(gruppe,kuerzel) VALUES(1,'Igel')")
        old.execute("""INSERT INTO classroom_lernstand5
            (mitglied,datum,subtraktion,multiplikation,division,operationen,zahlen)
            VALUES(1,'2026-09-10',1,2,3,14,9)""")
        old.execute("PRAGMA user_version=0")
    with closing(db.connect(path)) as conn:
        assert conn.execute("SELECT mitglied,zahlen FROM classroom_lernstand5").fetchall() == [(1, 9)]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_bestand_mit_kompetenztests_erhaelt_gruppen(tmp_path, monkeypatch):
    """Auf dem Live-Stand ist Migration 13 die Versuchstabelle; Gruppen müssen danach folgen."""
    from classroom_core import gruppen
    path = tmp_path / "live.db"
    with monkeypatch.context() as mp:
        mp.setattr(db, "MIGRATIONS", db.MIGRATIONS[:13])
        with closing(db.connect(path)) as old:
            old.execute("INSERT INTO kompetenztest_attempts VALUES('a','teacher:1','m','[]',1,1,2,0)")
    with closing(db.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (len(db.MIGRATIONS),)
        assert conn.execute("SELECT attempt_id FROM kompetenztest_attempts").fetchall() == [("a",)]
        for table in gruppen.TABELLEN:
            assert not conn.execute(f"SELECT * FROM {table}").fetchall()
