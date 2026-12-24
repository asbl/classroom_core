"""Eigene Fassungen einer Lehrkraft von veröffentlichten Präsentationen (ohne Rückfluss)."""

import sqlite3

TABELLEN = ("classroom_materialkopien",)


def schema(db: sqlite3.Connection) -> None:
    # `betrachter` ist die Prüfsumme des Folienbetrachters, mit dem das Deck veröffentlicht wurde.
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_materialkopien (
        id INTEGER PRIMARY KEY,
        lehrer INTEGER NOT NULL REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
        klasse TEXT NOT NULL,
        titel TEXT NOT NULL,
        betrachter TEXT NOT NULL,
        inhalt BLOB NOT NULL,
        erstellt TEXT NOT NULL,
        geaendert TEXT NOT NULL
    ) STRICT""")
