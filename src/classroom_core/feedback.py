"""Feedback der Lernenden zu veröffentlichten Materialien (Event type='feedback').

Die Einstiegsseite (webroot/zeitstrahl.js) bietet pro Material (Blatt) eine Schnellbewertung
(„hilfreich“ / „nicht hilfreich“) und optional einen kurzen Freitext an. Gemeldet wird als
Event type='feedback' mit stunde = Stundenkennung und
data = {material: <name>, titel?, wert: 'hilfreich'|'nicht-hilfreich', grund?, text?, geraet?}.
Nach einer Übungsrunde trägt das Event zusätzlich die Set-Kennung (set_id); material ist dann das Set.

- Schülercodes (kind='einzeln'): eine Meldung je Code; die neueste Bewertung zählt.
- Klassencodes: mehrere Kinder teilen den Code; die zufällige Geräte-Kennung `geraet`
  (nur im localStorage, ohne Personenbezug) hält die Meldungen auseinander — wie bei der
  Selbstdiagnose (app/diagnose.py). Es zählt die neueste Meldung je Gerät.

Datenschutz: Freitext serverseitig auf MAX_TEXT Zeichen begrenzt; Events werden mit dem Code
gelöscht (app/cleanup.py); der Klartext-Code ist nie im Spiel (nur SHA-256-Hash + Label).
Lehrkraft-Ansicht: /lehrkraft/feedback (app/teacher_klasse.py).
"""

from __future__ import annotations

import json
import re
import sqlite3

from .catalog.schema_v1 import stunden_aliasse, stunden_id

WERTE = ("hilfreich", "nicht-hilfreich")
GRUENDE = {"zu-schwer": "zu schwer", "unklar": "Erklärung unklar", "technik": "Technik defekt"}
MAX_TEXT = 280          # Freitext je Meldung (Zeichen)
MAX_TITEL = 200
MAX_TEXTE = 100         # soviele Freitexte je Material behält die Auswertung (neueste zuerst)
GERAET_RE = re.compile(r"^[a-z0-9]{8,32}$")

# Förder-Fehlertyp aus Feedback: 'FB_<stunden_id>|<material-name>' (beides ohne „|“, s. gueltiges_event).
FB_RE = re.compile(r"^FB_[0-9A-Za-z_-]{1,128}\|[^|]{1,128}$")


def fb_typ(stunde: str, material: str) -> str:
    return f"FB_{stunde}|{material}"


def ist_fb_typ(typ: str) -> bool:
    return bool(FB_RE.match(typ or ""))


def fb_teile(typ: str) -> tuple[str, str]:
    """'FB_std-abc|ab.qmd' -> ('std-abc', 'ab.qmd'); ('', '') bei ungültigem Typ."""
    if not ist_fb_typ(typ):
        return "", ""
    stunde, _, material = typ[3:].partition("|")
    return stunde, material


def fb_text(typ: str) -> str | None:
    """Anzeige eines FB-Fehlertyps in der Förderliste, z. B. ‚„Nicht hilfreich“-Feedback: ab.qmd‘."""
    _, material = fb_teile(typ)
    return f"„Nicht hilfreich“-Feedback: {material}" if material else None


def hatte_nicht_hilfreich(db: sqlite3.Connection, code_id: int, typ: str, manifest: dict | None = None) -> bool:
    """True, wenn die neueste Feedback-Meldung dieses Codes zu dem Material „nicht hilfreich“ war.
    Stunde inkl. Aliase und Datum (Alt-Meldungen) — wie bei der Selbstdiagnose. Bei Klassencodes
    zählt pro Gerät; die Betroffenheit wird aber nur für Einzelcodes ausgewertet (app/klasse.py)."""
    stunde, material = fb_teile(typ)
    if not material:
        return False
    angaben = {stunde}
    for s in (manifest or {}).get("stunden", []) or []:
        if isinstance(s, dict) and stunden_id(s) == stunde:
            angaben.update(stunden_aliasse(s))
            if s.get("datum"):
                angaben.add(str(s["datum"]))
    art = db.execute('SELECT kind FROM codes WHERE id=?', (code_id,)).fetchone()
    neueste: dict[str, tuple[int, str]] = {}
    for ts, e_stunde, data_json in db.execute(
            "SELECT ts, stunde, data FROM events WHERE code_id = ? AND type = 'feedback' ORDER BY ts,id", (code_id,)):
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        if not gueltiges_event(d) or d["material"] != material or (e_stunde or "") not in angaben:
            continue
        key = (d.get('geraet') or '') if art and art[0] == 'klasse' else ''
        if key not in neueste or ts >= neueste[key][0]:
            neueste[key] = (ts, d["wert"])
    return any(w == "nicht-hilfreich" for _, w in neueste.values())


def gueltiges_event(data) -> bool:
    """data eines Events type='feedback' (aus app/events.py aufgerufen)."""
    if not isinstance(data, dict):
        return False
    material = data.get("material")
    if not isinstance(material, str) or not 1 <= len(material) <= 128 or "|" in material:
        return False
    if data.get("wert") not in WERTE:
        return False
    grund = data.get("grund")
    if grund is not None and (data["wert"] != "nicht-hilfreich" or not isinstance(grund, str)
                              or grund not in GRUENDE):
        return False
    titel = data.get("titel")
    if titel is not None and (not isinstance(titel, str) or len(titel) > MAX_TITEL):
        return False
    text = data.get("text")
    if text is not None and (not isinstance(text, str) or len(text) > MAX_TEXT):
        return False
    geraet = data.get("geraet")
    return geraet is None or (isinstance(geraet, str) and bool(GERAET_RE.match(geraet)))


