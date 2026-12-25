"""Eigene Fassungen einer Lehrkraft von veröffentlichten Materialien (ohne Rückfluss)."""

import sqlite3

TABELLEN = ("classroom_materialkopien", "classroom_arbeitsblattkopien", "classroom_arbeitsblatt_renderpakete")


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
    # Eigene QMD-/Markdown-Kopie eines Arbeitsblatts; bearbeitet mit dem gemeinsamen
    # material-editor-Bundle, gespeichert als Text, nie zurück in das Release oder die Werkstatt.
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_arbeitsblattkopien (
        id INTEGER PRIMARY KEY,
        lehrer INTEGER NOT NULL REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
        klasse TEXT NOT NULL,
        titel TEXT NOT NULL,
        vorlage TEXT NOT NULL,
        inhalt BLOB NOT NULL,
        erstellt TEXT NOT NULL,
        geaendert TEXT NOT NULL
    ) STRICT""")
    # Das ZIP bleibt getrennt von der bearbeitbaren Textkopie. So ist die
    # Erweiterung additiv und ältere Kopien ohne Renderpaket bleiben lesbar.
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_arbeitsblatt_renderpakete (
        kopie_id INTEGER PRIMARY KEY REFERENCES classroom_arbeitsblattkopien(id) ON DELETE CASCADE,
        inhalt BLOB NOT NULL
    ) STRICT""")
