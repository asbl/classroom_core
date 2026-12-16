"""Host-seitige Ausführung des Player-Vertrags v1 (Phase 3).

Endpunkte (registriert in routes.py, nur auf dem Classroom-Host):

- POST /api/player/attempts  {pos, href} -> Launch. Der Host löst das Material über
  den Katalog (material_fuer_href) aus dem Webroot auf, autorisiert den Versuch
  gegen das cr-Ticket und vergibt die attempt_id.
- POST /api/player/events    {attempt_id, events: [...]} — fertige Vertrags-Events
  (native Player). Strukturprüfung über accept_event, Dedup über (attempt_id, event_id).
- POST /api/player/legacy   {attempt_id, messages: [...]} — Roh-Nachrichten der
  bestehenden Apps (ggs-lernapp-result, report.js); server-seitig über adapters
  in Vertrags-Events übersetzt und wie events behandelt.

Auth: Bearer cr-Ticket (classroom_basis._token_aus_request). Ein Versuch gehört dem
Pseudonym des Tickets; Events fremder Versuche werden abgelehnt.
"""

import hashlib
import json
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse

from .adapters import PLAYER_H5P, h5p_material, legacy_material, translate_legacy, translate_xapi
from .classroom_basis import (
    SECURITY_HEADERS,
    ClassroomError,
    _token_aus_request,
    get_auftrag,
    get_pseudonym_id,
)
from .player import Activity, Launch, Material, accept_event

MAX_MESSAGES = 1000
_HREF_RE = re.compile(r"^/(klasse-(?:katalog|\d{2}))/apps/([a-z0-9_]+)\.html$")
_KURS_RE = re.compile(r"^/(klasse-(?:katalog|\d{2}))/kurse/([a-z0-9][a-z0-9_-]{0,63})/?$")


def _verzeichnis_sha256(verzeichnis: Path) -> str | None:
    """Stabiler Inhalts-Hash eines veröffentlichten Kursverzeichnisses."""
    try:
        eintraege = sorted(
            (str(p.relative_to(verzeichnis)), hashlib.sha256(p.read_bytes()).hexdigest())
            for p in verzeichnis.rglob("*") if p.is_file()
        )
    except OSError:
        return None
    if not eintraege:
        return None
    return hashlib.sha256(json.dumps(eintraege, ensure_ascii=False).encode("utf-8")).hexdigest()


def _jetzt() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fehler(e: ClassroomError) -> JSONResponse:
    return JSONResponse({"detail": e.code}, status_code=e.status, headers=SECURITY_HEADERS)


