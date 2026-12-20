"""POST /api/events — Events der Lernapps (core/report.js) entgegennehmen.

Auth: Header `X-Code` (fetch-Flush) oder Feld `code` im Body (pagehide-Beacon — Beacons erlauben
keine Header). Body: {events: [{v, id, ts, type, set, stunde, app_version, data}], code?}. Antwort:
{accepted, duplicate, rejected}, bei receipts=true zusätzlich ein Status pro Position in Eingabereihenfolge.
Unbekannter/abgelaufener Code -> 401. Der Code steht nie in der URL und
wird nicht geloggt (uvicorn ohne Access-Log, nginx ohne $args).

App-Version (`version`-Spalte): optionales Event-Feld `app_version` (Version der meldenden App,
z. B. ihr Build-Hash). Fehlt es oder ist es ungültig, wird die Version aus dem veröffentlichten Manifest
aufgelöst (Publish trägt dort je Übung `v` = sha256[:16] der App-Datei ein). So landen Zeit- und
Erfolgsdaten jedes Events unter der App-Version, zu der die Übung gehört — wird die App
überarbeitet und neu publiziert, beginnen die Statistiken unter der neuen Version
(app/appstats.py wertet nur die laut Manifest aktuelle Version aus).
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import JSONResponse

from .codes import is_valid_format, verify_code
from .diagnose import gueltiges_event as diagnose_gueltig
from .feedback import gueltiges_event as feedback_gueltig
from .config import Settings
from .catalog.schema_v1 import app_stunde, einsatz_teile, stunden_aliasse, stunden_id
from .stats import load_manifest

ALLOWED_TYPES = {"task", "round", "session", "open", "diagnose", "feedback"}   # diagnose: Selbstdiagnose (app/diagnose.py), feedback: Material-Feedback (app/feedback.py)
MAX_EVENTS = 1000
MAX_DATA_BYTES = 16 * 1024
MAX_TS_SKEW = 86400  # Client-Uhr darf einen Tag abweichen
VERSION_RE = re.compile(r"[0-9A-Za-z._-]{1,64}")


def gueltige_version(v) -> str | None:
    """App-Version aus Client-Daten: nur kurze Kennungen, sonst None."""
    return v if isinstance(v, str) and VERSION_RE.fullmatch(v) else None


def versionskarte(settings: Settings, klasse: str) -> dict[tuple[str, str], str]:
    """{(Stundenangabe, set_id): App-Version} aus dem veröffentlichten Manifest (uebungen[].v).
    Stundenangabe kann id, datum oder die stunde aus der App-URL sein — wie in stats.manifest_index."""
    manifest = load_manifest(settings.webroot, klasse)
    karte: dict[tuple[str, str], str] = {}
    for stunde in (manifest or {}).get("stunden", []) or []:
        sid = stunden_id(stunde)
        for u in stunde.get("uebungen") or []:
            set_id = u.get("set")
            if not isinstance(set_id, str) or not set_id:
                continue
            v = str(u.get("v") or "")
            for angabe in {sid, str(stunde.get("datum") or ""), app_stunde(str(u.get("url") or "")),
                           *stunden_aliasse(stunde)}:
                karte[(angabe, set_id)] = v
    return karte


def _valid_event(e) -> bool:
    if not isinstance(e, dict) or type(e.get("v")) is not int or e["v"] != 1:
        return False
    if not isinstance(e.get("id"), str) or not 1 <= len(e["id"]) <= 64:
        return False
    ts = e.get("ts")
    if type(ts) is not int or ts < 0 or ts > int(datetime.now(timezone.utc).timestamp()) + MAX_TS_SKEW:
        return False
    if not isinstance(e.get("type"), str) or e["type"] not in ALLOWED_TYPES:
        return False
    if not isinstance(e.get("data"), dict):
        return False
    if e.get("app_version") is not None and gueltige_version(e["app_version"]) is None:
        return False
    if e["type"] == "diagnose" and not diagnose_gueltig(e["data"]):
        return False
    if e["type"] == "feedback" and not feedback_gueltig(e["data"]):
        return False
    stunde, set_id = e.get("stunde"), e.get("set") or None
    if stunde is not None and (not isinstance(stunde, str) or len(stunde) > 128):
        return False
    if set_id is not None:
        if not isinstance(set_id, str):
            return False
        einsatz, set_id = einsatz_teile(set_id)
        if len(set_id) > 128 or (einsatz and einsatz != stunde):
            return False
    try:
        # allow_nan=False: NaN/Infinity (Pythons json liest sie) gar nicht erst speichern.
        for text in (e["id"], stunde, set_id):
            if text is not None:
                text.encode("utf-8")
        return len(json.dumps(e["data"], ensure_ascii=False, allow_nan=False).encode("utf-8")) <= MAX_DATA_BYTES
    except (ValueError, RecursionError):
        return False


async def post_events(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        return JSONResponse({"detail": "Body ist kein JSON."}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "JSON-Objekt erwartet."}, status_code=400)
    code = request.headers.get("X-Code") or body.get("code")
    if not isinstance(code, str) or not is_valid_format(code):
        return JSONResponse({"detail": "Code fehlt oder ist ungültig."}, status_code=401)
    who = verify_code(db, code, settings.code_pepper)
    if not who:
        return JSONResponse({"detail": "Unbekannter oder abgelaufener Code."}, status_code=401)

    events = body.get("events")
    if not isinstance(events, list) or not events or len(events) > MAX_EVENTS:
        return JSONResponse({"detail": "events muss eine nicht leere Liste (max. 1000) sein."}, status_code=400)
    received = datetime.now(timezone.utc).isoformat(timespec="seconds")
    receipts = []
    vkarte = None   # wird erst bei Bedarf aus dem Manifest aufgebaut (einmalig pro Request)
    with db:   # ein Commit am Ende, Rollback bei Fehlern — keine halben Transaktionen offen lassen
        for e in events:
            if not _valid_event(e):
                receipts.append("rejected")
                continue
            set_plain = einsatz_teile(e["set"])[1] if e.get("set") else e.get("set")
            version = gueltige_version(e.get("app_version"))
            if version is None:
                if not set_plain:
                    version = ""
                else:
                    if vkarte is None:
                        vkarte = versionskarte(settings, who["klasse"])
                    version = vkarte.get((e.get("stunde") or "", set_plain), "")
            cur = db.execute(
                "INSERT OR IGNORE INTO events(event_id, code_id, ts, received, type, set_id, stunde, version, data)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (e["id"], who["id"], e["ts"], received, e["type"],
                 set_plain, e.get("stunde"), version,
                 json.dumps(e["data"], ensure_ascii=False)),
            )
            receipts.append("accepted" if cur.rowcount else "duplicate")
    result = {status: receipts.count(status) for status in ("accepted", "duplicate", "rejected")}
    if body.get("receipts") is True:
        result["receipts"] = receipts
    return JSONResponse(result)
