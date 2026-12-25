"""Gemeinsamer Eingang für Rückmeldungen von Lernenden, Lehrkräften und Eltern.

Zwei Quellen, eine Liste:

- **Prüfanlässe** (`signale`) werden bei jedem Aufruf aus vorhandenen Lerndaten berechnet: Bewertungen mit
  Grund, Fehlerquote, häufigste Fehlertypen. Sie werden nicht kopiert und verschwinden mit den Lerndaten.
- **Einträge** (`classroom_rueckmeldungen`) sind Meldungen und eigene Vorhaben mit Status, Bereich und
  Aufwand. Ein übernommener Prüfanlass enthält nur Zahlen, keine Kommentare und keine Kennungen.

Datenschutz: Elternmeldungen enthalten weder Name noch Kennung, IP oder Uhrzeit (nur das Datum).
`bereinigen` leert Freitexte 180 Tage nach Abschluss, spätestens nach einem Jahr.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from collections import Counter
from datetime import date, timedelta

from .catalog.schema_v1 import einsatz_teile
from .feedback import GRUENDE, auswertung

TABELLEN = ("classroom_elternlinks", "classroom_rueckmeldungen")

QUELLEN = {"lehrkraft": "Lehrkraft", "eltern": "Eltern", "daten": "Lerndaten", "idee": "Eigene Idee",
           "betrieb": "Betrieb"}
ARTEN = {**GRUENDE, "zeit": "Zeit reicht nicht", "wunsch": "Wunsch", "sonst": "Sonstiges", "lob": "Läuft gut"}
STATUS = {"neu": "Neu", "geplant": "Geplant", "behoben": "Behoben", "nicht": "Bewusst nicht"}
OFFEN = ("neu", "geplant")
BEREICHE = {"material": "Material", "uebungen": "Übungen", "classroom": "Classroom", "technik": "Technik und Betrieb"}
AUFWAND = {"S": "S · unter 1 Stunde", "M": "M · bis 1 Tag", "L": "L · mehr als 1 Tag"}

MAX_TEXT = 1000
MAX_TITEL = 200
MAX_ELTERN_JE_TAG = 60      # je Link; bremst Missbrauch, ohne IP-Adressen zu speichern
MIN_AUFGABEN = 15           # darunter ist eine Fehlerquote nicht aussagekräftig
FEHLERQUOTE = 0.2
MIN_STIMMEN = 3             # wie in der Statistik: Quoten erst ab drei Beobachtungen
NEGATIVQUOTE = 0.33


def schema(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_elternlinks (
        id INTEGER PRIMARY KEY,
        lehrer INTEGER NOT NULL REFERENCES classroom_lehrer(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        token TEXT NOT NULL UNIQUE,
        bis TEXT NOT NULL
    ) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS classroom_rueckmeldungen (
        id INTEGER PRIMARY KEY,
        erstellt TEXT NOT NULL,
        quelle TEXT NOT NULL,
        art TEXT NOT NULL,
        lehrer INTEGER REFERENCES classroom_lehrer(id) ON DELETE SET NULL,
        elternlink INTEGER REFERENCES classroom_elternlinks(id) ON DELETE SET NULL,
        gruppe TEXT NOT NULL DEFAULT '',
        klasse TEXT NOT NULL DEFAULT '',
        bezug TEXT NOT NULL DEFAULT '',
        titel TEXT NOT NULL,
        text TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'neu',
        bereich TEXT NOT NULL DEFAULT '',
        aufwand TEXT NOT NULL DEFAULT '',
        antwort TEXT NOT NULL DEFAULT '',
        oeffentlich INTEGER NOT NULL DEFAULT 0,
        erledigt TEXT NOT NULL DEFAULT ''
    ) STRICT""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_rueckmeldungen_status ON classroom_rueckmeldungen(status)")
    if "grund" not in {row[1] for row in db.execute("PRAGMA table_info(classroom_feedback)")}:
        db.execute("ALTER TABLE classroom_feedback ADD COLUMN grund TEXT NOT NULL DEFAULT ''")


# ---------------------------------------------------------------- Einträge

def _zeilen(cursor) -> list[dict]:
    namen = [spalte[0] for spalte in cursor.description]
    return [dict(zip(namen, zeile)) for zeile in cursor]


def melden(db: sqlite3.Connection, *, quelle: str, art: str, titel: str, text: str = "", lehrer: int | None = None,
           elternlink: int | None = None, gruppe: str = "", klasse: str = "", bezug: str = "") -> int:
    titel, text = titel.strip(), text.strip()
    if quelle not in QUELLEN or art not in ARTEN or not 1 <= len(titel) <= MAX_TITEL or len(text) > MAX_TEXT:
        raise ValueError("Ungültige Rückmeldung")
    with db:
        return db.execute(
            "INSERT INTO classroom_rueckmeldungen(erstellt,quelle,art,lehrer,elternlink,gruppe,klasse,bezug,titel,text)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (date.today().isoformat(), quelle, art, lehrer, elternlink, gruppe, klasse, bezug, titel, text)).lastrowid


def bearbeiten(db: sqlite3.Connection, ident: int, *, status: str, bereich: str = "", aufwand: str = "",
               antwort: str = "", oeffentlich: bool = False) -> None:
    antwort = antwort.strip()
    if (status not in STATUS or bereich not in ("", *BEREICHE) or aufwand not in ("", *AUFWAND)
            or len(antwort) > MAX_TEXT):
        raise ValueError("Ungültiger Status")
    if status == "behoben" and not (bereich and aufwand):
        raise ValueError("Zum Abschließen Bereich und Aufwand angeben.")
    if oeffentlich and not (status == "behoben" and antwort):
        raise ValueError("Veröffentlichen geht nur mit einer Antwort und dem Status „Behoben“.")
    with db:
        geaendert = db.execute(
            "UPDATE classroom_rueckmeldungen SET status=?,bereich=?,aufwand=?,antwort=?,oeffentlich=?,"
            "erledigt=CASE WHEN ? THEN '' WHEN erledigt='' THEN ? ELSE erledigt END WHERE id=?",
            (status, bereich, aufwand, antwort, int(oeffentlich), status in OFFEN, date.today().isoformat(), ident))
        if not geaendert.rowcount:
            raise LookupError(ident)


def liste(db: sqlite3.Connection, lehrer: int | None = None) -> list[dict]:
    """Alle Einträge (Administration) oder die eigenen Meldungen samt Elternmeldungen der eigenen Links."""
    sql = "SELECT r.*, l.username FROM classroom_rueckmeldungen r LEFT JOIN classroom_lehrer l ON l.id=r.lehrer"
    params: tuple = ()
    if lehrer is not None:
        sql += " WHERE r.lehrer=?"
        params = (lehrer,)
    return _zeilen(db.execute(sql + " ORDER BY r.id DESC", params))


def verbesserungen(db: sqlite3.Connection, klasse: str = "", anzahl: int = 3) -> list[str]:
    """Veröffentlichte Antworten der letzten 90 Tage: allgemeine und die der angegebenen Klasse."""
    seit = (date.today() - timedelta(days=90)).isoformat()
    return [row[0] for row in db.execute(
        "SELECT antwort FROM classroom_rueckmeldungen WHERE oeffentlich=1 AND status='behoben' AND erledigt>=?"
        " AND klasse IN ('',?) ORDER BY erledigt DESC,id DESC LIMIT ?", (seit, klasse, anzahl))]


def aufwand(db: sqlite3.Connection, seit: str = "") -> list[dict]:
    """Abgeschlossene Einträge je Anlass und Bereich mit Anzahl je Größe."""
    gruppen: dict[tuple, Counter] = {}
    for quelle, bereich, groesse, anzahl in db.execute(
            "SELECT quelle,bereich,aufwand,count(*) FROM classroom_rueckmeldungen"
            " WHERE status='behoben' AND erledigt>=? GROUP BY 1,2,3", (seit,)):
        gruppen.setdefault((quelle, bereich), Counter())[groesse] += anzahl
    return [{"quelle": quelle, "bereich": bereich, **{g: zahlen[g] for g in AUFWAND}}
            for (quelle, bereich), zahlen in sorted(gruppen.items(), key=lambda item: -sum(item[1].values()))]


def bereinigen(db: sqlite3.Connection, heute: str) -> int:
    """Freitexte 180 Tage nach Abschluss, spätestens nach 365 Tagen leeren. Zahlen und Status bleiben."""
    tag = date.fromisoformat(heute)
    db.execute("DELETE FROM classroom_elternlinks WHERE bis<?", (heute,))
    fertig, alt = ((tag - timedelta(days=tage)).isoformat() for tage in (180, 365))
    return db.execute("UPDATE classroom_rueckmeldungen SET text='' WHERE text!='' AND"
                      " (erstellt<? OR (erledigt!='' AND erledigt<?))", (alt, fertig)).rowcount


# ---------------------------------------------------------------- Elternlinks

def link_anlegen(db: sqlite3.Connection, lehrer: int, name: str, bis: str) -> str:
    name = name.strip()
    ende = date.fromisoformat(bis)
    if not 1 <= len(name) <= 24 or not date.today() <= ende <= date.today() + timedelta(days=366):
        raise ValueError("Ungültiger Elternlink")
    token = secrets.token_urlsafe(24)
    with db:
        db.execute("INSERT INTO classroom_elternlinks(lehrer,name,token,bis) VALUES(?,?,?,?)",
                   (lehrer, name, token, ende.isoformat()))
    return token


def links(db: sqlite3.Connection, lehrer: int) -> list[dict]:
    return _zeilen(db.execute("SELECT id,name,token,bis FROM classroom_elternlinks WHERE lehrer=? AND bis>=?"
                              " ORDER BY name,id", (lehrer, date.today().isoformat())))


def link_widerrufen(db: sqlite3.Connection, lehrer: int, ident: int) -> None:
    with db:
        db.execute("DELETE FROM classroom_elternlinks WHERE id=? AND lehrer=?", (ident, lehrer))


def link_pruefen(db: sqlite3.Connection, token: str) -> dict | None:
    zeilen = _zeilen(db.execute(
        "SELECT k.id,k.name,k.lehrer FROM classroom_elternlinks k JOIN classroom_lehrer l ON l.id=k.lehrer"
        " WHERE k.token=? AND k.bis>=? AND l.aktiv=1", (token, date.today().isoformat())))
    return zeilen[0] if zeilen else None


def eltern_voll(db: sqlite3.Connection, link: int) -> bool:
    return db.execute("SELECT count(*) FROM classroom_rueckmeldungen WHERE elternlink=? AND erstellt=?",
                      (link, date.today().isoformat())).fetchone()[0] >= MAX_ELTERN_JE_TAG


# ---------------------------------------------------------------- Prüfanlässe

def _leer(klasse: str, stunde: str, kennung: str) -> dict:
    return {"klasse": klasse, "stunde": stunde, "kennung": kennung, "titel": kennung, "n": 0, "wrong": 0,
            "fehler": Counter(), "hilfreich": 0, "nicht_hilfreich": 0, "gruende": Counter(), "texte": [],
            "antworten": Counter()}


def _falsche(antworten: list, codes: list, geloest: bool) -> list:
    """Falsche Antworten eines Versuchs, passend zu den Fehlertypen.

    Die Apps protokollieren auch richtige Zwischenschritte. Nur wenn höchstens die letzte Antwort richtig
    war, ist die Zuordnung eindeutig; sonst lieber kein Beispiel als ein falsches.
    """
    falsch = antworten[:-1] if geloest else antworten
    return falsch if len(falsch) == len(codes) else []


def fehlername(typ: str) -> str:
    """Lesbarer Name einer Fehlerkennung aus den Apps, etwa ZU_FRUEH_AUFGEHOERT."""
    if typ == "SONST":
        return "Nicht zugeordnet"
    text = typ.replace("_", " ").lower()
    for ascii_, umlaut in (("ae", "ä"), ("oe", "ö"), ("ue", "ü")):
        text = re.sub(rf"(?<![aeiouq]){ascii_}", umlaut, text)
    return text[:1].upper() + text[1:]


def _aufgaben(db, reader, daten) -> None:
    """Aufgaben- und Rundendaten der Materialseite, nur für die aktuell veröffentlichte App-Version."""
    from .appstats import set_versionen
    from .stats import err_codes, load_manifest, manifest_index, runden_fehler, runden_zahlen

    for (klasse,) in db.execute("SELECT DISTINCT klasse FROM codes WHERE revoked=0").fetchall():
        manifest = load_manifest(reader, klasse)
        index, versionen = manifest_index(manifest), set_versionen(manifest)
        for art, stunde, set_id, version, roh in db.execute(
                "SELECT e.type,e.stunde,e.set_id,e.version,e.data FROM events e JOIN codes c ON c.id=e.code_id"
                " WHERE c.klasse=? AND c.revoked=0 AND e.type IN ('task','round')", (klasse,)):
            meta = index.get((stunde or "", set_id))
            if not meta:
                continue        # nicht mehr veröffentlicht: kein Anlass zum Handeln
            aktuell = versionen.get((meta["stunde"], set_id))
            if version and aktuell and version != aktuell:
                continue        # die Übung wurde seitdem überarbeitet
            try:
                werte = json.loads(roh)
            except ValueError:
                continue
            if not isinstance(werte, dict):
                continue
            eintrag = daten.setdefault((klasse, meta["stunde"], set_id), _leer(klasse, meta["stunde"], set_id))
            eintrag["titel"] = meta["titel"]
            if art == "round":
                # Ältere Apps melden Aufgaben und Runde; nur die Ansicht meldet die Runde allein.
                zahlen = runden_zahlen(werte) if werte.get("ansicht") else None
                if zahlen:
                    richtig, hilfe, gesamt = zahlen
                    eintrag["n"] += gesamt
                    eintrag["wrong"] += gesamt - richtig - hilfe
                    eintrag["fehler"].update(runden_fehler(werte))
                continue
            eintrag["n"] += 1
            eintrag["wrong"] += int(werte.get("ok") != 1)
            codes = err_codes(werte)
            eintrag["fehler"].update(codes)
            antworten = werte.get("answer")
            if "SONST" in codes and isinstance(antworten, list):
                frage = werte.get("q") or werte.get("task")
                for code, antwort in zip(codes, _falsche(antworten, codes, werte.get("ok") == 1)):
                    if code == "SONST" and isinstance(frage, str) and isinstance(antwort, (str, int, float)):
                        eintrag["antworten"][f"{frage[:60]} → {str(antwort)[:30]}"] += 1
        for blatt in auswertung(db, klasse, manifest)["materialien"]:
            if not blatt["datum"] and not blatt["pdf"] and not blatt["uebung"]:
                continue
            key = klasse, blatt["stunde"], blatt["material"]
            eintrag = daten.setdefault(key, _leer(*key))
            eintrag["titel"] = blatt["titel"]
            eintrag["hilfreich"] += blatt["hilfreich"]
            eintrag["nicht_hilfreich"] += blatt["nicht_hilfreich"]
            eintrag["gruende"].update(blatt["gruende"])
            eintrag["texte"] += [t["text"] for t in blatt["texte"]]


def _auftraege(db, daten, lehrer) -> None:
    from .lernstatistik import auftragsdaten, auftragsgruppen

    auftraege = db.execute(
        "SELECT id,positionen,lehrer_id FROM classroom_auftraege ORDER BY id").fetchall()
    runden, fortschritt = auftragsdaten(db) if auftraege else ({}, {})
    for nummer, roh, besitzer in auftraege:
        positionen = json.loads(roh)
        gruppen = auftragsgruppen(db, nummer, positionen, lokal=True, runden=runden.get(nummer, ()),
                                  fortschritt=fortschritt.get(nummer, ()))
        for position, gruppe in zip(positionen, gruppen):
            stunde, set_id = einsatz_teile(gruppe["set_id"])
            key = gruppe["klasse"], stunde or gruppe["stunde"], set_id
            eintrag = daten.setdefault(key, _leer(*key))
            eintrag["titel"] = position.get("titel") or set_id
            eintrag["n"] += gruppe["n"]
            eintrag["wrong"] += gruppe["wrong"]
            eintrag["fehler"].update(gruppe["fehler_alle"])
            eintrag["hilfreich"] += gruppe["feedback"]["hilfreich"]
            eintrag["nicht_hilfreich"] += gruppe["feedback"]["nicht_hilfreich"]
            eintrag["gruende"].update(gruppe["gruende"])
            if besitzer == lehrer:      # Kommentare aus fremden Aufträgen bleiben bei deren Lehrkraft
                eintrag["texte"] += gruppe.get("kommentare", [])


def signale(db: sqlite3.Connection, reader, lehrer: int | None = None, anzahl: int = 15) -> list[dict]:
    """Auffällige Übungen und Blätter. Reihenfolge: defekte Technik, negative Stimmen, falsche Aufgaben."""
    daten: dict[tuple, dict] = {}
    _aufgaben(db, reader, daten)
    _auftraege(db, daten, lehrer)
    bekannt = {bezug: (status, erledigt) for bezug, status, erledigt in db.execute(
        "SELECT bezug,status,erledigt FROM classroom_rueckmeldungen WHERE quelle='daten' ORDER BY id")}
    ergebnis = []
    for (klasse, stunde, kennung), e in daten.items():
        stimmen = e["hilfreich"] + e["nicht_hilfreich"]
        e["quote"] = e["wrong"] / e["n"] if e["n"] >= MIN_AUFGABEN else None
        e["negativquote"] = e["nicht_hilfreich"] / stimmen if stimmen >= MIN_STIMMEN else None
        anlass = []
        if e["gruende"]["technik"]:
            anlass.append("Technik prüfen")
        if (e["negativquote"] or 0) >= NEGATIVQUOTE:
            anlass.append("Feedback prüfen")
        if (e["quote"] or 0) >= FEHLERQUOTE:
            anlass.append("Viele Fehler")
        if not anlass:
            continue
        summe = sum(e["fehler"].values())
        e["unklar"] = e["fehler"]["SONST"] / summe if summe else None
        # Einzelantworten könnten Persönliches enthalten: nur mehrfach gleiche zeigen.
        e["antworten"] = [(text, n) for text, n in e["antworten"].most_common(3) if n > 1]
        e["fehler"] = e["fehler"].most_common(3)
        e["bezug"] = f"daten|{klasse}|{stunde}|{kennung}"
        e["anlass"] = anlass
        e["status"], e["erledigt"] = bekannt.get(e["bezug"], ("", ""))
        ergebnis.append(e)
    ergebnis.sort(key=lambda e: (-e["gruende"]["technik"], -e["nicht_hilfreich"], -e["wrong"], e["titel"]))
    return ergebnis[:anzahl]


def zusammenfassung(signal: dict) -> str:
    """Text für einen übernommenen Prüfanlass: nur Zahlen, keine Kommentare."""
    teile = [", ".join(signal["anlass"])]
    if signal["n"]:
        teile.append(f"{signal['wrong']} von {signal['n']} Aufgaben falsch")
    if signal["nicht_hilfreich"]:
        teile.append(f"{signal['nicht_hilfreich']} × nicht hilfreich")
    teile += [f"{GRUENDE[g]}: {n}" for g, n in signal["gruende"].items() if g in GRUENDE and n]
    teile += [f"{fehlername(typ)}: {n}" for typ, n in signal["fehler"]]
    return " · ".join(teile)[:MAX_TEXT]
