"""SQLite-Speicher: Codes (nur gehashte Codes) und append-only Events.

Personenbezug: ein Datensatz pro Schüler-Code. Der Klartext-Code wird nie gespeichert,
nur SHA-256(code + Pepper). LTI-Launches landen als Pseudonym (HMAC mit Schuljahres-Salz),
ie als Moodle-`sub`.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS codes (
  id INTEGER PRIMARY KEY,
  hash TEXT NOT NULL UNIQUE,            -- SHA-256(code + pepper)
  label TEXT NOT NULL,                  -- Anzeige im Dashboard: erste 4 Zeichen + "-****"
  klasse TEXT NOT NULL,
  lerngruppe TEXT NOT NULL,
  lti_pseudonym TEXT UNIQUE,            -- HMAC-SHA256(salt, iss|deployment|context|sub)
  lti_code_enc TEXT,                    -- Fernet-verschlüsselter Klartext-Code für den LTI-Redirect
  kind TEXT NOT NULL DEFAULT 'einzeln', -- 'einzeln' (ein Code je Kind) | 'klasse' (ein Code fuer die Lerngruppe)
  created TEXT NOT NULL,                -- ISO-Zeitpunkt der Erzeugung
  expires TEXT NOT NULL,                -- ISO-Datum; danach werden Code und Events geloescht
  revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  event_id TEXT,                        -- clientseitige Event-ID; Dedup je Code bei Beacon/Retry
                                           -- (UNIQUE(code_id, event_id), Index siehe _migration_1/_migration_3)
  code_id INTEGER NOT NULL REFERENCES codes(id),
  ts INTEGER NOT NULL,                  -- Unix-Sekunden; vom Client gemeldeter Zeitpunkt
  received TEXT NOT NULL,               -- Server-Zeitpunkt des Empfangs (ISO)
  type TEXT NOT NULL,                   -- task | round | session | open | diagnose | feedback | test
  set_id TEXT,                          -- Uebungsset aus dem Publish-Manifest
  stunde TEXT,                          -- Datum der Stunde (JJJJ-MM-TT)
  version TEXT,                         -- App-Version (sha256[:16] der App-Datei beim Publish, bzw. vom Client gemeldet)
  data TEXT NOT NULL                    -- JSON: LA.log-Satz bzw. Runden-Zusammenfassung
);
CREATE INDEX IF NOT EXISTS idx_events_code ON events(code_id, type, ts);
CREATE INDEX IF NOT EXISTS idx_events_set ON events(set_id, ts);
CREATE TABLE IF NOT EXISTS user_storage (
  code_id INTEGER NOT NULL REFERENCES codes(id),
  key TEXT NOT NULL,                    -- z. B. 'done' (Häkchen je Übungsset)
  value TEXT NOT NULL,                  -- JSON-Wert
  updated TEXT NOT NULL,                -- ISO-Zeitpunkt des letzten Schreibens
  PRIMARY KEY (code_id, key)
);
CREATE TABLE IF NOT EXISTS xapi_statements (
  id INTEGER PRIMARY KEY,
  statement_id TEXT NOT NULL UNIQUE,    -- vom H5P-Client vergeben; Dedup
  code_id INTEGER NOT NULL REFERENCES codes(id),
  ts INTEGER,                           -- Statement-Zeitstempel (Unix), falls vorhanden
  received TEXT NOT NULL,               -- Server-Zeitpunkt (ISO)
  verb TEXT NOT NULL,                   -- z. B. http://adlnet.gov/expapi/verbs/completed
  object_id TEXT NOT NULL,              -- Activity-ID des H5P-Inhalts
  success INTEGER,                      -- result.success
  score_scaled REAL,                    -- result.score.scaled
  completion INTEGER,                   -- result.completion
  raw TEXT NOT NULL                     -- Statement ohne actor und ohne result.response (Datenschutz)
);
CREATE INDEX IF NOT EXISTS idx_xapi_code ON xapi_statements(code_id, ts);
CREATE TABLE IF NOT EXISTS foerder (
  id INTEGER PRIMARY KEY,
  klasse TEXT NOT NULL,                 -- z. B. klasse-05
  stunde TEXT NOT NULL,                 -- Datum der Stunde, an der die Förderung erscheint
  titel TEXT NOT NULL,
  url TEXT,                             -- Übung (App-URL aus dem Manifest, ohne Code) ...
  pdf TEXT,                             -- ... oder Arbeitsblatt (Pfad relativ zur Klasse)
  fehlertyp TEXT,                       -- Hotspot, aus dem die Zuweisung entstand (z. B. NUR_SPALTEN_ABGEZOGEN)
  ziel TEXT NOT NULL DEFAULT 'betroffene', -- 'betroffene' (nur Codes mit diesem Fehler) | 'alle'
  created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_foerder_klasse ON foerder(klasse, stunde);
CREATE TABLE IF NOT EXISTS foerder_empfaenger (
  foerder_id INTEGER NOT NULL REFERENCES foerder(id) ON DELETE CASCADE,
  code_id INTEGER NOT NULL REFERENCES codes(id) ON DELETE CASCADE,
  PRIMARY KEY (foerder_id, code_id)
);
CREATE TABLE IF NOT EXISTS loesung_freigabe (
  klasse TEXT NOT NULL,
  blatt TEXT NOT NULL,                  -- '*' = Standard der Klasse, sonst '<datum>|<name>' der Lösung
  modus TEXT NOT NULL,                  -- 'sofort' | 'ab_due' | 'gesperrt'
  PRIMARY KEY (klasse, blatt)
);
CREATE TABLE IF NOT EXISTS hervorhebung (
  klasse TEXT NOT NULL,
  stunde TEXT NOT NULL,                 -- '<datum>|<einheit>' der Stunde im Manifest
  grund TEXT NOT NULL,                  -- 'hausaufgabe' | 'klausur' | 'wichtig'
  bis TEXT,                             -- letzter Tag der Hervorhebung (YYYY-MM-DD), NULL = bis abgeschaltet
  PRIMARY KEY (klasse, stunde)
);
CREATE TABLE IF NOT EXISTS teacher_settings (
  key TEXT PRIMARY KEY,                 -- z. B. totp_secret (Zwei-Faktor des Lehrkraftbereichs)
  value TEXT NOT NULL
);
-- Classroom-Engine (Phase 7): Aufträge der Lehrkraft mit Beitritt per Code oder LTI.
-- Datenminimierung: kein Klartext-Code, keine Namen, kein Moodle-sub — nur Pseudonyme
-- (LTI: HMAC wie codes.lti_pseudonym; Code-Modus: vom Schüler selbst gewählt) und ein
-- aggregierter Fortschritt je Position (Status + Zähler, keine Rohantworten).
CREATE TABLE IF NOT EXISTS classroom_auftraege (
  id INTEGER PRIMARY KEY,
  lehrer_id INTEGER NOT NULL REFERENCES classroom_lehrer(id),
  code_hash TEXT NOT NULL UNIQUE,        -- SHA-256(beitrittscode + pepper); Beitrittscode 6 Zeichen Crockford
  titel TEXT NOT NULL,
  modus TEXT NOT NULL DEFAULT 'code',   -- 'code' (Beitritt per Code+Pseudonym) | 'lti' (nur LTI-Launch) | 'beide'
  positionen TEXT NOT NULL,             -- JSON: [{klasse, stunde, set, titel, url}]
  expires TEXT NOT NULL,                -- ISO-Datum; danach wird der Auftrag samt Daten gelöscht
  created TEXT NOT NULL,
  lti_ref TEXT UNIQUE,                   -- Deep-Linking-Auftrag: SHA-256(iss|deployment|context|positionen); sonst NULL
  lti_iss TEXT,                          -- Plattform (iss) des Deep-Linking-Auftrags
  lti_deployment TEXT,                   -- deployment_id des Deep-Linking-Auftrags
  lti_context TEXT,                      -- Moodle-Kurs (context id)
  lti_memberships_url TEXT               -- NRPS-Endpunkt des Kurses (nur URL, keine Personendaten)
);
CREATE TABLE IF NOT EXISTS classroom_pseudonyme (
  id INTEGER PRIMARY KEY,
  auftrag_id INTEGER NOT NULL REFERENCES classroom_auftraege(id) ON DELETE CASCADE,
  pseudonym TEXT NOT NULL,              -- selbst gewählt (Code-Modus) oder LTI-HMAC-Pseudonym
  quelle TEXT NOT NULL,                 -- 'code' | 'lti' | 'gruppe'
  created TEXT NOT NULL,
  UNIQUE (auftrag_id, quelle, pseudonym)
);
CREATE TABLE IF NOT EXISTS classroom_runden (
  id INTEGER PRIMARY KEY,
  pseudonym_id INTEGER NOT NULL REFERENCES classroom_pseudonyme(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, runde TEXT, erstellt TEXT NOT NULL, daten TEXT NOT NULL,
  UNIQUE(pseudonym_id, pos, runde)
);
CREATE TABLE IF NOT EXISTS classroom_feedback (
  pseudonym_id INTEGER NOT NULL REFERENCES classroom_pseudonyme(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, wert TEXT NOT NULL, kommentar TEXT NOT NULL,
  PRIMARY KEY(pseudonym_id, pos)
);
CREATE TABLE IF NOT EXISTS classroom_fortschritt (
  pseudonym_id INTEGER NOT NULL REFERENCES classroom_pseudonyme(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL,                 -- Index in auftrag.positionen
  status TEXT NOT NULL,                 -- 'offen' | 'in_arbeit' | 'erledigt'
  zaehler TEXT NOT NULL DEFAULT '{}',   -- JSON-Aggregat, z. B. {"geloest": 4, "selbst": 3}; keine Rohantworten
  updated TEXT NOT NULL,
  PRIMARY KEY (pseudonym_id, pos)
);
CREATE INDEX IF NOT EXISTS idx_classroom_pseudonym_auftrag ON classroom_pseudonyme(auftrag_id);
-- Classroom-Konten (Mehrbenutzer-Login des Lehrkraftbereichs): bcrypt-Hash, nie Klartext.
-- Einladungen: nur SHA-256(token+pepper) gespeichert, Einmal-Token zum Setzen des Passworts.
CREATE TABLE IF NOT EXISTS classroom_lehrer (
  id INTEGER PRIMARY KEY,
  totp_counter INTEGER NOT NULL DEFAULT -1,
  username TEXT NOT NULL UNIQUE,        -- normalisiert lowercase
  passwort_hash TEXT NOT NULL,          -- bcrypt
  rolle TEXT NOT NULL DEFAULT 'lehrer', -- 'admin' | 'lehrer'
  created TEXT NOT NULL,
  aktiv INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS classroom_recovery (
  lehrer_id INTEGER NOT NULL REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
  digest TEXT NOT NULL,
  PRIMARY KEY (lehrer_id, digest)
);
CREATE TABLE IF NOT EXISTS classroom_sessions (
  token_hash TEXT PRIMARY KEY,          -- SHA-256(Cookie-Token); das Token selbst wird nie gespeichert
  username TEXT NOT NULL,
  exp TEXT NOT NULL                     -- ISO-Zeitstempel (UTC)
);
CREATE TABLE IF NOT EXISTS classroom_einladungen (
  id INTEGER PRIMARY KEY,
  token_hash TEXT NOT NULL UNIQUE,      -- SHA-256(token + pepper)
  username TEXT NOT NULL,
  rolle TEXT NOT NULL DEFAULT 'lehrer',
  expires TEXT NOT NULL,
  used INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL
);
"""

