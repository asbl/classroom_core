"""Ergebnisse je Kompetenz in Aufträgen: Welche Aufgabe fiel der Klasse schwer?

Gespeichert wird je Pseudonym, Position und Kompetenz nur der erste Versuch als Punktzahl, nie eine Antwort.
Spätere Versuche nach der Rückmeldung würden die Schwierigkeit verdecken.
"""

import sqlite3

TABELLEN = ("kompetenztest_ergebnisse",)
MIN_PERSONEN = 3          # darunter ließe sich auf einzelne Lernende schließen


def schema(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS kompetenztest_ergebnisse (
        pseudonym_id INTEGER NOT NULL REFERENCES classroom_pseudonyme(id) ON DELETE CASCADE,
        pos INTEGER NOT NULL,
        kompetenz TEXT NOT NULL,
        richtig INTEGER NOT NULL,
        gesamt INTEGER NOT NULL CHECK(gesamt > 0 AND richtig BETWEEN 0 AND gesamt),
        PRIMARY KEY(pseudonym_id, pos, kompetenz)
    ) STRICT""")


def merken(db: sqlite3.Connection, pseudonym_id: int, pos: int, ergebnis: dict) -> None:
    """Ersten Versuch je Kompetenz festhalten; `ergebnis` stammt aus `kompetenztest.auswerten`."""
    with db:
        db.executemany("INSERT OR IGNORE INTO kompetenztest_ergebnisse VALUES (?,?,?,?,?)",
                       [(pseudonym_id, pos, k["id"], k["richtig"], k["gesamt"]) for k in ergebnis["kompetenzen"]])


def je_kompetenz(db: sqlite3.Connection, auftrag_id: int) -> dict[int, list[dict]]:
    """{Position: [{kompetenz, personen, quote}]}, schwerste zuerst, erst ab `MIN_PERSONEN` Personen."""
    out: dict[int, list[dict]] = {}
    for pos, kompetenz, personen, quote in db.execute(
            "SELECT e.pos, e.kompetenz, COUNT(*), 1.0 * SUM(e.richtig) / SUM(e.gesamt) AS quote"
            " FROM kompetenztest_ergebnisse e JOIN classroom_pseudonyme p ON p.id = e.pseudonym_id"
            " WHERE p.auftrag_id = ? GROUP BY e.pos, e.kompetenz HAVING COUNT(*) >= ?"
            " ORDER BY e.pos, quote, e.kompetenz", (auftrag_id, MIN_PERSONEN)):
        out.setdefault(pos, []).append({"kompetenz": kompetenz, "personen": personen, "quote": quote})
    return out
