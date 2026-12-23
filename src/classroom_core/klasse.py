"""Einstellungen der Lehrkraft je Klasse, die über dem veröffentlichten Manifest liegen.

Das Manifest kommt per Publish aus der Materialwerkstatt und wird bei jedem Publish ersetzt;
was die Lehrkraft im Dashboard entscheidet, liegt deshalb hier in der Datenbank und wird beim
Laden der Einstiegsseite (GET /api/whoami) mitgeliefert:

1. Förderzuweisungen (Hotspot → Förderung): Die Lehrkraft hängt zu einem Fehlertyp eine Übung
   oder ein Arbeitsblatt aus dem Manifest an eine Stunde. Ziel „betroffene“: nur Codes, bei
   denen dieser Fehlertyp vorkam (Einzelcodes); Klassencodes sehen sie immer, weil der Server
   die Kinder dort nicht auseinanderhalten kann. Ziel „cockpit“: nur die bei der Bestätigung
   gespeicherten Einzelcodes, unabhängig von späteren Fehlermeldungen.
2. Lösungsfreigabe: je Klasse ein Standard, je Lösungsblatt überschreibbar —
   'sofort' | 'ab_due' (nach dem Abgabetermin der Stunde) | 'gesperrt' (bis zur Freigabe).
   Der Server entscheidet mit seiner Uhr (nicht der des Geräts). Das ist eine Sperre in der
   Oberfläche: die PDF-Pfade stehen weiterhin im öffentlichen Manifest und nginx liefert sie aus.
3. Hervorhebung: Die Lehrkraft markiert eine Stunde als wichtig (Hausaufgabe, Klausurvorbereitung,
   wichtig), optional bis zu einem Tag. Nur dann steht sie oben auf der Einstiegsseite — sonst wird
   nichts automatisch hervorgehoben.

Keine personenbezogenen Daten: Zuweisungen und Freigaben gelten je Klasse.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from .catalog.schema_v1 import einsatz_teile, mit_app_stunde, stunden_id
from .stats import SCHULZEIT, err_codes, load_manifest, manifest_index, parse_due, runden_fehler

KLASSE_RE = re.compile(r"^klasse-\d{2}$")
TYP_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,39}$")
# Förder-Fehlertyp aus Material-Feedback: 'FB_<stunden_id>|<material>' (app/feedback.py)
FB_TYP_RE = re.compile(r"^FB_[0-9A-Za-z_-]{1,128}\|[^|]{1,128}$")


def ist_gueltiger_typ(typ: str) -> bool:
    """Fehlertyp (AUFGABEN-FEHLER), Selbstdiagnose (SD_…) oder Material-Feedback (FB_…)."""
    return bool(TYP_RE.match(typ) or FB_TYP_RE.match(typ))
DATUM_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MODI = ("sofort", "ab_due", "gesperrt")
MODUS_TEXT = {"sofort": "sofort sichtbar", "ab_due": "nach der Abgabe", "gesperrt": "gesperrt"}
ZIELE = ("betroffene", "alle")
GRUENDE = ("hausaufgabe", "klausur", "wichtig")
GRUND_TEXT = {"hausaufgabe": "Hausaufgabe", "klausur": "Klausurvorbereitung", "wichtig": "Wichtig"}
NR_RE = re.compile(r"^Nr\.\s*(\d+)\s*(★{1,3})?")


def now_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def nr_stufe(titel: str) -> tuple[str, int]:
    """„Nr. 7 ★★ …“ -> ('7', 2); ohne Muster ('', 0) — wie parseUebungTitel im Zeitstrahl."""
    m = NR_RE.match(str(titel or ""))
    return (m.group(1), len(m.group(2) or "")) if m else ("", 0)


# ---------------------------------------------------------------- Manifest-Auswahl

def manifest_auswahl(manifest: dict | None) -> dict:
    """Was sich zuweisen lässt: {'stunden': [{datum, titel, due}], 'items': {wert: {...}}}.
    wert = 'set:<set_id>' (Übung) oder 'pdf:<datum>|<name>' (Arbeitsblatt, keine Lösungen)."""
    stunden, items = {}, {}
    for s in (manifest or {}).get("stunden", []) or []:
        datum = str(s.get("datum") or "")
        if not DATUM_RE.match(datum):
            continue
        titel = str(s.get("titel") or "")
        ziel = s.get("id") or datum
        stundenkennung = stunden_id(s)
        stunden.setdefault(ziel, {"key": ziel, "datum": datum, "titel": titel, "due": s.get("due") or ""})
        for u in s.get("uebungen") or []:
            sid, url = str(u.get("set") or ""), str(u.get("url") or "")
            key = f"set:{ziel}:{sid}" if s.get("id") else f"set:{sid}"
            if sid and url.startswith("/") and key not in items:
                nr, stufe = nr_stufe(u.get("titel"))
                if s.get("id"):
                    url = mit_app_stunde(url, stundenkennung, sid)
                items[key] = {"art": "uebung", "set": sid, "url": url, "titel": str(u.get("titel") or sid),
                                       "datum": datum, "stunde": titel, "stunden_id": stundenkennung, "nr": nr, "stufe": stufe,
                                       "gruppe": str(u.get("gruppe") or "")}
        for m in s.get("material") or []:
            name, pdf = str(m.get("name") or ""), str(m.get("pdf") or "")
            if not name or not pdf or m.get("kind") == "loesung" or pdf.startswith(("//", "http")):
                continue
            items.setdefault(f"pdf:{ziel}|{name}", {"art": "pdf", "pdf": pdf, "titel": str(m.get("titel") or name),
                                                      "datum": datum, "stunde": titel, "stunden_id": stundenkennung})
    return {"stunden": sorted(stunden.values(), key=lambda x: x["datum"], reverse=True), "items": items}


def standard_stunde(stunden: list[dict], heute: str) -> str:
    """Vorschlag für die Zielstunde: nächste Abgabe ab heute, sonst die jüngste Stunde."""
    faellig = sorted((s for s in stunden if str(s.get("due") or "")[:10] >= heute), key=lambda s: s["due"])
    if faellig:
        return faellig[0]["key"]
    return stunden[0]["key"] if stunden else ""


def _like_escape(s: str) -> str:
    """LIKE-Wildcards im Suchmuster neutralisieren (Queries nutzen ESCAPE '\\')."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _fehler_anzahl(art: str, d, typ: str) -> int:
    """Vorkommen eines Fehlertyps in einem Aufgaben-Event oder einer Runde der Materialansicht.
    Runden anderer Herkunft wiederholen nur ihre Aufgaben-Events und zählen nicht."""
    if not isinstance(d, dict):
        return 0
    if art == "round":
        return runden_fehler(d).get(typ, 0) if d.get("ansicht") else 0
    return int(typ in err_codes(d))


