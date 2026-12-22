"""Authentifizierte HTTP-Endpunkte für Classroom-Inhaltsreleases.

Nur `OM_PRODUCT=classroom` registriert diese Routen. Uploads werden gestreamt und
vor der Aktivierung vollständig auf ZIP-Pfade, Metadaten, Bytegrößen und SHA-256
geprüft. Die Endpunkte liefern keine Serverpfade und führen kein Deployment aus.
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import tempfile
from functools import partial
from pathlib import Path

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from .catalog.release import (
    MAX_BODY,
    RELEASE_ID_RE,
    SCOPE_RE,
    ReleaseError,
    ReleaseStore,
)
from .config import Settings

LOG = logging.getLogger(__name__)
MAX_ROLLBACK_BODY = 4096
_PREVIOUS_RE = re.compile(r"^(?:-|[a-f0-9]{64})$")


def _answer(detail: str, status: int) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers={"Cache-Control": "no-store"})


def _authenticated(request: Request, settings: Settings) -> bool:
    return hmac.compare_digest(request.headers.get("Authorization") or "",
                               f"Bearer {settings.publish_key}")


def _valid_scope(scope: str) -> bool:
    return bool(SCOPE_RE.fullmatch(scope))


def _release_error(error: ReleaseError) -> JSONResponse:
    if error.status >= 500:
        LOG.error("Release-Bestand nicht lesbar: %s", error)
        return _answer("Release-Bestand ist nicht lesbar.", error.status)
    return _answer(str(error), error.status)


def _content_length_exceeds(request: Request, limit: int) -> bool:
    raw = request.headers.get("Content-Length")
    if raw is None:
        return False
    try:
        return int(raw) > limit
    except ValueError:
        return False


async def publish(request: Request, settings: Settings, scope: str) -> JSONResponse:
    if not _authenticated(request, settings):
        return _answer("unbefugt", 401)
    if not _valid_scope(scope):
        return _answer("Scope fehlt oder ist ungültig.", 400)
    expected = request.headers.get("X-Release-Previous")
    if expected is None or not _PREVIOUS_RE.fullmatch(expected):
        return _answer("Der erwartete Release-Stand fehlt oder ist ungültig.", 428)
    if _content_length_exceeds(request, MAX_BODY):
        return _answer("Paket zu groß (max. 256 MiB).", 413)

    archive: Path | None = None
    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        size = 0
        with tempfile.NamedTemporaryFile(mode="wb", dir=settings.data_dir,
                                         prefix=".release-upload-", delete=False) as output:
            archive = Path(output.name)
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BODY:
                    return _answer("Paket zu groß (max. 256 MiB).", 413)
                await run_in_threadpool(output.write, chunk)
        if not size:
            return _answer("Paket fehlt.", 400)
        store = ReleaseStore(settings.release_root)
        result = await run_in_threadpool(partial(store.publish, scope, archive, expected))
        return JSONResponse(result, status_code=201 if result["created"] else 200,
                            headers={"Cache-Control": "no-store"})
    except ClientDisconnect:
        return _answer("Upload abgebrochen.", 400)
    except ReleaseError as error:
        return _release_error(error)
    except OSError:
        LOG.exception("Release-Upload für %s fehlgeschlagen", scope)
        return _answer("Release konnte nicht gespeichert werden.", 500)
    finally:
        if archive is not None:
            try:
                await run_in_threadpool(partial(archive.unlink, missing_ok=True))
            except OSError:
                LOG.warning("Temporäre Release-Upload-Datei konnte nicht entfernt werden.", exc_info=True)


async def rollback(request: Request, settings: Settings, scope: str) -> JSONResponse:
    if not _authenticated(request, settings):
        return _answer("unbefugt", 401)
    if not _valid_scope(scope):
        return _answer("Scope fehlt oder ist ungültig.", 400)
    if _content_length_exceeds(request, MAX_ROLLBACK_BODY):
        return _answer("Rollback-Anfrage ist zu groß.", 413)

    try:
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_ROLLBACK_BODY:
                return _answer("Rollback-Anfrage ist zu groß.", 413)
        if body:
            try:
                raw = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                return _answer("Rollback-Body ist kein gültiges JSON.", 400)
            if not isinstance(raw, dict) or set(raw) - {"release_id"}:
                return _answer("Rollback-Body erwartet höchstens release_id.", 400)
            release_id = raw.get("release_id")
            if "release_id" in raw and (not isinstance(release_id, str)
                                        or not RELEASE_ID_RE.fullmatch(release_id)):
                return _answer("Release-ID ist ungültig.", 400)
        else:
            release_id = None
        store = ReleaseStore(settings.release_root)
        result = await run_in_threadpool(partial(store.rollback, scope, release_id))
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except ClientDisconnect:
        return _answer("Anfrage abgebrochen.", 400)
    except ReleaseError as error:
        return _release_error(error)
    except OSError:
        LOG.exception("Rollback für %s fehlgeschlagen", scope)
        return _answer("Rollback konnte nicht gespeichert werden.", 500)


__all__ = ["publish", "rollback"]