DB_NAME = "online-material.sqlite3"


class SynchronizedConnection(sqlite3.Connection):
    """Serialisiert Statements und Transaktionen über Event-Loop- und Threadpool-Grenzen.

    Einzelne Statements laufen im Autocommit. ``with db`` beginnt eine sofortige
    Transaktion und hält die Sperre bis zum Commit oder Rollback.
    """

    def __init__(self, *args, **kwargs):
        self._db_lock = threading.RLock()
        self._local = threading.local()
        super().__init__(*args, **kwargs)

    def _context_depth(self) -> int:
        return getattr(self._local, "context", 0)

    def _release_transaction_lock(self) -> None:
        if getattr(self._local, "transaction", False):
            self._local.transaction = False
            self._db_lock.release()

    def _begin(self) -> None:
        if not self.in_transaction:
            super().execute("BEGIN IMMEDIATE")

    def _run(self, method, *args):
        self._db_lock.acquire()
        keep_lock = False
        try:
            if self._context_depth():
                self._begin()
            cursor = method(*args)
            if self.in_transaction and not self._context_depth() \
                    and not getattr(self._local, "transaction", False):
                self._local.transaction = True
                keep_lock = True
            return cursor
        except BaseException:
            if self.in_transaction and not self._context_depth() \
                    and not getattr(self._local, "transaction", False):
                self._local.transaction = True
                keep_lock = True
            raise
        finally:
            if not keep_lock:
                self._db_lock.release()

    def execute(self, sql, parameters=(), /):
        return self._run(super().execute, sql, parameters)

    def executemany(self, sql, parameters, /):
        return self._run(super().executemany, sql, parameters)

    def executescript(self, sql, /):
        return self._run(super().executescript, sql)

    def commit(self) -> None:
        self._db_lock.acquire()
        try:
            super().commit()
        finally:
            self._release_transaction_lock()
            self._db_lock.release()

    def rollback(self) -> None:
        self._db_lock.acquire()
        try:
            super().rollback()
        finally:
            self._release_transaction_lock()
            self._db_lock.release()

    def __enter__(self):
        self._db_lock.acquire()
        self._local.context = self._context_depth() + 1
        try:
            self._begin()
        except BaseException:
            self._local.context -= 1
            self._db_lock.release()
            raise
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            if exc_type is None:
                super().commit()
            else:
                super().rollback()
        finally:
            self._release_transaction_lock()
            self._local.context -= 1
            self._db_lock.release()
        return False

    def close(self) -> None:
        self._db_lock.acquire()
        try:
            super().close()
        finally:
            self._release_transaction_lock()
            while self._context_depth():
                self._local.context -= 1
                self._db_lock.release()
            self._db_lock.release()