def fehler_je_set(db: sqlite3.Connection, klasse: str, typ: str) -> dict[str, int]:
    """{set_id: Anzahl Fehlversuche dieses Typs} über alle nicht gesperrten Codes der Klasse."""
    out: dict[str, int] = {}
    for art, set_id, data_json in db.execute(
            "SELECT e.type, e.set_id, e.data FROM events e JOIN codes c ON c.id = e.code_id"
            " WHERE e.type IN ('task','round') AND c.revoked = 0 AND c.klasse = ? AND e.data LIKE ? ESCAPE '\\'",
            (klasse, f'%"{_like_escape(typ)}"%')):
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        anzahl = _fehler_anzahl(art, d, typ)
        if anzahl:
            key = set_id or ""
            out[key] = out.get(key, 0) + anzahl
    return out


def vorschlaege(auswahl: dict, je_set: dict[str, int]) -> list[str]:
    """Passende Förderübungen zu einem Fehlertyp: je Set mit diesem Fehler die leichteste Stufe
    derselben Nummer in derselben Stunde (★ vor ★★), nach Fehlerzahl absteigend."""
    items = auswahl["items"]
    out: list[str] = []
    for set_id, _n in sorted(je_set.items(), key=lambda x: -x[1]):
        for key, quelle in items.items():
            if quelle.get("set") != set_id:
                continue
            verwandt = [(k, it) for k, it in items.items() if it["art"] == "uebung" and it["stunden_id"] == quelle["stunden_id"]
                        and quelle["nr"] and it["nr"] == quelle["nr"] and it["gruppe"] == quelle["gruppe"]]
            k, _ = min(verwandt, key=lambda kv: (kv[1]["stufe"] or 1, kv[0]), default=(key, quelle))
            if k not in out:
                out.append(k)
    return out[:6]


