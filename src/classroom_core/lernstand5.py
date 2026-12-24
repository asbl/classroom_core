"""Lernstand 5 Mathematik, Auswertungsregeln der Lernstand21-Vorlage."""

from datetime import date, datetime, timedelta
import json
import re
from typing import NamedTuple

from .catalog.schema_v1 import SCHULZEIT
from .cleanup import loeschdatum, loeschgrenze

VERLAUF_TAGE = 90  # nur noch für den Import durch ältere Plugin-Stände, ohne Wirkung auf Fristen

BEREICHE = (("Subtraktion", 4), ("Multiplikation", 4), ("Division", 4),
            ("Operationsverständnis", 14), ("Zahlverständnis", 14))


def stufen(punkte):
    if len(punkte) != len(BEREICHE) or any(
        type(p) is not int or not 0 <= p <= maximum
        for p, (_, maximum) in zip(punkte, BEREICHE)
    ):
        raise ValueError("Ungültige Punktzahl")
    op, zahl = punkte[3:]
    return (*("Lücken" if p < 3 else "ok" for p in punkte[:3]),
            "1a" if op < 4 else "1b" if op < 6 else "2" if op < 11 else "3",
            "1" if zahl < 5 else "2a" if zahl < 8 else "2b" if zahl < 11 else "3")


def schuljahresbeginn(heute):
    """1. August des Schuljahres, in dem `heute` liegt (ISO-Datum)."""
    tag = date.fromisoformat(heute)
    return f"{tag.year if tag.month >= 8 else tag.year - 1}-08-01"


def verlauf_bis(ende):
    """Der Einzelverlauf bleibt so lange wie alle anderen Ergebnisse."""
    return loeschdatum(ende)


def schuljahr_bereinigen(db, heute):
    """Löscht Erhebungen nach Ablauf der Aufbewahrung; Verlauf, Tageswerte und Vergleiche hängen daran."""
    return db.execute("DELETE FROM classroom_lernstand5 WHERE datum < ?", (loeschgrenze(heute),)).rowcount


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_lernstand5 (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        mitglied INTEGER NOT NULL REFERENCES classroom_mitglieder(id) ON DELETE CASCADE,
        datum TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1 CHECK(version=1),
        subtraktion INTEGER NOT NULL CHECK(subtraktion BETWEEN 0 AND 4),
        multiplikation INTEGER NOT NULL CHECK(multiplikation BETWEEN 0 AND 4),
        division INTEGER NOT NULL CHECK(division BETWEEN 0 AND 4),
        operationen INTEGER NOT NULL CHECK(operationen BETWEEN 0 AND 14),
        zahlen INTEGER NOT NULL CHECK(zahlen BETWEEN 0 AND 14),
        UNIQUE(mitglied,datum)) STRICT""")


def foerder_schema(db):
    # Ein gemeinsamer Auftrag kann auf unterschiedlichen Testterminen beruhen.
    # Beim Löschen des Tests bleibt der Auftrag ohne dessen Daten bestehen.
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_lernstand5_auftraege (
        auftrag INTEGER NOT NULL,
        mitglied INTEGER NOT NULL,
        erhebung INTEGER REFERENCES classroom_lernstand5(id) ON DELETE SET NULL,
        PRIMARY KEY(auftrag,mitglied),
        FOREIGN KEY(auftrag,mitglied) REFERENCES classroom_zielgruppe(auftrag,mitglied) ON DELETE CASCADE
    ) STRICT""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_lernstand5_auftrag_erhebung
        ON classroom_lernstand5_auftraege(erhebung)""")


