"""Lerngruppen pro Lehrkraft, getrennt von frei gewählten Auftragskürzeln."""
import secrets
from datetime import datetime, timezone

from .classroom_basis import ClassroomError, generate_join_code, hash_join_code

TABELLEN = ("classroom_gruppen", "classroom_mitglieder", "classroom_gruppenansichten",
            "classroom_gruppenauftraege", "classroom_h5p_quellen", "classroom_h5p_personen",
            "classroom_h5p_stand")


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_gruppen (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lehrer_id INTEGER NOT NULL REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
        name TEXT NOT NULL, UNIQUE(lehrer_id, name))""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_mitglieder (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        gruppe INTEGER NOT NULL REFERENCES classroom_gruppen(id) ON DELETE CASCADE,
        kuerzel TEXT NOT NULL, code_hash TEXT UNIQUE, ticket TEXT UNIQUE,
        gesperrt INTEGER NOT NULL DEFAULT 0,
        CHECK ((code_hash IS NULL) = (ticket IS NULL) AND (gesperrt=0 OR ticket IS NULL)),
        UNIQUE(gruppe, kuerzel))""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_gruppenansichten (
        gruppe INTEGER NOT NULL REFERENCES classroom_gruppen(id) ON DELETE CASCADE,
        ansicht INTEGER NOT NULL REFERENCES classroom_views(id) ON DELETE CASCADE,
        PRIMARY KEY(gruppe,ansicht))""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_gruppenauftraege (
        auftrag INTEGER PRIMARY KEY REFERENCES classroom_auftraege(id) ON DELETE CASCADE,
        gruppe INTEGER NOT NULL REFERENCES classroom_gruppen(id) ON DELETE RESTRICT,
        sitzung TEXT NOT NULL DEFAULT (hex(randomblob(16))))""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_gruppenauftraege ON classroom_gruppenauftraege(gruppe)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS classroom_mitglied_entfernen BEFORE DELETE ON classroom_mitglieder
        BEGIN DELETE FROM classroom_pseudonyme WHERE quelle='gruppe' AND pseudonym=OLD.kuerzel
        AND auftrag_id IN (SELECT auftrag FROM classroom_gruppenauftraege WHERE gruppe=OLD.gruppe); END""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_h5p_quellen (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        gruppe INTEGER NOT NULL, ansicht INTEGER NOT NULL, quelle TEXT NOT NULL,
        kurs TEXT NOT NULL, quellgruppe INTEGER NOT NULL, erstellt TEXT NOT NULL,
        importiert TEXT NOT NULL, UNIQUE(quelle,kurs,quellgruppe),
        FOREIGN KEY(gruppe,ansicht) REFERENCES classroom_gruppenansichten(gruppe,ansicht) ON DELETE CASCADE)""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_h5p_personen (
        quelle INTEGER NOT NULL REFERENCES classroom_h5p_quellen(id) ON DELETE CASCADE,
        person INTEGER NOT NULL, erstellt TEXT NOT NULL,
        mitglied INTEGER NOT NULL REFERENCES classroom_mitglieder(id) ON DELETE CASCADE,
        PRIMARY KEY(quelle,person), UNIQUE(quelle,mitglied))""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_h5p_stand (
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
            JOIN classroom_mitglieder m ON m.gruppe=g.gruppe WHERE g.auftrag=? AND m.code_hash=? AND """ + BERECHTIGT,
                         (auftrag, hash_join_code(code, settings.code_pepper))).fetchone()
        if not row:
            raise ClassroomError(403, "Persönlicher Code fehlt oder passt nicht zur Lerngruppe.")
        kuerzel, ticket = row
        return eintragen(db, auftrag, kuerzel), kuerzel, ticket


UNTERRICHT = ("classroom_ausgaben", "classroom_zielgruppe", "classroom_abgaben", "classroom_stunden",
              "classroom_phasen", "classroom_favoriten", "classroom_portal", "classroom_archiv",
              "classroom_zuletzt")


def unterricht(db):
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_ausgaben (
        auftrag INTEGER PRIMARY KEY REFERENCES classroom_gruppenauftraege(auftrag) ON DELETE CASCADE,
        teilgruppe INTEGER NOT NULL, portal INTEGER NOT NULL, faellig TEXT NOT NULL, aufgabe TEXT NOT NULL,
        niveau TEXT NOT NULL DEFAULT '')""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_zielgruppe (
        auftrag INTEGER REFERENCES classroom_ausgaben(auftrag) ON DELETE CASCADE,
        mitglied INTEGER REFERENCES classroom_mitglieder(id) ON DELETE CASCADE,
        PRIMARY KEY(auftrag,mitglied))""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_abgaben (
        auftrag INTEGER REFERENCES classroom_ausgaben(auftrag) ON DELETE CASCADE,
        mitglied INTEGER REFERENCES classroom_mitglieder(id) ON DELETE CASCADE,
        antwort TEXT NOT NULL, erstellt TEXT NOT NULL, rueckmeldung TEXT NOT NULL DEFAULT '',
        version INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(auftrag,mitglied))""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_stunden (
        id INTEGER PRIMARY KEY AUTOINCREMENT, gruppe INTEGER NOT NULL REFERENCES classroom_gruppen(id) ON DELETE CASCADE,
        titel TEXT NOT NULL, tag TEXT NOT NULL, notiz TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Entwurf',
        revision INTEGER NOT NULL DEFAULT 1, gast TEXT UNIQUE, bis INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_phasen (
        stunde INTEGER REFERENCES classroom_stunden(id) ON DELETE CASCADE, pos INTEGER NOT NULL,
        titel TEXT NOT NULL, minuten INTEGER NOT NULL, art TEXT NOT NULL,
        ansicht INTEGER REFERENCES classroom_views(id) ON DELETE SET NULL,
        auftrag INTEGER REFERENCES classroom_gruppenauftraege(auftrag) ON DELETE SET NULL,
        PRIMARY KEY(stunde,pos))""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_favoriten (
        lehrer INTEGER REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
        wert TEXT NOT NULL, PRIMARY KEY(lehrer,wert))""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_zuletzt (
        ansicht INTEGER PRIMARY KEY REFERENCES classroom_views(id) ON DELETE CASCADE,
        besucht INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_portal (
        digest TEXT PRIMARY KEY, mitglied INTEGER NOT NULL REFERENCES classroom_mitglieder(id) ON DELETE CASCADE,
        bis INTEGER NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_portal_mitglied ON classroom_portal(mitglied)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_stunden_gruppe ON classroom_stunden(gruppe,tag)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS classroom_portal_sperre AFTER UPDATE OF ticket ON classroom_mitglieder
                  BEGIN DELETE FROM classroom_portal WHERE mitglied=NEW.id; END""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_archiv (
        gruppe INTEGER PRIMARY KEY REFERENCES classroom_gruppen(id) ON DELETE CASCADE)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS classroom_archiv_sperre AFTER INSERT ON classroom_archiv
                  BEGIN UPDATE classroom_mitglieder SET ticket=hex(randomblob(24))
                  WHERE gruppe=NEW.gruppe AND ticket IS NOT NULL; END""")


