"""Bereichskonten: Anmeldungen, die ausschließlich einzelne Bereiche öffnen.

Sie liegen bewusst nicht in ``classroom_lehrer`` und haben eigene Sitzungen. Keine Prüfung
für Lehrkräfte sieht sie, auch nicht nach der Rückkehr zu einem älteren Stand.
"""

TABELLEN = ('classroom_bereichskonten', 'classroom_bereichsrechte', 'classroom_bereichssitzungen')


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_bereichskonten (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        passwort_hash TEXT NOT NULL,
        created TEXT NOT NULL
    ) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_bereichsrechte (
        konto INTEGER NOT NULL REFERENCES classroom_bereichskonten(id) ON DELETE CASCADE,
        recht TEXT NOT NULL,
        PRIMARY KEY(konto,recht)
    ) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_bereichssitzungen (
        token_hash TEXT PRIMARY KEY,
        konto INTEGER NOT NULL REFERENCES classroom_bereichskonten(id) ON DELETE CASCADE,
        exp TEXT NOT NULL
    ) STRICT""")