def _migration_1(db: sqlite3.Connection) -> None:
    """Neue und unversionierte Datenbanken auf denselben Stand bringen."""
    statement = ''
    for line in SCHEMA.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ''
    if statement.strip():
        raise RuntimeError('Unvollständiges SQL im Basisschema')
    schema = db.execute("SELECT sql FROM sqlite_master WHERE name='classroom_pseudonyme'").fetchone()[0]
    if 'UNIQUE (auftrag_id, pseudonym)' in schema:
        db.execute(schema.replace('classroom_pseudonyme', 'neue_pseudonyme', 1).replace(
            'UNIQUE (auftrag_id, pseudonym)', 'UNIQUE (auftrag_id, quelle, pseudonym)'))
        db.execute("INSERT INTO neue_pseudonyme SELECT * FROM classroom_pseudonyme")
        db.execute("DROP TABLE classroom_pseudonyme")
        db.execute("ALTER TABLE neue_pseudonyme RENAME TO classroom_pseudonyme")
        db.execute("CREATE INDEX idx_classroom_pseudonym_auftrag ON classroom_pseudonyme(auftrag_id)")
    if 'lehrer_id' not in {row[1] for row in db.execute('PRAGMA table_info(classroom_auftraege)')}:
        db.execute('ALTER TABLE classroom_auftraege ADD COLUMN lehrer_id INTEGER REFERENCES classroom_lehrer(id)')
    if 'totp_counter' not in {row[1] for row in db.execute('PRAGMA table_info(classroom_lehrer)')}:
        db.execute('ALTER TABLE classroom_lehrer ADD COLUMN totp_counter INTEGER NOT NULL DEFAULT -1')
    # Deep-Linking-/NRPS-Spalten (LTI 1.3): lti_ref verankert den per Moodle ausgewählten
    # Auftrag eindeutig; memberships_url ist nur der NRPS-Endpunkt des Kurses.
    for spalte, typ in (("lti_ref", "TEXT"), ("lti_iss", "TEXT"), ("lti_deployment", "TEXT"),
                        ("lti_context", "TEXT"), ("lti_memberships_url", "TEXT")):
        if spalte not in {row[1] for row in db.execute('PRAGMA table_info(classroom_auftraege)')}:
            db.execute(f'ALTER TABLE classroom_auftraege ADD COLUMN {spalte} {typ}')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_classroom_lti_ref ON classroom_auftraege(lti_ref)')
    db.execute('CREATE INDEX IF NOT EXISTS classroom_owner ON classroom_auftraege(lehrer_id)')
    db.execute("UPDATE classroom_auftraege SET lehrer_id=(SELECT id FROM classroom_lehrer "
               "WHERE aktiv=1 AND rolle='admin' ORDER BY username='admin' DESC,id LIMIT 1) WHERE lehrer_id IS NULL")
    # Idempotente Migration für bereits angelegte Datenbanken (vor dem ersten Rollout
    # ohne label/event_id entstanden): Spalten ergänzen, Unique-Index nachziehen.
    if "label" not in {r[1] for r in db.execute("PRAGMA table_info(codes)")}:
        db.execute("ALTER TABLE codes ADD COLUMN label TEXT NOT NULL DEFAULT ''")
    if "lti_code_enc" not in {r[1] for r in db.execute("PRAGMA table_info(codes)")}:
        db.execute("ALTER TABLE codes ADD COLUMN lti_code_enc TEXT")
    if "kind" not in {r[1] for r in db.execute("PRAGMA table_info(codes)")}:
        db.execute("ALTER TABLE codes ADD COLUMN kind TEXT NOT NULL DEFAULT 'einzeln'")
    if "event_id" not in {r[1] for r in db.execute("PRAGMA table_info(events)")}:
        db.execute("ALTER TABLE events ADD COLUMN event_id TEXT")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_events_event_id ON events(code_id, event_id)")