# ---------------------------------------------------------------- Förderzuweisungen

def foerder_anlegen(db: sqlite3.Connection, klasse: str, stunde: str, item: dict, titel: str,
                    typ: str, ziel: str, *, empfaenger=None) -> int:
    if not KLASSE_RE.match(klasse):
        raise ValueError("Unbekannte Klasse.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", stunde):
        raise ValueError("Bitte eine Stunde wählen.")
    if typ and not ist_gueltiger_typ(typ):
        raise ValueError("Ungültiger Fehlertyp.")
    if ziel not in ZIELE:
        raise ValueError("Ungültiges Ziel.")
    titel = " ".join(str(titel or "").split())[:120] or item["titel"]
    if empfaenger is not None:
        if not empfaenger or ziel != "betroffene":
            raise ValueError("Keine passende Cockpit-Zielgruppe.")
        ziel = "cockpit"
    with db:
        cur = db.execute(
            "INSERT INTO foerder (klasse, stunde, titel, url, pdf, fehlertyp, ziel, created)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (klasse, stunde, titel, item.get("url") or None, item.get("pdf") or None, typ or None, ziel,
             datetime.now(timezone.utc).isoformat(timespec="seconds")))
        if empfaenger:
            db.executemany("INSERT INTO foerder_empfaenger (foerder_id, code_id) VALUES (?, ?)",
                           [(cur.lastrowid, code_id) for code_id in empfaenger])
    return cur.lastrowid


def foerder_liste(db: sqlite3.Connection, klasse: str) -> list[dict]:
    return [{"id": r[0], "stunde": r[1], "titel": r[2], "url": r[3], "pdf": r[4], "fehlertyp": r[5],
             "ziel": r[6], "created": r[7]}
            for r in db.execute("SELECT id, stunde, titel, url, pdf, fehlertyp, ziel, created FROM foerder"
                                " WHERE klasse = ? ORDER BY stunde DESC, id", (klasse,))]


def foerder_entfernen(db: sqlite3.Connection, foerder_id: int) -> bool:
    with db:
        cur = db.execute("DELETE FROM foerder WHERE id = ?", (foerder_id,))
    return cur.rowcount > 0


def hatte_fehler(db: sqlite3.Connection, code_id: int, typ: str) -> bool:
    for art, data_json in db.execute(
            "SELECT type, data FROM events WHERE code_id = ? AND type IN ('task','round') AND data LIKE ? ESCAPE '\\'",
            (code_id, f'%"{_like_escape(typ)}"%')):
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        if _fehler_anzahl(art, d, typ):
            return True
    return False


def foerder_fuer(db: sqlite3.Connection, klasse: str, code_id: int | None = None, kind: str = "einzeln",
                manifest: dict | None = None) -> list[dict]:
    """Zuweisungen, die dieser Code sieht (code_id None = Lehrkraft-Vorschau: alle).
    Für die Einstiegsseite nur, was sie braucht — kein Fehlertyp-Kürzel."""
    from .diagnose import ist_sd_typ, ueben_angekreuzt      # hier importiert: diagnose nutzt klasse.nr_stufe
    from .feedback import hatte_nicht_hilfreich, ist_fb_typ
    out = []
    publiziert = {s["id"] for s in (manifest or {}).get("stunden", []) if s.get("id")}
    index = manifest_index(manifest) if publiziert else {}
    for f in foerder_liste(db, klasse):
        if code_id is not None and f["ziel"] == "cockpit":
            if kind != "einzeln" or not db.execute(
                    "SELECT 1 FROM foerder_empfaenger WHERE foerder_id=? AND code_id=?",
                    (f["id"], code_id)).fetchone():
                continue
        if code_id is not None and kind != "klasse" and f["ziel"] == "betroffene" and f["fehlertyp"]:
            # Fehlertyp aus den Übungen, Selbstdiagnose-Nummer (SD_…: „Übe ich noch“ angekreuzt)
            # oder Material-Feedback (FB_…: neueste Meldung „nicht hilfreich“)
            if ist_sd_typ(f["fehlertyp"]):
                betroffen = ueben_angekreuzt(db, klasse, code_id, f["fehlertyp"], manifest)
            elif ist_fb_typ(f["fehlertyp"]):
                betroffen = hatte_nicht_hilfreich(db, code_id, f["fehlertyp"], manifest)
            else:
                betroffen = hatte_fehler(db, code_id, f["fehlertyp"])
            if not betroffen:
                continue
        e = {"stunde": f["stunde"], "titel": f["titel"]}
        if f["url"]:
            e["url"] = f["url"]
            if index:
                query = parse_qs(urlsplit(f["url"]).query)
                set_stunde, set_id = einsatz_teile(query.get("set", [""])[0])
                meta = index.get((set_stunde or query.get("stunde", [""])[0], set_id))
                if meta and meta["stunde"] in publiziert:
                    e["url"] = mit_app_stunde(f["url"], meta["stunde"], set_id)
        if f["pdf"]:
            e["pdf"] = f["pdf"]
        if code_id is None:
            e["ziel"] = f["ziel"]
        out.append(e)
    return out


