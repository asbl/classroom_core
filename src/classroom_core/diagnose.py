"""Selbstdiagnosebögen auswerten: Einschätzung der Lernenden je Nummer und Abgleich mit den Online-Übungen.

Woher die Einschätzungen kommen (Schlüssel `klasse|stunden_id|name`, früher `klasse|datum|name`):
- Schülercodes (kind='einzeln'): UserStorage, key 'diagnose' -> {bogen_key: {nr: 'ok' | 'ueben'}}.
- Klassencodes: Event type='diagnose' mit Stundenkennung und data = {bogen, werte, geraet}. Alle Kinder
  teilen den Code; die zufällige Geräte-Kennung `geraet` hält die Einschätzungen auseinander. Es zählt die
  neueste Meldung je Gerät. Ein Gerät ist kein Kind (Geschwister, Leihgerät) – Zahlen sind Näherungen.

Abgleich („Kalibrierung“): Übungen gehören zu einer Nummer über ihren Titel „Nr. 7 ★★ …“ in derselben Stunde
wie der Bogen. Nur Schülercodes lassen sich einzeln abgleichen; Klassencode-Aufgaben tragen keine Geräte-Kennung.

Kompetenztest: Verweist eine Nummer auf einen Test (`test`), zählt für den Abgleich das neueste
Testergebnis statt der Übungen. Events type='test' schreibt nur der Server nach eigener Auswertung.

Förderung je Nummer: `SD_B_<Hash aus Stundenkennung und Bogenname>_<nr>` in der Tabelle foerder.
Bestehende Förderungen `SD_<JJJJMMTT>_<nr>` bleiben bei eindeutigem Bogendatum gültig.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter

from .klasse import nr_stufe
from .kompetenztest import bestanden
from .catalog.schema_v1 import stunden_aliasse, stunden_id
from .stats import manifest_index

WERTE = ("ok", "ueben")
NR_RE = re.compile(r"^\d{1,3}$")
GERAET_RE = re.compile(r"^[a-z0-9]{8,32}$")
SD_RE = re.compile(r"^SD_(\d{4})(\d{2})(\d{2})_(\d{1,3})$")
SD_BOGEN_RE = re.compile(r"^SD_B_([0-9A-F]{24})_(\d{1,3})$")
MIN_AUFGABEN = 3          # erst ab so vielen Aufgaben zu einer Nummer wird die Einschätzung beurteilt


# ---------------------------------------------------------------- Eingaben prüfen

def gueltige_werte(werte) -> bool:
    return (isinstance(werte, dict) and len(werte) <= 80
            and all(isinstance(k, str) and NR_RE.match(k) and v in WERTE for k, v in werte.items()))


def gueltiges_event(data) -> bool:
    """data eines Events type='diagnose' (aus app/events.py aufgerufen)."""
    return (isinstance(data, dict) and isinstance(data.get("bogen"), str) and 1 <= len(data["bogen"]) <= 128
            and gueltige_werte(data.get("werte"))
            and (data.get("geraet") is None or (isinstance(data["geraet"], str) and GERAET_RE.match(data["geraet"]))))


# ---------------------------------------------------------------- Bögen im Manifest

def boegen(manifest: dict | None) -> list[dict]:
    """Selbstdiagnosebögen der Klasse, neueste zuerst: [{datum, name, titel, stunde, items: [{nr, text}]}]."""
    out = {}
    for s in (manifest or {}).get("stunden", []) or []:
        for m in s.get("material") or []:
            if isinstance(m, dict) and isinstance(m.get("diagnose"), list) and m["diagnose"]:
                items = [{"nr": str(d.get("nr")), "text": str(d.get("text") or ""),
                          **({"test": d["test"]} if isinstance(d.get("test"), str) else {})}
                         for d in m["diagnose"] if isinstance(d, dict) and NR_RE.match(str(d.get("nr")))]
                sid, name = stunden_id(s), str(m.get("name") or "")
                out.setdefault((sid, name), {"datum": str(s.get("datum") or ""), "name": name,
                               "titel": str(m.get("titel") or name), "stunde": str(s.get("titel") or ""),
                               "stunden_id": sid, "stunden_aliasse": stunden_aliasse(s),
                               "veroeffentlichte_id": s.get("id"), "items": items})
                break                                   # ein Bogen je Stunde (wie die Einstiegsseite)
    nach_tag = Counter(b["datum"] for b in out.values())
    nach_name = Counter((b["datum"], b["name"]) for b in out.values())
    for b in out.values():
        b["alt_eindeutig"] = nach_name[b["datum"], b["name"]] == 1
        b["tag_eindeutig"] = nach_tag[b["datum"]] == 1
    return sorted(out.values(), key=lambda b: b["datum"], reverse=True)


def bogen_wahl(bogen: dict) -> str:
    return f"{bogen['stunden_id']}|{bogen['name']}"


def finde_bogen(manifest: dict | None, wahl: str = "") -> dict | None:
    """Bogen zu 'datum|name' oder der neueste."""
    alle = boegen(manifest)
    for b in alle:
        if (wahl in {f"{sid}|{b['name']}" for sid in b["stunden_aliasse"]}
                or (b["alt_eindeutig"] and wahl == f"{b['datum']}|{b['name']}")):
            return b
    return alle[0] if alle and not wahl else None


def bogen_key(klasse: str, bogen: dict) -> str:
    ident = bogen["stunden_id"] if bogen["veroeffentlichte_id"] or not bogen["alt_eindeutig"] else bogen["datum"]
    return f"{klasse}|{ident}|{bogen['name']}"


def bogen_werte(gespeichert: dict, klasse: str, bogen: dict) -> tuple[dict | None, dict | None]:
    key = bogen_key(klasse, bogen)
    alt = [f"{klasse}|{sid}|{bogen['name']}" for sid in bogen["stunden_aliasse"]]
    if bogen["alt_eindeutig"]:
        alt.append(f"{klasse}|{bogen['datum']}|{bogen['name']}")
    key = next((k for k in (key, *alt) if k in gespeichert), key)
    werte, erst = gespeichert.get(key), gespeichert.get(key + "|erst")
    return (werte if gueltige_werte(werte) else None, erst if gueltige_werte(erst) else None)


def _bogen_hash(stunde: str, name: str) -> str:
    return hashlib.sha256(f"{stunde}|{name}".encode()).hexdigest()[:24].upper()


def sd_typ(bogen: dict, nr: str) -> str:
    if bogen["veroeffentlichte_id"] or not bogen["tag_eindeutig"]:
        return f"SD_B_{_bogen_hash(bogen['stunden_id'], bogen['name'])}_{nr}"
    return f"SD_{bogen['datum'].replace('-', '')}_{nr}"


def ist_sd_typ(typ: str) -> bool:
    return bool(SD_RE.fullmatch(typ) or SD_BOGEN_RE.fullmatch(typ))


def foerder_bogen(manifest: dict | None, typ: str) -> tuple[dict | None, str]:
    if m := SD_BOGEN_RE.fullmatch(typ):
        return next((b for b in boegen(manifest) if any(_bogen_hash(sid, b["name"]) == m[1]
                                                      for sid in b["stunden_aliasse"])), None), m[2]
    if m := SD_RE.fullmatch(typ):
        datum = f"{m[1]}-{m[2]}-{m[3]}"
        return next((b for b in boegen(manifest) if b["datum"] == datum and b["tag_eindeutig"]), None), m[4]
    return None, ""


def sd_text(typ: str) -> str | None:
    """'SD_20261216_7' -> 'Selbstdiagnose Nr. 7 (16.12.)'; None, wenn kein Selbstdiagnose-Kürzel."""
    if m := SD_BOGEN_RE.fullmatch(typ or ""):
        return f"Selbstdiagnose Nr. {m[2]}"
    m = SD_RE.fullmatch(typ or "")
    return f"Selbstdiagnose Nr. {m[4]} ({m[3]}.{m[2]}.)" if m else None


# ---------------------------------------------------------------- Einschätzungen lesen

def _storage_diagnose(value: str) -> dict:
    try:
        d = json.loads(value)
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def einschaetzungen(db: sqlite3.Connection, klasse: str, bogen: dict) -> list[dict]:
    """Je Teilnehmer: [{code_id, kind, label, geraet, werte: {nr: 'ok'|'ueben'}, erst, ts}].
    Schülercodes aus dem UserStorage, Klassencodes je Gerät aus der neuesten Meldung.
    `erst`: erste Einschätzung, wenn später neu eingeschätzt wurde (Schülercodes: Eintrag „<bogen>|erst“,
    den die Einstiegsseite beim ersten Ändern anlegt; Klassencodes: älteste Meldung des Geräts), sonst None."""
    out = []
    for cid, label, value in db.execute(
            "SELECT c.id, c.label, us.value FROM user_storage us JOIN codes c ON c.id = us.code_id"
            " WHERE us.key = 'diagnose' AND c.klasse = ? AND c.kind != 'klasse' AND c.revoked = 0", (klasse,)):
        werte, erst = bogen_werte(_storage_diagnose(value), klasse, bogen)
        if werte:
            out.append({"code_id": cid, "kind": "einzeln", "label": label, "geraet": None, "werte": werte,
                        "erst": erst if gueltige_werte(erst) and erst else None, "ts": None})
    neueste: dict[tuple, dict] = {}
    aelteste: dict[tuple, tuple] = {}
    angaben = list(bogen["stunden_aliasse"])
    if bogen["alt_eindeutig"]:
        angaben.append(bogen["datum"])
    placeholders = ",".join("?" for _ in angaben)
    for cid, label, ts, eid, data_json in db.execute(
            "SELECT c.id, c.label, e.ts, e.id, e.data FROM events e JOIN codes c ON c.id = e.code_id"
            f" WHERE e.type = 'diagnose' AND e.stunde IN ({placeholders}) AND c.klasse = ? AND c.kind = 'klasse' AND c.revoked = 0",
            (*angaben, klasse)):
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        if not gueltiges_event(d) or d["bogen"] != bogen["name"]:
            continue
        k = (cid, d.get("geraet") or "")
        if k not in aelteste or (ts, eid) < aelteste[k][:2]:
            aelteste[k] = (ts, eid, d["werte"])
        if k not in neueste or (ts, eid) > (neueste[k]["ts"], neueste[k]["_id"]):
            neueste[k] = {"code_id": cid, "kind": "klasse", "label": label, "geraet": d.get("geraet"),
                          "werte": d["werte"], "ts": ts, "_id": eid}
    for k, e in neueste.items():
        e.pop("_id")
        erst = aelteste[k][2]
        e["erst"] = erst if erst and erst != e["werte"] else None
        if e["werte"]:
            out.append(e)
    return out


def pruefungen(db: sqlite3.Connection, bogen: dict, code_id: int | None = None, *,
               code_ids: list[int] | None = None) -> dict[tuple[int, str], dict]:
    """Neuestes Testergebnis {(code_id, geraet): {nr: {'n', 'ok0', 'ts', 'bestanden'}}} zu den Nummern des Bogens."""
    test_von = {it["nr"]: it["test"] for it in bogen["items"] if it.get("test")}
    if not test_von:
        return {}
    angaben = list(bogen["stunden_aliasse"])
    sql = ("SELECT e.code_id, e.ts, e.set_id, e.data FROM events e JOIN codes c ON c.id = e.code_id"
           f" WHERE e.type = 'test' AND c.revoked = 0 AND e.stunde IN ({','.join('?' * len(angaben))})")
    filter_ids = code_ids if code_ids is not None else ([code_id] if code_id is not None else None)
    if filter_ids is not None:
        if not filter_ids:
            return {}
        sql += f" AND e.code_id IN ({','.join('?' * len(filter_ids))})"
        angaben.extend(filter_ids)
    out: dict[tuple[int, str], dict] = {}
    for cid, ts, set_id, data_json in db.execute(sql + " ORDER BY e.ts, e.id", angaben):
        data = _storage_diagnose(data_json)
        werte = data.get("kompetenzen")
        for nr, punkte in (werte.items() if isinstance(werte, dict) else ()):
            if test_von.get(nr) == set_id:
                out.setdefault((cid, data.get("geraet") or ""), {})[nr] = {
                    "n": punkte[1], "ok0": punkte[0], "ts": ts, "bestanden": bestanden(*punkte)}
    return out


def ergebnisse_je_nr(db: sqlite3.Connection, manifest: dict | None, bogen: dict, code_ids: list[int]) -> dict:
    """{code_id: {nr: {'n', 'ok0'}}} aus den Aufgaben zu Übungen „Nr. …“ in der Stunde des Bogens."""
    out: dict[int, dict] = {}
    if not code_ids:
        return out
    nr_von = {key: nr_stufe(meta.get("titel"))[0] for key, meta in manifest_index(manifest).items()
              if key[0] and meta["stunde"] == bogen["stunden_id"]}
    geprueft = {cid: erg for (cid, _), erg in pruefungen(db, bogen, code_ids=code_ids).items()}
    marks = ",".join("?" * len(code_ids))
    for cid, stunde, set_id, data_json in db.execute(
            f"SELECT code_id, stunde, set_id, data FROM events WHERE type = 'task' AND code_id IN ({marks})", code_ids):
        nr = nr_von.get((stunde, set_id))
        if not nr:
            continue
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        z = out.setdefault(cid, {}).setdefault(nr, {"n": 0, "ok0": 0})
        z["n"] += 1
        if (d.get("ok") is True or d.get("ok") == 1) and not d.get("hint"):
            z["ok0"] += 1
    for cid, erg in geprueft.items():      # Der Test prüft genau diese Nummer und ersetzt die Übungswerte.
        out.setdefault(cid, {}).update(erg)
    return out


def urteil(wert: str, erg: dict | None) -> str:
    """'ueberschaetzt' | 'unterschaetzt' | 'passt' | '' (zu wenig Aufgaben oder nicht eingetragen)."""
    if wert not in WERTE or not erg or erg["n"] < MIN_AUFGABEN:
        return ""
    quote = erg["ok0"] / erg["n"]
    if wert == "ok" and quote < 0.5:
        return "ueberschaetzt"
    if wert == "ueben" and quote >= 0.8:
        return "unterschaetzt"
    return "passt"


# ---------------------------------------------------------------- Auswertung für die Lehrkraft

def auswertung(db: sqlite3.Connection, klasse: str, manifest: dict | None, bogen: dict) -> dict:
    """Je Nummer: Einschätzungen, Übungsergebnisse nach Einschätzung, auffällige Schülercodes.
    {'zeilen': [...], 'teilnehmer', 'einzel', 'geraete', 'codes': [je Schülercode]}"""
    teil = einschaetzungen(db, klasse, bogen)
    einzel = [t for t in teil if t["kind"] == "einzeln"]
    erg = ergebnisse_je_nr(db, manifest, bogen, [t["code_id"] for t in einzel])
    klassencodes = {row[0] for row in db.execute("SELECT id FROM codes WHERE klasse = ?", (klasse,))}
    geprueft = [e for (cid, _), e in pruefungen(db, bogen).items() if cid in klassencodes]
    zeilen = []
    for it in bogen["items"]:
        nr = it["nr"]
        z = {"nr": nr, "text": it["text"], "ok": 0, "ueben": 0, "offen": 0,
             "gruppe": {"ok": {"n": 0, "ok0": 0}, "ueben": {"n": 0, "ok0": 0}},
             "geprueft": sum(1 for e in geprueft if nr in e),
             "bestanden": sum(1 for e in geprueft if nr in e and e[nr]["bestanden"]),
             "ueberschaetzt": [], "unterschaetzt": [], "besser": 0, "schlechter": 0, "typ": sd_typ(bogen, nr)}
        for t in teil:
            w = t["werte"].get(nr)
            z[w if w in WERTE else "offen"] += 1
            vorher = (t["erst"] or {}).get(nr)
            if vorher == "ueben" and w == "ok":
                z["besser"] += 1
            elif vorher == "ok" and w == "ueben":
                z["schlechter"] += 1
        for t in einzel:
            w, e = t["werte"].get(nr), erg.get(t["code_id"], {}).get(nr)
            if w in WERTE and e:
                z["gruppe"][w]["n"] += e["n"]
                z["gruppe"][w]["ok0"] += e["ok0"]
            u = urteil(w, e)
            if u in ("ueberschaetzt", "unterschaetzt"):
                z[u].append({"code_id": t["code_id"], "label": t["label"]})
        zeilen.append(z)
    codes = []
    for t in sorted(einzel, key=lambda x: x["label"]):
        ueben = sorted((nr for nr, w in t["werte"].items() if w == "ueben"), key=int)
        ueber = [it["nr"] for it in bogen["items"]
                 if urteil(t["werte"].get(it["nr"]), erg.get(t["code_id"], {}).get(it["nr"])) == "ueberschaetzt"]
        codes.append({"code_id": t["code_id"], "label": t["label"], "ueben": ueben, "ueberschaetzt": ueber,
                      "eingetragen": len(t["werte"])})
    return {"zeilen": zeilen, "teilnehmer": len(teil), "einzel": len(einzel),
            "geraete": len(teil) - len(einzel), "neu_eingeschaetzt": sum(1 for t in teil if t["erst"]), "codes": codes}


def fuer_code(db: sqlite3.Connection, klasse: str, manifest: dict | None, code_id: int) -> list[dict]:
    """Code-Detail (Schülercode): je Bogen mit Einträgen [{bogen, zeilen: [{nr, text, wert, n, ok0, urteil}]}]."""
    row = db.execute("SELECT value FROM user_storage WHERE code_id = ? AND key = 'diagnose'", (code_id,)).fetchone()
    gespeichert = _storage_diagnose(row[0]) if row else {}
    out = []
    for b in boegen(manifest):
        werte, erst = bogen_werte(gespeichert, klasse, b)
        if not werte:
            continue
        erst = erst or {}
        erg = ergebnisse_je_nr(db, manifest, b, [code_id]).get(code_id, {})
        zeilen = [{"nr": it["nr"], "text": it["text"], "wert": werte.get(it["nr"], ""), "erst": erst.get(it["nr"], ""),
                   "n": erg.get(it["nr"], {}).get("n", 0), "ok0": erg.get(it["nr"], {}).get("ok0", 0),
                   "urteil": urteil(werte.get(it["nr"], ""), erg.get(it["nr"]))} for it in b["items"]]
        out.append({"bogen": b, "zeilen": zeilen})
    return out


def ueben_angekreuzt(db: sqlite3.Connection, klasse: str, code_id: int, typ: str, manifest: dict | None) -> bool:
    """Förderung je Nummer: hat dieser Schülercode bei der Nummer des Bogens „Übe ich noch“ angekreuzt?"""
    bogen, nr = foerder_bogen(manifest, typ)
    if not bogen:
        return False
    row = db.execute("SELECT value FROM user_storage WHERE code_id = ? AND key = 'diagnose'", (code_id,)).fetchone()
    if not row:
        return False
    werte, _ = bogen_werte(_storage_diagnose(row[0]), klasse, bogen)
    return (werte or {}).get(nr) == "ueben"


def haeufig_ueben(db: sqlite3.Connection, klasse: str, manifest: dict | None, limit: int = 6) -> tuple[dict | None, list]:
    """Neuester Bogen und seine Nummern mit den meisten „Übe ich noch“: (bogen, [(nr, anzahl, typ)])."""
    b = finde_bogen(manifest)
    if not b:
        return None, []
    a = auswertung(db, klasse, manifest, b)
    top = sorted(((z["nr"], z["ueben"], z["typ"]) for z in a["zeilen"] if z["ueben"]), key=lambda x: (-x[1], int(x[0])))
    return b, top[:limit]
