"""Host-seitige Ausführung des Player-Vertrags v1 (Phasen 3 und 4).

Endpunkte (registriert in routes.py, nur auf dem Classroom-Host):

- POST /api/player/attempts  {pos, href} -> Launch. Der Host löst das Material über
  die Player-Registry (resolve_material) aus dem Webroot auf — der href muss zur
  Position des Auftrags passen —, autorisiert den Versuch gegen das cr-Ticket und
  vergibt die attempt_id.
- POST /api/player/events    {attempt_id, events: [...]} — fertige Vertrags-Events.
- POST /api/player/legacy    {attempt_id, messages: [...]} — Roh-Nachrichten der
  bestehenden Apps, über den registrierten Legacy-Adapter übersetzt.
- POST /api/player/xapi     {attempt_id, statements: [...]} — H5P-xAPI-Statements,
  nur für Versuche mit Player `h5p`, über den registrierten xAPI-Adapter übersetzt.

Alle Batches: Strukturprüfung über accept_event, Größenlimit pro Nachricht,
Dedup über (attempt_id, event_id). Auth: Bearer cr-Ticket; ein Versuch gehört dem
Pseudonym des Tickets, fremde Versuche werden abgelehnt.
"""

import json
import secrets
import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse

from .. import mengen
from ..plugin_adapters.player import resolve_material, translate_with
from .contract import Activity, Launch, Material, accept_event
from ..classroom_basis import (
    SECURITY_HEADERS,
    ClassroomError,
    _token_aus_request,
    get_auftrag,
    get_pseudonym_id,
    position_href,
)

MAX_MESSAGES = 1000
MAX_DATA_BYTES = 16 * 1024


def _jetzt() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fehler(e: ClassroomError) -> JSONResponse:
    return JSONResponse({"detail": e.code}, status_code=e.status, headers=SECURITY_HEADERS)


def activity_id_fuer(auftrag_id: int, pos: int) -> str:
    """Activity-ID eines Versuchs: <auftrag>:<pos>."""
    return f"{auftrag_id}:{pos}"


def pos_aus_activity(activity_id: str) -> int | None:
    tail = activity_id.rsplit(":", 1)[-1]
    return int(tail) if tail.isdigit() else None


def _auftrag_und_pseudonym(request: Request, settings, db: sqlite3.Connection) -> tuple[dict, int]:
    ticket = _token_aus_request(request, settings)
    auftrag = get_auftrag(db, ticket["a"])
    if not auftrag:
        raise ClassroomError(410, "Auftrag nicht mehr vorhanden.")
    pid = get_pseudonym_id(db, ticket["a"], ticket["p"], quelle=ticket["q"])
    if pid is None:
        raise ClassroomError(401, "Pseudonym unbekannt.")
    return auftrag, pid


def load_launch(db: sqlite3.Connection, attempt_id: str) -> Launch | None:
    row = db.execute(
        "SELECT attempt_id, activity_id, material FROM player_attempts WHERE attempt_id = ?",
        (attempt_id,),
    ).fetchone()
    if not row:
        return None
    material = Material.model_validate_json(row[2])
    return Launch(
        protocol="classroom.player/1",
        attempt_id=row[0],
        activity=Activity(activity_id=row[1], material=material.ref),
        material=material,
    )


async def post_attempt(request: Request, settings, db: sqlite3.Connection) -> JSONResponse:
    """POST /api/player/attempts — Versuch anlegen und Launch zurückgeben."""
    try:
        auftrag, pid = _auftrag_und_pseudonym(request, settings, db)
    except ClassroomError as e:
        return _fehler(e)
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        return JSONResponse({"detail": "Body ist kein JSON."}, status_code=400, headers=SECURITY_HEADERS)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "JSON-Objekt erwartet."}, status_code=400, headers=SECURITY_HEADERS)
    pos, href = body.get("pos"), body.get("href")
    if type(pos) is not int or not 0 <= pos < len(auftrag["positionen"]):
        return JSONResponse({"detail": "pos außerhalb des Auftrags."}, status_code=400, headers=SECURITY_HEADERS)
    position = auftrag["positionen"][pos]
    if not isinstance(href, str):
        return JSONResponse({"detail": "href fehlt."}, status_code=400, headers=SECURITY_HEADERS)
    if not position_href(position, href):
        return JSONResponse({"detail": "href passt nicht zur Position des Auftrags."}, status_code=400,
                            headers=SECURITY_HEADERS)
    target = urlsplit(href)
    version = str(position.get("v") or "1")
    material = resolve_material(settings.webroot, target.path, version=version, settings=settings)
    if material is None:
        return JSONResponse({"detail": "href ist kein Katalog-Material."}, status_code=400,
                            headers=SECURITY_HEADERS)
    if voll := mengen.verbuchen(request, f"pseudonym:{pid}", len(material.model_dump_json())):
        return voll
    attempt_id = "try-" + secrets.token_hex(8)
    launch = Launch(
        protocol="classroom.player/1",
        attempt_id=attempt_id,
        activity=Activity(activity_id=activity_id_fuer(auftrag["id"], pos), material=material.ref),
        material=material,
    )
    with db:
        db.execute(
            "INSERT INTO player_attempts(attempt_id, pseudonym_id, activity_id, material, erstellt)"
            " VALUES (?,?,?,?,?)",
            (attempt_id, pid, launch.activity.activity_id, launch.material.model_dump_json(), _jetzt()),
        )
    return JSONResponse(json.loads(launch.model_dump_json()), headers=SECURITY_HEADERS)


