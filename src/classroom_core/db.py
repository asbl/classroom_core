"""SQLite-Speicher: Codes (nur gehashte Codes) und append-only Events.

Personenbezug: ein Datensatz pro Schüler-Code. Der Klartext-Code wird nie gespeichert,
nur SHA-256(code + Pepper). LTI-Launches landen als Pseudonym (HMAC mit Schuljahres-Salz),
ie als Moodle-`sub`.
"""

from __future__ import annotations

import sqlite3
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
  event_id TEXT UNIQUE,                 -- clientseitige Event-ID; Dedup bei Beacon/Retry
  code_id INTEGER NOT NULL REFERENCES codes(id),
  ts INTEGER NOT NULL,                  -- Unix-Sekunden; vom Client gemeldeter Zeitpunkt
  received TEXT NOT NULL,               -- Server-Zeitpunkt des Empfangs (ISO)
  type TEXT NOT NULL,                   -- task | round | session | open
  set_id TEXT,                          -- Uebungsset aus dem Publish-Manifest
  stunde TEXT,                          -- Datum der Stunde (JJJJ-MM-TT)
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
  created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS classroom_pseudonyme (
  id INTEGER PRIMARY KEY,
  auftrag_id INTEGER NOT NULL REFERENCES classroom_auftraege(id) ON DELETE CASCADE,
  pseudonym TEXT NOT NULL,              -- selbst gewählt (Code-Modus) oder LTI-HMAC-Pseudonym
  quelle TEXT NOT NULL,                 -- 'code' | 'lti'
  created TEXT NOT NULL,
  UNIQUE (auftrag_id, quelle, pseudonym)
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


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: die Verbindung entsteht im Lifespan, benutzt wird sie von den
    # Routen auf dem Event-Loop. Alle DB-Routen sind async (main.py) — kein paralleler Zugriff.
    db = sqlite3.connect(path, timeout=30, check_same_thread=False)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    schema = db.execute("SELECT sql FROM sqlite_master WHERE name='classroom_pseudonyme'").fetchone()[0]
    if 'UNIQUE (auftrag_id, pseudonym)' in schema:
        db.execute("PRAGMA foreign_keys=OFF")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(schema.replace('classroom_pseudonyme', 'neue_pseudonyme', 1).replace(
                'UNIQUE (auftrag_id, pseudonym)', 'UNIQUE (auftrag_id, quelle, pseudonym)'))
            db.execute("INSERT INTO neue_pseudonyme SELECT * FROM classroom_pseudonyme")
            db.execute("DROP TABLE classroom_pseudonyme")
            db.execute("ALTER TABLE neue_pseudonyme RENAME TO classroom_pseudonyme")
            db.execute("CREATE INDEX idx_classroom_pseudonym_auftrag ON classroom_pseudonyme(auftrag_id)")
        db.execute("PRAGMA foreign_keys=ON")
    if 'lehrer_id' not in {row[1] for row in db.execute('PRAGMA table_info(classroom_auftraege)')}:
        db.execute('ALTER TABLE classroom_auftraege ADD COLUMN lehrer_id INTEGER REFERENCES classroom_lehrer(id)')
    if 'totp_counter' not in {row[1] for row in db.execute('PRAGMA table_info(classroom_lehrer)')}:
        db.execute('ALTER TABLE classroom_lehrer ADD COLUMN totp_counter INTEGER NOT NULL DEFAULT -1')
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
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_events_event_id ON events(event_id)")
    db.commit()
    return db
