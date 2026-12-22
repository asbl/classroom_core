"""Lerngruppen pro Lehrkraft, getrennt von frei gewählten Auftragskürzeln."""
import secrets
from datetime import datetime, timezone

from .classroom_basis import ClassroomError, generate_join_code, hash_join_code

TABELLEN = ("classroom_gruppen", "classroom_mitglieder", "classroom_gruppenansichten",
            "classroom_gruppenauftraege", "classroom_h5p_quellen", "classroom_h5p_personen",
            "classroom_h5p_stand")


def schema(db):
    db.execute("""CREATE TABLE classroom_gruppen (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lehrer_id INTEGER NOT NULL REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
        name TEXT NOT NULL, UNIQUE(lehrer_id, name))""")
    db.execute("""CREATE TABLE classroom_mitglieder (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        gruppe INTEGER NOT NULL REFERENCES classroom_gruppen(id) ON DELETE CASCADE,
        kuerzel TEXT NOT NULL, code_hash TEXT UNIQUE, ticket TEXT UNIQUE,
        gesperrt INTEGER NOT NULL DEFAULT 0,
        CHECK ((code_hash IS NULL) = (ticket IS NULL) AND (gesperrt=0 OR ticket IS NULL)),
        UNIQUE(gruppe, kuerzel))""")
    db.execute("""CREATE TABLE classroom_gruppenansichten (
        gruppe INTEGER NOT NULL REFERENCES classroom_gruppen(id) ON DELETE CASCADE,
        ansicht INTEGER NOT NULL REFERENCES classroom_views(id) ON DELETE CASCADE,
        PRIMARY KEY(gruppe,ansicht))""")
    db.execute("""CREATE TABLE classroom_gruppenauftraege (
        auftrag INTEGER PRIMARY KEY REFERENCES classroom_auftraege(id) ON DELETE CASCADE,
        gruppe INTEGER NOT NULL REFERENCES classroom_gruppen(id) ON DELETE RESTRICT,
        sitzung TEXT NOT NULL DEFAULT (hex(randomblob(16))))""")
    db.execute("""CREATE INDEX idx_gruppenauftraege ON classroom_gruppenauftraege(gruppe)""")
    db.execute("""CREATE TRIGGER classroom_mitglied_entfernen BEFORE DELETE ON classroom_mitglieder
        BEGIN DELETE FROM classroom_pseudonyme WHERE quelle='gruppe' AND pseudonym=OLD.kuerzel
        AND auftrag_id IN (SELECT auftrag FROM classroom_gruppenauftraege WHERE gruppe=OLD.gruppe); END""")
    db.execute("""CREATE TABLE classroom_h5p_quellen (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        gruppe INTEGER NOT NULL, ansicht INTEGER NOT NULL, quelle TEXT NOT NULL,
        kurs TEXT NOT NULL, quellgruppe INTEGER NOT NULL, erstellt TEXT NOT NULL,
        importiert TEXT NOT NULL, UNIQUE(quelle,kurs,quellgruppe),
        FOREIGN KEY(gruppe,ansicht) REFERENCES classroom_gruppenansichten(gruppe,ansicht) ON DELETE CASCADE)""")
    db.execute("""CREATE TABLE classroom_h5p_personen (
        quelle INTEGER NOT NULL REFERENCES classroom_h5p_quellen(id) ON DELETE CASCADE,
        person INTEGER NOT NULL, erstellt TEXT NOT NULL,
        mitglied INTEGER NOT NULL REFERENCES classroom_mitglieder(id) ON DELETE CASCADE,
        PRIMARY KEY(quelle,person), UNIQUE(quelle,mitglied))""")
    db.execute("""CREATE TABLE classroom_h5p_stand (
        quelle INTEGER NOT NULL, person INTEGER NOT NULL, aktivitaet TEXT NOT NULL, paket TEXT NOT NULL,
        geloest INTEGER NOT NULL, abgeschlossen INTEGER NOT NULL, punkte REAL, maximum REAL,
        versuche INTEGER NOT NULL, aktualisiert TEXT NOT NULL,
        PRIMARY KEY(quelle,person,aktivitaet,paket),
        FOREIGN KEY(quelle,person) REFERENCES classroom_h5p_personen(quelle,person) ON DELETE CASCADE)""")


def neuer_code(db, settings, gruppe, person):
    code = generate_join_code() + generate_join_code()
    db.execute("UPDATE classroom_mitglieder SET code_hash=?, ticket=?, gesperrt=0 WHERE id=? AND gruppe=?",
               (hash_join_code(code, settings.code_pepper), secrets.token_urlsafe(24), person, gruppe))
    return code


def beitreten(db, settings, auftrag, code):
    """Prüfung und Zuordnung atomar. Ein Wechsel des persönlichen Codes sperrt alte Tickets."""
    with db:
        row = db.execute("""SELECT m.kuerzel,m.ticket || g.sitzung FROM classroom_gruppenauftraege g
            JOIN classroom_mitglieder m ON m.gruppe=g.gruppe WHERE g.auftrag=? AND m.code_hash=?""",
                         (auftrag, hash_join_code(code, settings.code_pepper))).fetchone()
        if not row:
            raise ClassroomError(403, "Persönlicher Code fehlt oder passt nicht zur Lerngruppe.")
        kuerzel, ticket = row
        db.execute("""INSERT OR IGNORE INTO classroom_pseudonyme(auftrag_id,pseudonym,quelle,created)
                      VALUES (?,?,'gruppe',?)""", (auftrag, kuerzel, datetime.now(timezone.utc).isoformat()))
        pid = db.execute("""SELECT id FROM classroom_pseudonyme
            WHERE auftrag_id=? AND pseudonym=? AND quelle='gruppe'""", (auftrag, kuerzel)).fetchone()[0]
        return pid, kuerzel, ticket