# Eine leere, eingeschränkte Zielgruppe bleibt auch nach Mitgliederlöschung geschlossen.
ZUGEWIESEN = """(NOT EXISTS (SELECT 1 FROM classroom_ausgaben x WHERE x.auftrag=g.auftrag AND x.teilgruppe=1)
         OR EXISTS (SELECT 1 FROM classroom_zielgruppe z WHERE z.auftrag=g.auftrag AND z.mitglied=m.id))"""


BERECHTIGT = """EXISTS (SELECT 1 FROM classroom_gruppen gr JOIN classroom_lehrer l ON l.id=gr.lehrer_id
    WHERE gr.id=m.gruppe AND l.aktiv=1)
    AND NOT EXISTS (SELECT 1 FROM classroom_archiv ar WHERE ar.gruppe=m.gruppe) AND """ + ZUGEWIESEN


def eintragen(db, auftrag, kuerzel):
    db.execute("""INSERT OR IGNORE INTO classroom_pseudonyme(auftrag_id,pseudonym,quelle,created)
                  VALUES (?,?,'gruppe',?)""", (auftrag, kuerzel, datetime.now(timezone.utc).isoformat()))
    return db.execute("""SELECT id FROM classroom_pseudonyme
        WHERE auftrag_id=? AND pseudonym=? AND quelle='gruppe'""", (auftrag, kuerzel)).fetchone()[0]


ABGABE_SYNC = ("classroom_dateiaufgaben", "classroom_dateien", "classroom_h5p_sync")


def abgabe_sync(db):
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_dateiaufgaben (
        auftrag INTEGER PRIMARY KEY REFERENCES classroom_ausgaben(auftrag) ON DELETE CASCADE)""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_dateien (
        auftrag INTEGER NOT NULL REFERENCES classroom_dateiaufgaben(auftrag) ON DELETE CASCADE,
        mitglied INTEGER NOT NULL, name TEXT NOT NULL, inhalt BLOB NOT NULL,
        CHECK (typeof(inhalt)='blob' AND length(inhalt) BETWEEN 1 AND 5242880),
        PRIMARY KEY(auftrag,mitglied), FOREIGN KEY(auftrag,mitglied)
        REFERENCES classroom_abgaben(auftrag,mitglied) ON DELETE CASCADE)""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_h5p_sync (
        quelle INTEGER PRIMARY KEY REFERENCES classroom_h5p_quellen(id) ON DELETE CASCADE,
        versuch INTEGER NOT NULL, status TEXT NOT NULL)""")