def _eigenes_launch(db: sqlite3.Connection, pid: int, attempt_id) -> Launch:
    if not isinstance(attempt_id, str) or not attempt_id:
        raise ClassroomError(400, "attempt_id fehlt.")
    row = db.execute("SELECT pseudonym_id FROM player_attempts WHERE attempt_id = ?", (attempt_id,)).fetchone()
    if not row or row[0] != pid:
        raise ClassroomError(404, "Versuch nicht gefunden.")
    launch = load_launch(db, attempt_id)
    assert launch is not None
    return launch


def _store_events(db: sqlite3.Connection, launch: Launch, raw_list: list) -> dict:
    """Events prüfen (accept_event) und mit Dedup speichern; zählt accepted/duplicate/rejected."""
    counts = {"accepted": 0, "duplicate": 0, "rejected": 0}
    received = _jetzt()
    with db:
        for raw in raw_list:
            if not isinstance(raw, (str, bytes)):
                counts["rejected"] += 1
                continue
            try:
                ev = accept_event(launch, raw)
            except (ValueError, RecursionError):
                counts["rejected"] += 1
                continue
            cur = db.execute(
                "INSERT OR IGNORE INTO player_events(attempt_id, event_id, type, data, received)"
                " VALUES (?,?,?,?,?)",
                (launch.attempt_id, ev.event_id, ev.data.type, ev.data.model_dump_json(), received),
            )
            counts["accepted" if cur.rowcount else "duplicate"] += 1
    return counts


async def _post_batch(
    request: Request,
    settings,
    db: sqlite3.Connection,
    key: str,
    translate: Callable[[str | bytes, str], list],
    player_check: Callable[[Launch], bool] | None = None,
) -> JSONResponse:
    """Gemeinsamer Ablauf für events/legacy/xapi: Auth, Ownership, Limit, Übersetzung, Speicherung."""
    try:
        _, pid = _auftrag_und_pseudonym(request, settings, db)
        body = await request.json()
    except ClassroomError as e:
        return _fehler(e)
    except (ValueError, RecursionError):
        return JSONResponse({"detail": "Body ist kein JSON."}, status_code=400, headers=SECURITY_HEADERS)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "JSON-Objekt erwartet."}, status_code=400, headers=SECURITY_HEADERS)
    try:
        launch = _eigenes_launch(db, pid, body.get("attempt_id"))
    except ClassroomError as e:
        return _fehler(e)
    if player_check and not player_check(launch):
        return JSONResponse({"detail": "Versuch gehört nicht zum erwarteten Player."}, status_code=400,
                            headers=SECURITY_HEADERS)
    items = body.get(key)
    if not isinstance(items, list) or not items or len(items) > MAX_MESSAGES:
        return JSONResponse({"detail": f"{key} muss eine nicht leere Liste (max. {MAX_MESSAGES}) sein."},
                            status_code=400, headers=SECURITY_HEADERS)
    if voll := mengen.verbuchen(request, f"pseudonym:{pid}", len(await request.body())):
        return voll
    raw_events: list[str] = []
    rejected = 0
    for item in items:
        if not isinstance(item, (str, bytes, dict)):
            rejected += 1
            continue
        raw = item.encode("utf-8") if isinstance(item, str) else (
            json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if isinstance(item, dict) else item)
        if len(raw) > MAX_DATA_BYTES:
            rejected += 1
            continue
        try:
            for ev in translate(item if isinstance(item, dict) else raw, launch.attempt_id):
                if isinstance(ev, (str, bytes)):
                    raw_events.append(ev)
                elif isinstance(ev, dict):
                    raw_events.append(json.dumps(ev, ensure_ascii=False, separators=(",", ":")))
                else:
                    raw_events.append(ev.model_dump_json())
        except (ValueError, RecursionError):
            rejected += 1
    counts = _store_events(db, launch, raw_events)
    counts["rejected"] += rejected
    return JSONResponse(counts, headers=SECURITY_HEADERS)


async def post_events(request: Request, settings, db: sqlite3.Connection) -> JSONResponse:
    """POST /api/player/events — fertige Vertrags-Events eines nativen Players."""
    return await _post_batch(request, settings, db, "events", lambda raw, _aid: [raw])


async def _post_adapter(request: Request, settings, db: sqlite3.Connection,
                        name: str, key: str,
                        player_check: Callable[[Launch], bool] | None = None) -> JSONResponse:
    """Reicht einen Batch an den aktuell registrierten Formatadapter weiter."""
    return await _post_batch(
        request, settings, db, key,
        lambda raw, attempt_id: translate_with(name, raw, attempt_id),
        player_check=player_check,
    )


async def post_legacy(request: Request, settings, db: sqlite3.Connection) -> JSONResponse:
    """POST /api/player/legacy — Kompatibilitätsroute für den Legacy-Adapter."""
    return await _post_adapter(request, settings, db, "lernapp", "messages")


async def post_xapi(request: Request, settings, db: sqlite3.Connection) -> JSONResponse:
    """POST /api/player/xapi — Kompatibilitätsroute für den H5P-Adapter."""
    return await _post_adapter(
        request, settings, db, "h5p", "statements",
        player_check=lambda launch: launch.material.player == "h5p",
    )