# ---------------------------------------------------------------- Lösungsfreigabe

def freigabe_lesen(db: sqlite3.Connection, klasse: str) -> dict[str, str]:
    """{'*': Klassen-Standard, '<datum>|<name>': Modus je Lösungsblatt}."""
    return {blatt: modus for blatt, modus in
            db.execute("SELECT blatt, modus FROM loesung_freigabe WHERE klasse = ?", (klasse,))}


def freigabe_speichern(db: sqlite3.Connection, klasse: str, werte: dict[str, str]) -> None:
    """werte: {'*': modus, '<datum>|<name>': modus oder '' (= Standard der Klasse)}."""
    if not KLASSE_RE.match(klasse):
        raise ValueError("Unbekannte Klasse.")
    with db:
        for blatt, modus in werte.items():
            if blatt != "*" and not re.match(r"^\d{4}-\d{2}-\d{2}\|.{1,200}$", blatt):
                raise ValueError("Ungültiges Blatt.")
            if modus and modus not in MODI:
                raise ValueError("Ungültige Einstellung.")
            if not modus or (blatt == "*" and modus == "sofort"):
                db.execute("DELETE FROM loesung_freigabe WHERE klasse = ? AND blatt = ?", (klasse, blatt))
            else:
                db.execute("INSERT INTO loesung_freigabe (klasse, blatt, modus) VALUES (?, ?, ?)"
                           " ON CONFLICT (klasse, blatt) DO UPDATE SET modus = excluded.modus",
                           (klasse, blatt, modus))


def loesungsblaetter(manifest: dict | None) -> list[dict]:
    """Alle Lösungen im Manifest: [{key, datum, stunde, titel, due}] (key = '<datum>|<name>')."""
    out, seen = [], set()
    for s in (manifest or {}).get("stunden", []) or []:
        datum = str(s.get("datum") or "")
        for m in s.get("material") or []:
            name = str(m.get("name") or "")
            if m.get("kind") != "loesung" or not name or not m.get("pdf"):
                continue
            key = f"{datum}|{name}"
            if key in seen:
                continue
            seen.add(key)
            out.append({"key": key, "datum": datum, "stunde": str(s.get("titel") or ""),
                        "titel": str(m.get("titel") or name), "due": s.get("due") or ""})
    out.sort(key=lambda x: (x["datum"], x["titel"]), reverse=True)
    return out


def loesungen_gesperrt(db: sqlite3.Connection, webroot, klasse: str, jetzt: int | None = None,
                       manifest: dict | None = None) -> dict[str, dict]:
    """Gesperrte Lösungen jetzt: {'<datum>|<name>': {'modus': 'ab_due'|'gesperrt', 'ab': due|None}}.
    Freie Lösungen fehlen. 'ab_due' ohne gültiges due gilt als frei (es gibt keinen Termin)."""
    freigabe = freigabe_lesen(db, klasse)
    if not freigabe:
        return {}
    jetzt = now_ts() if jetzt is None else jetzt
    manifest = manifest if manifest is not None else load_manifest(webroot, klasse)
    out = {}
    for b in loesungsblaetter(manifest):
        modus = freigabe.get(b["key"]) or freigabe.get("*") or "sofort"
        if modus == "gesperrt":
            out[b["key"]] = {"modus": "gesperrt", "ab": None}
        elif modus == "ab_due":
            due_ts = parse_due(b["due"])
            if due_ts is not None and jetzt <= due_ts:
                out[b["key"]] = {"modus": "ab_due", "ab": b["due"]}
    return out