def verknuepfen(db, auftrag, ziel, erhebungen, vorgang, bereiche, anzahl, *, aufbewahren=False, tageswerte=False):
    """Innerhalb der Auftragsvergabe prüfen und binden, auch bei parallelem Nachtest."""
    from .classroom_basis import ClassroomError

    if not ziel or set(ziel) != set(erhebungen):
        raise ClassroomError(409, "Die Auswahl der Teilnehmenden hat sich geändert.")
    if (not isinstance(vorgang, str) or not re.fullmatch("[a-f0-9]{32}", vorgang)
            or not isinstance(bereiche, list) or not anzahl or len(bereiche) != anzahl
            or any(type(i) is not int or not 0 <= i < len(BEREICHE) for i in bereiche)):
        raise ClassroomError(409, "Ungültige Förderplanung. Bitte erneut öffnen.")
    # Innerhalb derselben Transaktion wie Auftrag, Zielgruppe und Testbezug.
    # Einen doppelten Vorgang nicht als Kollision des Beitrittscodes behandeln.
    if not db.execute("""INSERT INTO classroom_lernstand5_vergabe(auftrag,vorgang,bereiche)
            VALUES(?,?,?) ON CONFLICT(vorgang) DO NOTHING""",
            (auftrag, vorgang, json.dumps(bereiche))).rowcount:
        raise ClassroomError(409, "Dieser Auftrag wurde bereits vergeben. Bitte die Planung neu öffnen.")
    if tageswerte and not aufbewahren:
        raise ClassroomError(409, "Tageswerte benötigen einen Förderverlauf.")
    if aufbewahren:
        db.execute("INSERT INTO classroom_lernstand5_aufbewahrung(auftrag) VALUES(?)", (auftrag,))
    if tageswerte:
        db.execute("INSERT INTO classroom_lernstand5_mit_tageswerten(auftrag) VALUES(?)", (auftrag,))
    for mid, ident in erhebungen.items():
        if not db.execute("""SELECT 1 FROM classroom_mitglieder
                WHERE id=? AND gesperrt=0 AND code_hash IS NOT NULL""", (mid,)).fetchone():
            raise ClassroomError(409, "Ein Zugang ist inaktiv. Bitte die Förderung erneut planen.")
        row = db.execute("""SELECT id FROM classroom_lernstand5 WHERE mitglied=?
            ORDER BY datum DESC LIMIT 1""", (mid,)).fetchone()
        if not row or row[0] != ident:
            raise ClassroomError(409, "Der Lernstand hat sich geändert. Bitte die Förderung erneut planen.")
        db.execute("""INSERT INTO classroom_lernstand5_auftraege(auftrag,mitglied,erhebung)
                      VALUES(?,?,?)""", (auftrag, mid, ident))


def verlauf_schema(db):
    # Nur die automatische Bereinigung überträgt ausdrücklich vorgemerkte Aufträge.
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_lernstand5_aufbewahrung (
        auftrag INTEGER PRIMARY KEY REFERENCES classroom_lernstand5_vergabe(auftrag) ON DELETE CASCADE
    ) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_lernstand5_verlauf (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        erhebung INTEGER NOT NULL REFERENCES classroom_lernstand5(id) ON DELETE CASCADE,
        vergabe TEXT NOT NULL, ende TEXT NOT NULL, bis TEXT NOT NULL,
        erledigt INTEGER NOT NULL, uebungen TEXT NOT NULL CHECK(json_valid(uebungen))
    ) STRICT""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_ls_verlauf_test ON classroom_lernstand5_verlauf(erhebung)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_ls_verlauf_bis ON classroom_lernstand5_verlauf(bis)")


def nachtest_schema(db):
    # Ohne Zeile gilt die Automatik. NULL in einer vorhandenen Zeile hält
    # den Vergleich offen, auch wenn ein festgelegter Nachtest gelöscht wird.
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_lernstand5_nachtest (
        id INTEGER PRIMARY KEY,
        auftrag INTEGER, mitglied INTEGER NOT NULL,
        verlauf INTEGER UNIQUE REFERENCES classroom_lernstand5_verlauf(id) ON DELETE CASCADE,
        basis INTEGER NOT NULL REFERENCES classroom_lernstand5(id) ON DELETE CASCADE,
        nachtest INTEGER REFERENCES classroom_lernstand5(id) ON DELETE SET NULL,
        CHECK ((auftrag IS NULL) != (verlauf IS NULL)),
        UNIQUE(auftrag,mitglied),
        FOREIGN KEY(auftrag,mitglied) REFERENCES classroom_lernstand5_auftraege(auftrag,mitglied)
            ON DELETE CASCADE
    ) STRICT""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_ls_nachtest_basis ON classroom_lernstand5_nachtest(basis)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_ls_nachtest_test ON classroom_lernstand5_nachtest(nachtest)")


def schultag(zeit):
    return datetime.fromisoformat(zeit).astimezone(SCHULZEIT).date()


class Foerderdaten(NamedTuple):
    auftrag: int
    titel: str
    person: int
    alias: str
    test: int | None
    start: str
    positionen: str
    bereiche: str | None
    ende: str
    aufbewahren: int
    erledigt: int
    mit_tageswerten: int
    runden: str
    vorgang: str
    auswahl: int | None  # None automatisch, 0 offen, sonst Test-ID