def _migration_2(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_runden (
  id INTEGER PRIMARY KEY,
  pseudonym_id INTEGER NOT NULL REFERENCES classroom_pseudonyme(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, runde TEXT, erstellt TEXT NOT NULL, daten TEXT NOT NULL,
  UNIQUE(pseudonym_id, pos, runde)
)""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_feedback (
  pseudonym_id INTEGER NOT NULL REFERENCES classroom_pseudonyme(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, wert TEXT NOT NULL, kommentar TEXT NOT NULL,
  PRIMARY KEY(pseudonym_id, pos)
)""")


def _migration_3(db: sqlite3.Connection) -> None:
    """Event-Dedup pro Code statt global: UNIQUE(code_id, event_id).

    Altbestaende (vor _migration_1 mit globalem UNIQUE(event_id)) haben den Index
    idx_events_event_id noch auf events(event_id); hier wird er ersetzt. Global unique
    war strenger als noetig und haette dieselbe clientseitige Event-ID eines anderen
    Codes faelschlich als Duplikat verworfen.
    """
    db.execute("DROP INDEX IF EXISTS idx_events_event_id")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_events_event_id ON events(code_id, event_id)")


def _migration_4(db: sqlite3.Connection) -> None:
    """Player-Vertrag v1 (Phase 3): Versuche und Vertrags-Events des Hosts.

    player_attempts bindet einen Versuch an Pseudonym + Aktivität + Material
    (material als JSON). player_events speichert Vertrags-Events mit Dedup über
    PRIMARY KEY(attempt_id, event_id) — erneute Zustellung bleibt idempotent.
    """
    db.execute("""CREATE TABLE IF NOT EXISTS player_attempts (
  attempt_id TEXT PRIMARY KEY,
  pseudonym_id INTEGER NOT NULL REFERENCES classroom_pseudonyme(id) ON DELETE CASCADE,
  activity_id TEXT NOT NULL,
  material TEXT NOT NULL,              -- JSON des Material-Vertrags
  erstellt TEXT NOT NULL
)""")
    db.execute("""CREATE TABLE IF NOT EXISTS player_events (
  attempt_id TEXT NOT NULL REFERENCES player_attempts(attempt_id) ON DELETE CASCADE,
  event_id TEXT NOT NULL,
  type TEXT NOT NULL,
  data TEXT NOT NULL,                  -- JSON des Event-Payloads
  received TEXT NOT NULL,
  PRIMARY KEY(attempt_id, event_id)
)""")


def _spalten(db: sqlite3.Connection, tabelle: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({tabelle})")}


def _migration_5(db: sqlite3.Connection) -> None:
    """Stand von online-material übernehmen (Zusammenführung 2026-12-19), idempotent.

    App-Version je Event, Cockpit-Förderung an einzelne Codes, Deep-Linking/NRPS-Spalten
    der Aufträge und serverseitige Classroom-Sitzungen. Datenbanken, die online-material
    schon ohne Versionsnummer angelegt hat, haben einzelne Teile bereits.
    """
    if "version" not in _spalten(db, "events"):
        db.execute("ALTER TABLE events ADD COLUMN version TEXT")
    db.execute("""CREATE TABLE IF NOT EXISTS foerder_empfaenger (
  foerder_id INTEGER NOT NULL REFERENCES foerder(id) ON DELETE CASCADE,
  code_id INTEGER NOT NULL REFERENCES codes(id) ON DELETE CASCADE,
  PRIMARY KEY (foerder_id, code_id)
)""")
    vorhanden = _spalten(db, "classroom_auftraege")
    for spalte in ("lti_ref", "lti_iss", "lti_deployment", "lti_context", "lti_memberships_url"):
        if spalte not in vorhanden:
            db.execute(f"ALTER TABLE classroom_auftraege ADD COLUMN {spalte} TEXT")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_classroom_lti_ref ON classroom_auftraege(lti_ref)")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_sessions (
  token_hash TEXT PRIMARY KEY,
  username TEXT NOT NULL,
  exp TEXT NOT NULL
)""")


def _migration_6(db: sqlite3.Connection) -> None:
    """Plugin-Marketplace: installierte entfernte Plugin-Instanzen (classroom.plugin/1).

    Das API-Token liegt nur Fernet-verschlüsselt in token_enc (Schlüssel: Seal-Key),
    niemals im Klartext. Ein Plugin ist ein eigenständig betriebener Dienst auf einem
    beliebigen Server; der Classroom kommuniziert über HTTPS mit ihm.
    """
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_plugins (
  id INTEGER PRIMARY KEY,
  plugin_id TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  version TEXT NOT NULL,
  manifest_url TEXT NOT NULL,
  api_base TEXT NOT NULL,
  join_url TEXT NOT NULL,
  capabilities TEXT NOT NULL DEFAULT '[]',   -- JSON-Liste, z. B. ["status","launch"]
  token_enc TEXT NOT NULL,
  lehrer_id INTEGER REFERENCES classroom_lehrer(id),
  created TEXT NOT NULL
)""")


def _migration_7(db: sqlite3.Connection) -> None:
    """classroom_plugins.lehrer_id erhält ON DELETE SET NULL.

    Ohne die Aktion scheitert das Löschen einer Lehrkraft am Foreign Key,
    sobald sie ein Plugin installiert hat. SQLite kann Constraints nicht
    nachträglich ändern — die Tabelle wird dazu neu aufgebaut.
    """
    db.execute("""CREATE TABLE classroom_plugins_new (
  id INTEGER PRIMARY KEY,
  plugin_id TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  version TEXT NOT NULL,
  manifest_url TEXT NOT NULL,
  api_base TEXT NOT NULL,
  join_url TEXT NOT NULL,
  capabilities TEXT NOT NULL DEFAULT '[]',   -- JSON-Liste, z. B. ["status","launch"]
  token_enc TEXT NOT NULL,
  lehrer_id INTEGER REFERENCES classroom_lehrer(id) ON DELETE SET NULL,
  created TEXT NOT NULL
)""")
    db.execute("""INSERT INTO classroom_plugins_new
  (id, plugin_id, name, version, manifest_url, api_base, join_url, capabilities, token_enc,
   lehrer_id, created)
  SELECT id, plugin_id, name, version, manifest_url, api_base, join_url, capabilities, token_enc,
         lehrer_id, created
  FROM classroom_plugins""")
    db.execute("DROP TABLE classroom_plugins")
    db.execute("ALTER TABLE classroom_plugins_new RENAME TO classroom_plugins")


def _migration_8(db: sqlite3.Connection) -> None:
    """Eigentümerbezogene Views mit eigener Release-Auswahl für Material und Kurse."""
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_views (
  id INTEGER PRIMARY KEY,
  lehrer_id INTEGER NOT NULL REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK (kind IN ('material', 'course')),
  name TEXT NOT NULL,
  scope TEXT NOT NULL,
  release_id TEXT NOT NULL,
  created TEXT NOT NULL,
  updated TEXT NOT NULL,
  UNIQUE (lehrer_id, scope)
)""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_classroom_views_owner
               ON classroom_views(lehrer_id, kind)""")


def _migration_9(db: sqlite3.Connection) -> None:
    """Bestehende Views als Entwürfe übernehmen. Keine impliziten Freigaben."""
    if "public_id" not in {row[1] for row in db.execute("PRAGMA table_info(classroom_views)")}:
        db.execute("ALTER TABLE classroom_views ADD COLUMN public_id TEXT")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_views_public ON classroom_views(public_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_view_access (
      lehrer_id INTEGER NOT NULL REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
      kind TEXT NOT NULL CHECK (kind IN ('material', 'course')),
      scope TEXT NOT NULL,
      permission TEXT NOT NULL CHECK (permission IN ('read', 'manage', 'publish')),
      PRIMARY KEY (lehrer_id, kind, scope)
    )""")


def _migration_10(db: sqlite3.Connection) -> None:
    """IDs nie erneut vergeben und konkurrierende Formularänderungen erkennen."""
    if "revision" in {row[1] for row in db.execute("PRAGMA table_info(classroom_views)")}:
        return
    db.execute("""CREATE TABLE classroom_views_new (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      lehrer_id INTEGER NOT NULL REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
      kind TEXT NOT NULL CHECK (kind IN ('material', 'course')),
      name TEXT NOT NULL,
      scope TEXT NOT NULL,
      release_id TEXT NOT NULL,
      created TEXT NOT NULL,
      updated TEXT NOT NULL,
      public_id TEXT,
      revision INTEGER NOT NULL DEFAULT 1,
      UNIQUE (lehrer_id, scope)
    )""")
    columns = "id, lehrer_id, kind, name, scope, release_id, created, updated, public_id"
    db.execute(f"INSERT INTO classroom_views_new ({columns}) SELECT {columns} FROM classroom_views")
    db.execute("DROP TABLE classroom_views")
    db.execute("ALTER TABLE classroom_views_new RENAME TO classroom_views")
    db.execute("CREATE UNIQUE INDEX idx_views_public ON classroom_views(public_id)")
    db.execute("CREATE INDEX idx_classroom_views_owner ON classroom_views(lehrer_id, kind)")


def _migration_11(db: sqlite3.Connection) -> None:
    columns = _spalten(db, "classroom_views")
    if "rules" not in columns:
        db.execute("ALTER TABLE classroom_views ADD COLUMN rules TEXT NOT NULL DEFAULT '{}'")
    if "follow_release" not in columns:
        db.execute("ALTER TABLE classroom_views ADD COLUMN follow_release INTEGER NOT NULL DEFAULT 0")


def _migration_12(db: sqlite3.Connection) -> None:
    """Öffentliche UUID stabil halten und die aktuelle Sichtbarkeit getrennt speichern."""
    if "published" in _spalten(db, "classroom_views"):
        return
    db.execute("ALTER TABLE classroom_views ADD COLUMN published INTEGER NOT NULL DEFAULT 0")
    db.execute("UPDATE classroom_views SET published=1 WHERE public_id IS NOT NULL")


def _migration_13(db: sqlite3.Connection) -> None:
    """Serverseitige Kompetenztest-Versuche; niemals Antworttexte speichern."""
    db.execute("""CREATE TABLE IF NOT EXISTS kompetenztest_attempts (
  attempt_id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,                 -- code:<id>:<aktion>, player:<attempt> oder teacher:<id>
  material TEXT NOT NULL,              -- SHA256 der Testdatei
  kompetenzen TEXT NOT NULL,           -- JSON-Liste der beim Start erlaubten Kompetenzen
  seed INTEGER NOT NULL,
  created INTEGER NOT NULL,
  expires INTEGER NOT NULL,
  used INTEGER NOT NULL DEFAULT 0
)""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_kompetenztest_attempts_expiry
               ON kompetenztest_attempts(expires)""")


def _migration_14(db):
    from .gruppen import schema
    schema(db)


def _migration_15(db):
    from .gruppen import unterricht
    unterricht(db)


def _migration_16(db):
    from .gruppen import abgabe_sync
    abgabe_sync(db)


def _migration_17(db):
    from .lernstand5 import schema
    schema(db)


def _migration_18(db):
    from .lernstand5 import foerder_schema
    foerder_schema(db)


def _migration_19(db):
    """Vergabe und Kompetenzbereiche bleiben ausschließlich im Lehrkraftbereich."""
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_lernstand5_vergabe (
        auftrag INTEGER PRIMARY KEY REFERENCES classroom_auftraege(id) ON DELETE CASCADE,
        vorgang TEXT NOT NULL UNIQUE,
        bereiche TEXT NOT NULL CHECK(json_valid(bereiche) AND json_type(bereiche)='array')
    ) STRICT""")


def _migration_20(db):
    from .lernstand5 import verlauf_schema
    verlauf_schema(db)


def _migration_21(db):
    from .lernstand5 import nachtest_schema
    nachtest_schema(db)


def _migration_22(db):
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_lernstand5_mit_tageswerten (
        auftrag INTEGER PRIMARY KEY REFERENCES classroom_lernstand5_aufbewahrung(auftrag) ON DELETE CASCADE
    ) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_lernstand5_tageswerte (
        verlauf INTEGER PRIMARY KEY REFERENCES classroom_lernstand5_verlauf(id) ON DELETE CASCADE,
        werte TEXT NOT NULL CHECK(json_valid(werte) AND json_type(werte)='array')
    ) STRICT""")


def _migration_23(db):
    """Repository-Adresse aus dem Manifest eines entfernten Plugins (nur Anzeige)."""
    db.execute("ALTER TABLE classroom_plugins ADD COLUMN repository TEXT NOT NULL DEFAULT ''")


MIGRATIONS = (
    _migration_1, _migration_2, _migration_3, _migration_4, _migration_5, _migration_6,
    _migration_7, _migration_8, _migration_9, _migration_10, _migration_11, _migration_12,
    _migration_13, _migration_14, _migration_15, _migration_16, _migration_17, _migration_18,
    _migration_19, _migration_20, _migration_21, _migration_22, _migration_23,
)


def _migrate(db: sqlite3.Connection) -> None:
    db.execute('PRAGMA foreign_keys=OFF')
    with db:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if not 0 <= version <= len(MIGRATIONS):
            raise RuntimeError(f'Nicht unterstützte Datenbankversion: {version}')
        for number, migrate in enumerate(MIGRATIONS[version:], start=version + 1):
            migrate(db)
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise sqlite3.IntegrityError('Ungültiger Fremdschlüssel nach Migration')
            db.execute(f'PRAGMA user_version={number}')
    db.execute('PRAGMA foreign_keys=ON')


def _ergaenzen(db: sqlite3.Connection) -> None:
    """Rein zusätzliche Tabellen ohne neue Schema-Nummer: Der vorige Stand öffnet die Datenbank weiter,
    und die Nummernfolge bleibt für die noch nicht veröffentlichten Migrationen frei."""
    from . import anmeldebremse, bereichskonten, kompetenztest_ergebnisse, materialkopien, rueckmeldungen
    with db:
        rueckmeldungen.schema(db)
        bereichskonten.schema(db)
        materialkopien.schema(db)
        kompetenztest_ergebnisse.schema(db)
        anmeldebremse.schema(db)


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30, check_same_thread=False, isolation_level=None,
                         factory=SynchronizedConnection)
    try:
        _migrate(db)
        _ergaenzen(db)
        db.execute('PRAGMA journal_mode=WAL')
    except BaseException:
        db.close()
        raise
    return db