def material_fuer_href(webroot: str, href: str) -> Material | None:
    """Material-Katalog: App-Datei unter /klasse-…/apps/ (Player lernapp) oder
    H5P-Kurs unter /klasse-…/kurse/<slug>/ (Player h5p, Phase 4).

    Version zunächst fest "1", sha256 über die veröffentlichten Bytes bzw. den
    Verzeichnis-Hash des Kurses — derselbe Stand ergibt immer dieselbe Version.
    """
    href = href or ""
    match = _HREF_RE.fullmatch(href)
    if match:
        datei = Path(webroot) / match.group(1) / "apps" / f"{match.group(2)}.html"
        try:
            data = datei.read_bytes()
        except OSError:
            return None
        return legacy_material(
            f"lernapp:{match.group(2)}", "1", hashlib.sha256(data).hexdigest(),
            match.group(2).replace("_", " "),
        )
    match = _KURS_RE.fullmatch(href)
    if match:
        verzeichnis = Path(webroot) / match.group(1) / "kurse" / match.group(2)
        digest = _verzeichnis_sha256(verzeichnis)
        if digest is None:
            return None
        return h5p_material(f"h5p:{match.group(2)}", "1", digest, match.group(2).replace("-", " "))
    return None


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
    if not isinstance(href, str):
        return JSONResponse({"detail": "href fehlt."}, status_code=400, headers=SECURITY_HEADERS)
    material = material_fuer_href(settings.webroot, href)
    if material is None:
        return JSONResponse({"detail": "href ist kein Katalog-Material."}, status_code=400,
                            headers=SECURITY_HEADERS)
    attempt_id = "try-" + secrets.token_hex(8)
    launch = Launch(
        protocol="classroom.player/1",
        attempt_id=attempt_id,
        activity=Activity(activity_id=f"{auftrag['id']}:{pos}", material=material.ref),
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
            if not isinstance(raw, (str, bytes, dict)):
                counts["rejected"] += 1
                continue
            if isinstance(raw, dict):
                raw = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
            try:
                event = accept_event(launch, raw)
            except (ValueError, RecursionError):
                counts["rejected"] += 1
                continue
            cur = db.execute(
                "INSERT OR IGNORE INTO player_events(attempt_id, event_id, type, data, received)"
                " VALUES (?,?,?,?,?)",
                (launch.attempt_id, event.event_id, event.data.type,
                 event.data.model_dump_json(), received),
            )
            counts["accepted" if cur.rowcount else "duplicate"] += 1
    return counts


async def post_events(request: Request, settings, db: sqlite3.Connection) -> JSONResponse:
    """POST /api/player/events — fertige Vertrags-Events eines nativen Players."""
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
    events = body.get("events")
    if not isinstance(events, list) or not events or len(events) > MAX_MESSAGES:
        return JSONResponse({"detail": f"events muss eine nicht leere Liste (max. {MAX_MESSAGES}) sein."},
                            status_code=400, headers=SECURITY_HEADERS)
    return JSONResponse(_store_events(db, launch, events), headers=SECURITY_HEADERS)


async def post_legacy(request: Request, settings, db: sqlite3.Connection) -> JSONResponse:
    """POST /api/player/legacy — Roh-Nachrichten bestehender Apps (via adapters übersetzt)."""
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
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages or len(messages) > MAX_MESSAGES:
        return JSONResponse({"detail": f"messages muss eine nicht leere Liste (max. {MAX_MESSAGES}) sein."},
                            status_code=400, headers=SECURITY_HEADERS)
    raw_events: list[str] = []
    rejected = 0
    for message in messages:
        if not isinstance(message, (str, dict)):
            rejected += 1
            continue
        if isinstance(message, dict):
            message = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        try:
            raw_events.extend(e.model_dump_json() for e in translate_legacy(message, launch.attempt_id))
        except (ValueError, RecursionError):
            rejected += 1
    counts = _store_events(db, launch, raw_events)
    counts["rejected"] += rejected
    return JSONResponse(counts, headers=SECURITY_HEADERS)


async def post_xapi(request: Request, settings, db: sqlite3.Connection) -> JSONResponse:
    """POST /api/player/xapi — H5P-xAPI-Statements (Player `h5p`, via adapters übersetzt)."""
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
    if launch.material.player != PLAYER_H5P:
        return JSONResponse({"detail": "Versuch gehört nicht zu einem h5p-Material."}, status_code=400,
                            headers=SECURITY_HEADERS)
    statements = body.get("statements")
    if not isinstance(statements, list) or not statements or len(statements) > MAX_MESSAGES:
        return JSONResponse({"detail": f"statements muss eine nicht leere Liste (max. {MAX_MESSAGES}) sein."},
                            status_code=400, headers=SECURITY_HEADERS)
    raw_events: list[str] = []
    rejected = 0
    for statement in statements:
        if not isinstance(statement, dict):
            rejected += 1
            continue
        try:
            raw_events.extend(e.model_dump_json() for e in translate_xapi(statement, launch.attempt_id))
        except (ValueError, RecursionError):
            rejected += 1
    counts = _store_events(db, launch, raw_events)
    counts["rejected"] += rejected
    return JSONResponse(counts, headers=SECURITY_HEADERS)
