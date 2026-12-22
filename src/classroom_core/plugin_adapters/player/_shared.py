"""Gemeinsame Helfer der Adapter (Legacy-Apps und H5P/xAPI)."""

import hashlib
from typing import Any

from pydantic import TypeAdapter, ValidationError

from ...player.contract import Event, Identifier

_ID_ADAPTER = TypeAdapter(Identifier)


def content_id(raw: bytes) -> str:
    """Stabile Event-ID aus dem Inhalt: erneute Zustellung derselben Nachricht bleibt idempotent."""
    return hashlib.sha256(raw).hexdigest()[:32]


def legacy_id(legacy_id: str, raw: bytes) -> str:
    """Legacy-ID übernehmen, wenn sie Identifier-konform ist (Dedup über die App-ID), sonst Hash."""
    try:
        return _ID_ADAPTER.validate_python(legacy_id)
    except ValidationError:
        return content_id(raw)


def event(attempt_id: str, event_id: str, data: dict[str, Any]) -> Event:
    return Event(protocol="classroom.player/1", attempt_id=attempt_id, event_id=event_id, data=data)


def canonical(raw: str | bytes) -> bytes:
    return raw if isinstance(raw, bytes) else raw.encode("utf-8")