def foerderdaten(db, heute, *, gruppe=None, mitglied=None, abgelaufen=False):
    """Dokumentierte Runden seit Vergabe, unabhängig vom aktuellen Status."""
    if abgelaufen:
        bedingung = "w.auftrag IS NOT NULL AND l.erhebung IS NOT NULL AND a.expires<?"
        params = (heute,)
    else:
        bedingung = "g.gruppe=? AND a.expires>=? AND (? IS NULL OR m.id=?)"
        params = (gruppe, heute, mitglied, mitglied)
    rows = db.execute(f"""SELECT a.id,a.titel,m.id,m.kuerzel,l.erhebung,a.created,a.positionen,v.bereiche,a.expires,w.auftrag IS NOT NULL,
        COUNT(f.pos), t.auftrag IS NOT NULL,
        (SELECT json_group_array(json_array(r.pos,r.erstellt,json_extract(r.daten,'$.bearbeitet'),
                 json_extract(r.daten,'$.geloest'),json_extract(r.daten,'$.selbst')))
         FROM classroom_runden r WHERE r.pseudonym_id=p.id AND r.erstellt>=a.created
             AND r.pos>=0 AND r.pos<json_array_length(a.positionen)
             AND json_extract(r.daten,'$.bearbeitet')>0),
        COALESCE(v.vorgang,a.created), CASE WHEN n.id IS NOT NULL THEN COALESCE(n.nachtest,0) END
        FROM classroom_gruppenauftraege g
        JOIN classroom_auftraege a ON a.id=g.auftrag
        JOIN classroom_ausgaben x ON x.auftrag=g.auftrag
        JOIN classroom_lernstand5_auftraege l ON l.auftrag=a.id
        JOIN classroom_mitglieder m ON m.id=l.mitglied AND m.gruppe=g.gruppe
        LEFT JOIN classroom_lernstand5_nachtest n ON n.auftrag=a.id AND n.mitglied=m.id
        LEFT JOIN classroom_lernstand5_vergabe v ON v.auftrag=a.id
        LEFT JOIN classroom_lernstand5_aufbewahrung w ON w.auftrag=a.id
        LEFT JOIN classroom_lernstand5_mit_tageswerten t ON t.auftrag=a.id
        LEFT JOIN classroom_pseudonyme p ON p.auftrag_id=a.id AND p.pseudonym=m.kuerzel AND p.quelle='gruppe'
        LEFT JOIN classroom_fortschritt f ON f.pseudonym_id=p.id AND f.status='erledigt'
            AND f.pos>=0 AND f.pos<json_array_length(a.positionen)
        WHERE x.portal=1 AND {bedingung}
        GROUP BY a.id,m.id ORDER BY a.id DESC,m.kuerzel""", params)
    return [Foerderdaten(*row) for row in rows]


class Rundensumme(NamedTuple):
    runden: int = 0
    versuche: int = 0
    richtig: int | None = 0
    selbst: int | None = 0

    def plus(self, andere):
        # Fehlende Angaben in alten Runden dürfen nicht wie null Treffer wirken.
        return Rundensumme(*(a + b if a is not None and b is not None else None
                             for a, b in zip(self, andere, strict=True)))


def rundenstand(bereiche, runden):
    """Erster Übungstag pro Position und Summen je Schuldatum und Kompetenzbereich."""
    erste = [None] * len(bereiche)
    tage = {}
    for pos, zeit, n, richtig, selbst in runden:
        bereich = bereiche[pos]
        if bereich is None or type(n) is not int or n <= 0:
            continue
        tag = schultag(zeit).isoformat()
        if erste[pos] is None or tag < erste[pos]:
            erste[pos] = tag
        if type(richtig) is not int or not 0 <= richtig <= n:
            richtig = None
        if richtig is None or type(selbst) is not int or not 0 <= selbst <= richtig:
            selbst = None
        key = (bereich, tag)
        tage[key] = tage.get(key, Rundensumme()).plus(Rundensumme(1, n, richtig, selbst))
    return list(zip(bereiche, erste, strict=True)), [(i, tag, werte) for (i, tag), werte in tage.items()]


def foerderverlauf_sichern(db, heute):
    """In der Transaktion der automatischen Auftragslöschung aufrufen."""
    db.execute("DELETE FROM classroom_lernstand5_verlauf WHERE bis < ?", (heute,))
    rows = foerderdaten(db, heute, abgelaufen=True)
    for row in rows:
        uebungen, tage = rundenstand(json.loads(row.bereiche), json.loads(row.runden))
        eintrag = db.execute("""INSERT INTO classroom_lernstand5_verlauf
            (erhebung,vergabe,ende,bis,erledigt,uebungen) VALUES(?,?,?,?,?,?)""",
            (row.test, schultag(row.start).isoformat(), row.ende, verlauf_bis(row.ende), row.erledigt,
             json.dumps(uebungen)))
        if row.mit_tageswerten:
            db.execute("INSERT INTO classroom_lernstand5_tageswerte(verlauf,werte) VALUES(?,?)",
                       (eintrag.lastrowid, json.dumps(tage)))
        if row.auswahl is not None:
            db.execute("""UPDATE classroom_lernstand5_nachtest SET auftrag=NULL,verlauf=?
                          WHERE auftrag=? AND mitglied=?""", (eintrag.lastrowid, row.auftrag, row.person))
    # Der Auftrag bleibt nach seinem Ende bestehen: jeden nur einmal in den Verlauf übertragen.
    db.executemany("DELETE FROM classroom_lernstand5_aufbewahrung WHERE auftrag=?", {(row.auftrag,) for row in rows})
