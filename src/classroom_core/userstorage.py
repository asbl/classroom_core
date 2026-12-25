"""GET/PUT /api/userstorage speichert Schlüssel und Werte, PATCH ändert einen Diagnosebogen.

Nur für Einzelcodes (kind='einzeln'): dort ist ein Code genau ein Kind, der Server kann den
Stand (z. B. Häkchen je Übungsset, key='done') diesem Code zuordnen. Bei Klassencodes
(kind='klasse') antwortet der Server mit 403 — alle Kinder teilen sich den Code, der Server
könnte die Stände nicht auseinanderhalten; dort speichert das Gerät lokal (localStorage der
Einstiegsseite/Apps auf derselben Adresse).

Auth wie /api/events: Header `X-Code`. Key: [a-z0-9_-]{1,64}; Wert: JSON bis 16 KB.
Der Code steht nie in der URL und wird nicht geloggt.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import JSONResponse

from .codes import is_valid_format, verify_code
from .config import Settings
from .diagnose import bogen_key, bogen_werte, finde_bogen, gueltige_werte
from .catalog.schema_v1 import einsatz_teile
from .catalog import classroom_reader

KEY_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
MAX_VALUE_BYTES = 16 * 1024
MAX_SCHLUESSEL = 64
MAX_GESAMT_BYTES = 1024 * 1024
MAX_DIAGNOSE_BYTES = 256 * 1024
MAX_DONE_BYTES = 256 * 1024
BOGENWEISE = "_bogenweise"


def _auth(request: Request, settings: Settings, db: sqlite3.Connection) -> dict | JSONResponse:
    code = request.headers.get("X-Code") or ""
    if not is_valid_format(code):
        return JSONResponse({"detail": "Code fehlt oder ist ungültig."}, status_code=401)
    who = verify_code(db, code, settings.code_pepper)
    if not who:
        return JSONResponse({"detail": "Unbekannter oder abgelaufener Code."}, status_code=401)
    if who.get("kind") == "klasse":
        return JSONResponse({"detail": "Klassencodes speichern lokal auf dem Gerät (localStorage), "
                                       "nicht im UserStorage."}, status_code=403)
    return who


async def get_storage(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    """Alle gespeicherten Schlüssel des Codes: {"items": {key: value}} (Werte als JSON-Objekte)."""
    who = _auth(request, settings, db)
    if isinstance(who, JSONResponse):
        return who
    items = {}
    for key, value in db.execute(
            "SELECT key, value FROM user_storage WHERE code_id = ? ORDER BY key", (who["id"],)):
        try:
            items[key] = json.loads(value)
        except ValueError:
            continue
        if key == "diagnose" and isinstance(items[key], dict):
            items[key].pop(BOGENWEISE, None)
    return JSONResponse({"items": items}, headers={"Cache-Control": "no-store"})


class DiagnoseError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def save_diagnosis(db: sqlite3.Connection, who: dict, bogen: dict | None, alt: dict, neu: dict) -> dict:
    """Einen bereits autorisierten Bogen gegen den zuletzt gelesenen Stand speichern."""
    klasse = who["klasse"]
    if not bogen or neu.keys() - {item["nr"] for item in bogen["items"]}:
        raise DiagnoseError("Der Bogen wurde geändert. Bitte neu laden.")
    key = bogen_key(klasse, bogen)
    with db:
        row = db.execute("SELECT value FROM user_storage WHERE code_id = ? AND key = 'diagnose'", (who["id"],)).fetchone()
        try:
            gespeichert = json.loads(row[0]) if row else {}
        except ValueError:
            gespeichert = None
        if not isinstance(gespeichert, dict):
            raise DiagnoseError("Die gespeicherte Diagnose konnte nicht gelesen werden.")
        aktuell, erst = bogen_werte(gespeichert, klasse, bogen)
        if (aktuell or {}) != alt:
            raise DiagnoseError("Dieser Bogen wurde inzwischen geändert. Bitte neu laden.")
        gespeichert[key] = neu
        gespeichert[BOGENWEISE] = True
        if erst or (alt and alt != neu):
            erst = gespeichert[key + "|erst"] = erst or alt
        raw = json.dumps(gespeichert, ensure_ascii=False)
        if len(raw.encode()) > MAX_DIAGNOSE_BYTES:
            raise DiagnoseError("Diagnosespeicher voll.", 400)
        _speichern(db, who["id"], "diagnose", raw)
    return {"value": neu, "erst": erst}


def _bogen_speichern(settings: Settings, db: sqlite3.Connection, who: dict, body: dict) -> JSONResponse:
    klasse, wahl = who["klasse"], body["bogen"]
    alt, neu = body.get("vorher"), body.get("value")
    if (not isinstance(wahl, str) or not wahl or not gueltige_werte(alt) or not gueltige_werte(neu)):
        return JSONResponse({"detail": "Ungültige Einschätzung."}, status_code=400)
    manifest = classroom_reader(settings, required=True).manifest_v1(klasse)
    try:
        result = save_diagnosis(db, who, finde_bogen(manifest, wahl), alt, neu)
    except DiagnoseError as error:
        return JSONResponse({"detail": str(error)}, status_code=error.status)
    return JSONResponse({"ok": True, "key": "diagnose", **result})


def _speichern(db: sqlite3.Connection, code_id: int, key: str, raw: str) -> None:
    db.execute(
        "INSERT INTO user_storage(code_id, key, value, updated) VALUES (?,?,?,?)"
        " ON CONFLICT(code_id, key) DO UPDATE SET value = excluded.value, updated = excluded.updated",
        (code_id, key, raw, datetime.now(timezone.utc).isoformat(timespec="seconds")))


def _bisheriger_wert(db: sqlite3.Connection, code_id: int, key: str):
    row = db.execute("SELECT value FROM user_storage WHERE code_id = ? AND key = ?", (code_id, key)).fetchone()
    try:
        return json.loads(row[0]) if row else None
    except ValueError:
        return None


def _done_verbinden(bisher, neu: dict) -> dict:
    """Ältere oder parallele App-Synchronisierungen lassen neue Einsätze bestehen."""
    def rang(wert):
        return tuple(v if type(v) in (int, float) else 0 for v in (wert.get("stars"), wert.get("ts")))

    kombiniert = dict(neu)
    if not isinstance(bisher, dict):
        return kombiniert
    for key, alt in bisher.items():
        if not einsatz_teile(key)[0] or not isinstance(alt, dict):
            continue
        wert = kombiniert.get(key)
        if not isinstance(wert, dict) or rang(alt) > rang(wert):
            kombiniert[key] = alt
    return kombiniert


async def put_storage(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    """PUT ersetzt einen Wert. PATCH prüft den zuletzt gelesenen Stand des Bogens."""
    who = _auth(request, settings, db)
    if isinstance(who, JSONResponse):
        return who
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "Body ist kein JSON."}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "JSON-Objekt erwartet."}, status_code=400)
    key = body.get("key")
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):
        return JSONResponse({"detail": "key muss [a-z0-9_-]{1,64} sein."}, status_code=400)
    if request.method == "PATCH" and key == "diagnose" and "bogen" in body:
        return _bogen_speichern(settings, db, who, body)
    if request.method == "PATCH":
        return JSONResponse({"detail": "PATCH erwartet einen Diagnosebogen."}, status_code=400)
    if "value" not in body:
        return JSONResponse({"detail": "value fehlt."}, status_code=400)
    value = body["value"]
    if key == "done" and not isinstance(value, dict):
        return JSONResponse({"detail": "Fortschritt muss ein JSON-Objekt sein."}, status_code=400)
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return JSONResponse({"detail": "value ist kein gültiges JSON."}, status_code=400)
    limit = MAX_DONE_BYTES if key == "done" else MAX_VALUE_BYTES
    if len(raw.encode()) > limit:
        return JSONResponse({"detail": f"value zu groß (max. {limit // 1024} KiB)."}, status_code=400)
    with db:
        if key == "diagnose":
            bisher = _bisheriger_wert(db, who["id"], key)
            if isinstance(bisher, dict) and bisher.get(BOGENWEISE) is True:
                return JSONResponse({"detail": "Deine Seite ist veraltet. Bitte neu laden."}, status_code=409)
        if key == "done":
            value = _done_verbinden(_bisheriger_wert(db, who["id"], key), value)
            raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
            if len(raw.encode()) > limit:
                return JSONResponse({"detail": "Fortschrittsspeicher voll."}, status_code=400)
        anzahl, belegt = db.execute("SELECT count(*), COALESCE(sum(length(CAST(value AS BLOB))),0) FROM user_storage"
                                    " WHERE code_id=? AND key!=?", (who["id"], key)).fetchone()
        if anzahl >= MAX_SCHLUESSEL or belegt + len(raw.encode()) > MAX_GESAMT_BYTES:
            return JSONResponse({"detail": "Speicher dieses Codes ist voll."}, status_code=413)
        _speichern(db, who["id"], key, raw)
    return JSONResponse({"ok": True, "key": key})


def view_done(db, code_id):
    value = _bisheriger_wert(db, code_id, "done")
    return value if isinstance(value, dict) else {}


def view_diagnose(db, code_id):
    value = _bisheriger_wert(db, code_id, "diagnose")
    return value if isinstance(value, dict) else {}


def save_view_result(db, code_id, key, result, *, write=None):
    """Einen Einsatz ergänzen; ``write`` läuft in derselben Transaktion."""
    with db:
        previous = view_done(db, code_id)
        merged = _done_verbinden(previous, {**previous, key: result})
        raw = json.dumps(merged, ensure_ascii=False, allow_nan=False)
        if len(raw.encode()) > MAX_DONE_BYTES:
            raise ValueError("Fortschrittsspeicher voll.")
        _speichern(db, code_id, "done", raw)
        if write is not None:
            write()
        return merged[key]
