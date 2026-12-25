"""xAPI-lite (Phase 5): H5P-Inhalte melden Statements an POST /xapi/statements.

Auth wie bei /api/events: Header X-Code, oder Basic-Auth mit dem Code als Benutzername
(so konfiguriert man H5P-LRS-Credentials: user = Code, Passwort = leer).
Datenschutz: `actor` und `result.response` (Freitext) werden vor dem Speichern entfernt;
Identity kommt ausschließlich aus dem Code. Dedup über statement id.
GET /xapi/statements (mit statementId / since / limit) und /xapi/about für LRS-Kompatibilität.
"""

from __future__ import annotations

import base64
import json
import math
import sqlite3
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import JSONResponse

from . import mengen
from .codes import is_valid_format, verify_code
from .config import Settings

MAX_STATEMENTS = 500
MAX_IRI = 512                # verb.id / object.id
MAX_RAW_BYTES = 64 * 1024    # ein Statement (ohne actor) in der DB


def _code_from_request(request: Request) -> str:
    code = request.headers.get("X-Code") or ""
    if code:
        return code
    auth = request.headers.get("Authorization") or ""
    if auth.lower().startswith("basic "):
        try:
            user = base64.b64decode(auth[6:]).decode().split(":", 1)[0]
        except Exception:
            return ""
        return user
    return ""


def _ts(statement) -> int | None:
    raw = statement.get("timestamp")
    if not isinstance(raw, str):
        return None
    try:
        return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def _flag(value) -> int | None:
    """result.success / result.completion: nur echte Wahrheitswerte speichern."""
    return int(value) if isinstance(value, bool) else None


def _score(result: dict) -> float | None:
    score = result.get("score")
    value = score.get("scaled") if isinstance(score, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return max(-1.0, min(1.0, float(value)))


def sanitize(statement: dict) -> dict:
    """Statement ohne actor und ohne Freitext-Antworten — so landet es in der DB."""
    out = {k: v for k, v in statement.items() if k != "actor"}
    result = statement.get("result")
    if isinstance(result, dict):
        result = {k: v for k, v in result.items() if k != "response"}
        out["result"] = result
    return out


def _valid(statement) -> bool:
    return (isinstance(statement, dict)
            and isinstance(statement.get("id"), str) and 1 <= len(statement["id"]) <= 64
            and isinstance(statement.get("verb"), dict) and isinstance(statement["verb"].get("id"), str)
            and 1 <= len(statement["verb"]["id"]) <= MAX_IRI
            and isinstance(statement.get("object"), dict) and isinstance(statement["object"].get("id"), str)
            and 1 <= len(statement["object"]["id"]) <= MAX_IRI)


async def post_statements(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    code = _code_from_request(request)
    if not is_valid_format(code):
        return JSONResponse({"detail": "Code fehlt oder ist ungültig."}, status_code=401)
    who = verify_code(db, code, settings.code_pepper)
    if not who:
        return JSONResponse({"detail": "Unbekannter oder abgelaufener Code."}, status_code=401)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"detail": "Body ist kein JSON."}, status_code=400)
    statements = body if isinstance(body, list) else [body]
    if not statements or len(statements) > MAX_STATEMENTS:
        return JSONResponse({"detail": f"1..{MAX_STATEMENTS} Statements erwartet."}, status_code=400)
    if voll := mengen.code(request, who, len(await request.body())):
        return voll
    received = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ids, accepted, duplicate, rejected = [], 0, 0, 0
    with db:   # Commit am Ende, Rollback bei Fehlern
        for statement in statements:
            if not _valid(statement):
                rejected += 1
                continue
            clean = sanitize(statement)
            try:
                raw = json.dumps(clean, ensure_ascii=False, allow_nan=False)
            except ValueError:
                rejected += 1
                continue
            if len(raw.encode()) > MAX_RAW_BYTES:
                rejected += 1
                continue
            result = clean.get("result") if isinstance(clean.get("result"), dict) else {}
            cur = db.execute(
                "INSERT OR IGNORE INTO xapi_statements"
                "(statement_id, code_id, ts, received, verb, object_id, success, score_scaled, completion, raw)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (clean["id"], who["id"], _ts(clean), received, clean["verb"]["id"], clean["object"]["id"],
                 _flag(result.get("success")), _score(result), _flag(result.get("completion")), raw))
            if cur.rowcount:
                accepted += 1
                ids.append(clean["id"])
            else:
                duplicate += 1
    if not accepted and rejected:
        return JSONResponse({"detail": "keine gültigen Statements."}, status_code=400)
    return JSONResponse(ids, status_code=200)


def get_statements(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    code = _code_from_request(request)
    who = verify_code(db, code, settings.code_pepper) if is_valid_format(code) else None
    if not who:
        return JSONResponse({"detail": "unbefugt"}, status_code=401)
    statement_id = request.query_params.get("statementId")
    if statement_id:
        # Nur Statements des eigenen Codes — fremde IDs verhalten sich wie unbekannte.
        row = db.execute("SELECT raw FROM xapi_statements WHERE statement_id = ? AND code_id = ?",
                         (statement_id, who["id"])).fetchone()
        return JSONResponse(json.loads(row[0]) if row else None, status_code=200 if row else 404)
    since = request.query_params.get("since")
    try:
        limit = max(1, min(int(request.query_params.get("limit") or 100), 1000))
    except ValueError:
        return JSONResponse({"detail": "limit muss eine Zahl sein."}, status_code=400)
    sql = "SELECT raw FROM xapi_statements WHERE code_id = ?"
    params = [who["id"]]
    if since:
        sql += " AND received > ?"
        params.append(since)
    sql += " ORDER BY received LIMIT ?"
    params.append(limit)
    rows = db.execute(sql, params).fetchall()
    return JSONResponse([json.loads(r[0]) for r in rows], status_code=200)


def about() -> JSONResponse:
    return JSONResponse({"version": ["1.0.0"], "extensions": {}})
