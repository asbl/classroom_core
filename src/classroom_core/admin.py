"""Admin-API für die Materialwerkstatt: Codes erzeugen/abfragen/sperren.

Auth: Bearer PUBLISH_KEY (derselbe Maschinenschlüssel wie für POST /api/publish).
Der Klartext-Code wird bei der Erzeugung zurückgegeben (Liste/QR für die Lehrkraft); die API
liefert später nur Hash-Label („ABCD-****“), Klasse, Gruppe, Ablauf, Event-Zahl. Im
Lehrkraftbereich (Session + 2FA) lässt sich der Code per Klick wieder ansehen — er liegt
dafür verschlüsselt in der DB (Fernet, Schlüssel aus LTI_STATE_KEY bzw. CODE_PEPPER).
"""

from __future__ import annotations

import hmac
import re
import sqlite3
from datetime import date

from fastapi import Request
from fastapi.responses import JSONResponse

from .codes import create_code, hash_code, is_valid_format, normalize
from .config import Settings
from .stats import school_year_end

KLASSE_RE = re.compile(r"klasse-\d{2}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _auth(request: Request, settings: Settings) -> bool:
    # konstanter Zeitvergleich gegen den Maschinenschlüssel
    return hmac.compare_digest(request.headers.get("Authorization") or "", f"Bearer {settings.publish_key}")


async def _json_body(request: Request) -> dict | None:
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _bad(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=status)


def create_codes_for(settings: Settings, db: sqlite3.Connection, *, klasse, lerngruppe, count: int,
                     expires: str = "", kind: str = "einzeln") -> dict:
    """Validiert und legt Codes an; Rückgabe mit den Klartext-Codes (einmalig).

    Wird von der API (Bearer PUBLISH_KEY) und vom Lehrkraft-Dashboard (Session) genutzt.
    ValueError bei ungültigen Werten — die Aufrufer setzen den Statuscode.
    """
    klasse, lerngruppe = str(klasse or "").strip(), str(lerngruppe or "").strip()
    if not KLASSE_RE.fullmatch(klasse):
        raise ValueError("klasse fehlt oder ist ungültig (klasse-NN).")
    if not lerngruppe or len(lerngruppe) > 32:
        raise ValueError("lerngruppe fehlt oder ist zu lang.")
    kind = str(kind or "einzeln").strip()
    if kind not in ("einzeln", "klasse"):
        raise ValueError("kind muss 'einzeln' oder 'klasse' sein.")
    if not isinstance(count, int) or not 1 <= count <= 500:
        raise ValueError("count muss 1..500 sein.")
    if kind == "klasse" and count != 1:
        raise ValueError("Ein Klassencode ist genau ein Code — count muss 1 sein.")
    expires = str(expires or "") or school_year_end()
    if not DATE_RE.fullmatch(expires):
        raise ValueError("expires bitte als JJJJ-MM-TT.")
    try:
        date.fromisoformat(expires)
    except ValueError:
        raise ValueError("expires ist kein gültiges Datum.")
    codes = [create_code(db, klasse=klasse, lerngruppe=lerngruppe, pepper=settings.code_pepper,
                         expires=expires, kind=kind, seal_key=settings.seal_key)
             for _ in range(count)]
    return {"klasse": klasse, "lerngruppe": lerngruppe, "expires": expires, "kind": kind, "codes": codes}


async def create_codes(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    if not _auth(request, settings):
        return _bad("unbefugt", 401)
    body = await _json_body(request)
    if body is None:
        return _bad("JSON-Objekt erwartet.")
    try:
        return JSONResponse(create_codes_for(settings, db, klasse=body.get("klasse"),
                                             lerngruppe=body.get("lerngruppe"),
                                             count=body.get("count", 1), expires=body.get("expires"),
                                             kind=body.get("kind", "einzeln")))
    except ValueError as error:
        return _bad(str(error))


def list_codes(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    if not _auth(request, settings):
        return _bad("unbefugt", 401)
    klasse = request.query_params.get("klasse") or None
    sql = ("SELECT c.id, c.label, c.klasse, c.lerngruppe, c.created, c.expires, c.revoked,"
           " (SELECT COUNT(*) FROM events e WHERE e.code_id = c.id) AS events"
           " FROM codes c")
    params = ()
    if klasse:
        sql += " WHERE c.klasse = ?"
        params = (klasse,)
    rows = [{"id": r[0], "label": r[1], "klasse": r[2], "lerngruppe": r[3], "created": r[4],
             "expires": r[5], "revoked": bool(r[6]), "events": r[7]}
            for r in db.execute(sql + " ORDER BY c.klasse, c.lerngruppe, c.id", params)]
    return JSONResponse({"codes": rows})


async def revoke_code(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    if not _auth(request, settings):
        return _bad("unbefugt", 401)
    body = await _json_body(request)
    code = normalize(str((body or {}).get("code") or "")) if body else ""
    if not is_valid_format(code):
        return _bad("Code fehlt oder ist ungültig.")
    from .cleanup import _purge_code_data
    with db:
        cur = db.execute("UPDATE codes SET revoked = 1 WHERE hash = ?",
                         (hash_code(code, settings.code_pepper),))
        if not cur.rowcount:
            return _bad("Code unbekannt.", 404)
        # Sperren löscht die Daten sofort (Phase 6); die Zeile bleibt bis Ablauf als Label bestehen.
        row = db.execute("SELECT id FROM codes WHERE hash = ?",
                         (hash_code(code, settings.code_pepper),)).fetchone()
        purged = _purge_code_data(db, row[0])
    return JSONResponse({"revoked": True, "purged": purged})


def revoke_code_by_id(db: sqlite3.Connection, code_id: int) -> dict:
    """Code per ID sperren und seine Daten sofort löschen — wie revoke_code, aber für das
    Lehrkraft-Dashboard (dort liegt die ID vor, nicht der Klartext-Code). LookupError bei
    unbekannter ID; bereits gesperrte Codes sind idempotent (kein erneutes Purge)."""
    from .cleanup import _purge_code_data
    with db:
        row = db.execute("SELECT revoked FROM codes WHERE id = ?", (code_id,)).fetchone()
        if not row:
            raise LookupError("Unbekannter Code.")
        if row[0]:
            return {"revoked": True, "bereits_gesperrt": True,
                    "purged": {"events": 0, "xapi": 0, "user_storage": 0}}
        db.execute("UPDATE codes SET revoked = 1 WHERE id = ?", (code_id,))
        # Sperren löscht die Daten sofort (Phase 6); die Zeile bleibt bis Ablauf als Label bestehen.
        purged = _purge_code_data(db, code_id)
    return {"revoked": True, "purged": purged}


def set_expiry(db: sqlite3.Connection, code_id: int, expires: str) -> str:
    """Ablaufdatum eines Codes ändern (Lehrkraft-Dashboard). ValueError bei ungültigem Datum."""
    expires = str(expires or "").strip()
    if not DATE_RE.fullmatch(expires):
        raise ValueError("Ablaufdatum bitte als JJJJ-MM-TT.")
    try:
        parsed = date.fromisoformat(expires)
    except ValueError:
        raise ValueError("Das Ablaufdatum ist kein gültiges Datum.")
    if parsed < date.today():
        raise ValueError("Das Ablaufdatum liegt in der Vergangenheit — der Code würde sofort gelöscht.")
    with db:
        if not db.execute("UPDATE codes SET expires = ? WHERE id = ?", (expires, code_id)).rowcount:
            raise LookupError("Unbekannter Code.")
    return expires


async def cleanup(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    """POST /api/admin/cleanup — abgelaufene Codes samt Daten löschen (auch beim App-Start automatisch)."""
    if not _auth(request, settings):
        return _bad("unbefugt", 401)
    from .cleanup import cleanup_expired
    return JSONResponse(cleanup_expired(db))
