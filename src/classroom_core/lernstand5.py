"""Lernstand 5 Mathematik, Auswertungsregeln der Lernstand21-Vorlage."""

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
