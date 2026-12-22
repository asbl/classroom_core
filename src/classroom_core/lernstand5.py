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


def verknuepfen(db, auftrag, ziel, erhebungen):
    """Innerhalb der Auftragsvergabe prüfen und binden, auch bei parallelem Nachtest."""
    from .classroom_basis import ClassroomError

    if not ziel or set(ziel) != set(erhebungen):
        raise ClassroomError(409, "Die Auswahl der Teilnehmenden hat sich geändert.")
    for mid, ident in erhebungen.items():
        row = db.execute("""SELECT id FROM classroom_lernstand5 WHERE mitglied=?
            ORDER BY datum DESC LIMIT 1""", (mid,)).fetchone()
        if not row or row[0] != ident:
            raise ClassroomError(409, "Der Lernstand hat sich geändert. Bitte die Förderung erneut planen.")
        db.execute("""INSERT INTO classroom_lernstand5_auftraege(auftrag,mitglied,erhebung)
                      VALUES(?,?,?)""", (auftrag, mid, ident))
