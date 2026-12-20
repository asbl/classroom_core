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
        assert neu.execute("SELECT * FROM classroom_plugins").fetchall() == vorher
        neu.execute("DELETE FROM classroom_lehrer WHERE id=42")
        neu.commit()
    with closing(db.connect(path)) as neu:
        assert neu.execute("SELECT id, lehrer_id FROM classroom_plugins").fetchall() == [(17, None)]
        assert not neu.execute("PRAGMA foreign_key_check").fetchall()
        assert neu.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    with closing(sqlite3.connect(tmp_path / "bestand.db")) as bestand:
        assert bestand.execute("PRAGMA user_version").fetchone() == (5,)
        assert bestand.execute("SELECT id FROM classroom_lehrer").fetchall() == [(42,)]


def test_future_version_rejected(tmp_path):
    path = tmp_path / 'future.db'
    with closing(sqlite3.connect(path)) as database:
        database.execute('PRAGMA user_version=999')
    with pytest.raises(RuntimeError, match='999'):
        db.connect(path)