# ---------------------------------------------------------------- Hervorhebung

def stunden_liste(manifest: dict | None) -> list[dict]:
    """Stunden im Manifest: [{key, datum, titel, thema}] (key = '<datum>|<einheit>'), neueste zuerst.
    Dieselbe Stunde kann mehrfach im Manifest stehen — sie zählt einmal (wie im Zeitstrahl)."""
    out, seen = [], set()
    for s in (manifest or {}).get("stunden", []) or []:
        datum = str(s.get("datum") or "")
        if not DATUM_RE.match(datum):
            continue
        key = f"{datum}|{s.get('einheit') or ''}"
        if key in seen:
            continue
        seen.add(key)
        out.append({"key": key, "datum": datum, "titel": str(s.get("titel") or ""),
                    "thema": str(s.get("thema") or "")})
    out.sort(key=lambda x: (x["datum"], x["titel"]), reverse=True)
    return out


def hervorhebung_lesen(db: sqlite3.Connection, klasse: str) -> dict[str, dict]:
    """{'<datum>|<einheit>': {'grund', 'bis'}} — alle gespeicherten, auch abgelaufene."""
    return {stunde: {"grund": grund, "bis": bis or ""} for stunde, grund, bis in
            db.execute("SELECT stunde, grund, bis FROM hervorhebung WHERE klasse = ?", (klasse,))}


def hervorhebung_speichern(db: sqlite3.Connection, klasse: str, werte: dict[str, tuple[str, str]]) -> None:
    """werte: {'<datum>|<einheit>': (grund oder '' = aus, bis 'YYYY-MM-DD' oder '')}."""
    if not KLASSE_RE.match(klasse):
        raise ValueError("Unbekannte Klasse.")
    with db:
        for stunde, (grund, bis) in werte.items():
            if not re.match(r"^\d{4}-\d{2}-\d{2}\|.{0,300}$", stunde):
                raise ValueError("Ungültige Stunde.")
            if grund and grund not in GRUENDE:
                raise ValueError("Ungültiger Grund.")
            if bis and not DATUM_RE.match(bis):
                raise ValueError("Ungültiges Datum.")
            if not grund:
                db.execute("DELETE FROM hervorhebung WHERE klasse = ? AND stunde = ?", (klasse, stunde))
            else:
                db.execute("INSERT INTO hervorhebung (klasse, stunde, grund, bis) VALUES (?, ?, ?, ?)"
                           " ON CONFLICT (klasse, stunde) DO UPDATE SET grund = excluded.grund, bis = excluded.bis",
                           (klasse, stunde, grund, bis or None))


def heute_schule() -> str:
    return datetime.now(SCHULZEIT).date().isoformat()


def hervorgehoben(db: sqlite3.Connection, klasse: str, heute: str | None = None) -> list[dict]:
    """Aktive Hervorhebungen für die Einstiegsseite: [{stunde, einheit, grund, text, bis}].
    Abgelaufen (bis < heute, Schulzeit) = nicht mehr dabei. Neueste Stunde zuerst."""
    heute = heute or heute_schule()
    out = []
    for key, h in hervorhebung_lesen(db, klasse).items():
        if h["bis"] and h["bis"] < heute:
            continue
        datum, _, einheit = key.partition("|")
        out.append({"stunde": datum, "einheit": einheit, "grund": h["grund"],
                    "text": GRUND_TEXT.get(h["grund"], ""), "bis": h["bis"]})
    out.sort(key=lambda x: x["stunde"], reverse=True)
    return out


def einstellungen(db: sqlite3.Connection, webroot, klasse: str, code_id: int | None = None,
                  kind: str = "einzeln") -> dict:
    """Was die Einstiegsseite zusätzlich zum Manifest braucht."""
    manifest = load_manifest(webroot, klasse)
    return {"foerder": foerder_fuer(db, klasse, code_id, kind, manifest),
            "loesungen_gesperrt": loesungen_gesperrt(db, webroot, klasse, manifest=manifest),
            "hervorgehoben": hervorgehoben(db, klasse)}