def materialien(manifest: dict | None) -> list[dict]:
    """Alle Materialien des Manifests mit ihrer Stunde, neueste zuerst:
    [{stunde, aliase, datum, stundentitel, name, titel, pdf, rolle}]."""
    out = []
    for s in (manifest or {}).get("stunden", []) or []:
        if not isinstance(s, dict):
            continue
        sid = stunden_id(s)
        for m in s.get("material") or []:
            if not isinstance(m, dict) or not m.get("name") or not m.get("pdf"):
                continue
            out.append({"stunde": sid, "aliase": stunden_aliasse(s), "datum": str(s.get("datum") or ""),
                        "stundentitel": str(s.get("titel") or ""), "name": str(m["name"]),
                        "titel": str(m.get("titel") or m["name"]), "pdf": str(m.get("pdf") or ""),
                        "rolle": str(m.get("rolle") or "unterricht")})
    return sorted(out, key=lambda m: m["datum"], reverse=True)


def auswertung(db: sqlite3.Connection, klasse: str, manifest: dict | None) -> dict:
    """Feedback je Material der Klasse: neueste Bewertung je (Code, Gerät, Material) zählt,
    Freitexte werden alle aufgeführt (neueste zuerst, max. MAX_TEXTE je Material).
    Unbekannte Stunden/Materialien (z. B. nach einem Publish entfernt) bleiben als Roh groupiert erhalten."""
    from .stats import manifest_index
    by_key: dict[tuple[str, str], dict] = {}
    for m in materialien(manifest):
        for sid in {m["stunde"], *m["aliase"], m["datum"]}:
            if sid:
                by_key.setdefault((sid, m["name"]), m)
    uebungen = manifest_index(manifest)
    neueste: dict[tuple, dict] = {}
    texte: list[dict] = []
    for cid, label, kind, ts, eid, stunde, set_id, data_json in db.execute(
            "SELECT c.id, c.label, c.kind, e.ts, e.id, e.stunde, e.set_id, e.data FROM events e"
            " JOIN codes c ON c.id = e.code_id"
            " WHERE e.type = 'feedback' AND c.klasse = ? AND c.revoked = 0 ORDER BY e.ts, e.id", (klasse,)):
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        if not gueltiges_event(d):
            continue
        if set_id:
            uebung = uebungen.get((stunde or "", set_id))
            meta = {**uebung, "pdf": "", "rolle": ""} if uebung else None
        else:
            meta = by_key.get((stunde or "", d["material"]))
        gkey = (meta["stunde"] if meta else (stunde or ""), d["material"])
        basis = {"code_id": cid, "label": label, "kind": kind, "geraet": d.get("geraet"),
                 "stunde": gkey[0], "material": d["material"],
                 "titel": meta["titel"] if meta else (d.get("titel") or d["material"]),
                 "datum": meta["datum"] if meta else "", "stundentitel": meta["stundentitel"] if meta else "",
                 "pdf": meta["pdf"] if meta else "", "rolle": meta["rolle"] if meta else "",
                 "wert": d["wert"], "grund": d.get("grund"), "uebung": bool(set_id), "ts": ts}
        geraet = (d.get('geraet') or '') if kind == 'klasse' else ''
        neueste[(cid, geraet, gkey)] = basis
        if isinstance(d.get("text"), str) and d["text"].strip():
            texte.append({**basis, "text": d["text"]})
    gruppen: dict[tuple, dict] = {}

    def _gruppe(e: dict) -> dict:
        g = gruppen.get((e["stunde"], e["material"]))
        if g is None:
            g = gruppen[(e["stunde"], e["material"])] = {
                "stunde": e["stunde"], "material": e["material"], "titel": e["titel"], "datum": e["datum"],
                "stundentitel": e["stundentitel"], "pdf": e["pdf"], "rolle": e["rolle"],
                "uebung": e["uebung"],
                "hilfreich": 0, "nicht_hilfreich": 0, "gruende": {}, "texte": []}
        return g

    for e in neueste.values():
        g = _gruppe(e)
        g["hilfreich" if e["wert"] == "hilfreich" else "nicht_hilfreich"] += 1
        if e["grund"]:
            g["gruende"][e["grund"]] = g["gruende"].get(e["grund"], 0) + 1
    for t in texte:
        _gruppe(t)["texte"].append({"label": t["label"], "kind": t["kind"], "geraet": t["geraet"],
                                   "ts": t["ts"], "text": t["text"]})
    liste = sorted(gruppen.values(), key=lambda g: (g["datum"], g["stunde"], g["material"]), reverse=True)
    for g in liste:
        g["texte"] = g["texte"][-MAX_TEXTE:][::-1]     # neueste zuerst
        g["gesamt"] = g["hilfreich"] + g["nicht_hilfreich"]
    return {"klasse": klasse, "materialien": liste,
            "gesamt": {"materialien": len(liste),
                       "bewertungen": sum(g["gesamt"] for g in liste),
                       "texte": sum(len(g["texte"]) for g in liste)}}
