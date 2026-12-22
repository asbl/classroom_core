"""Versionierte Verträge für lesende Statistik-Exporte.

Die Aggregation bleibt in den Statistikmodulen und im separaten om-statistik-Dienst.
Dieses Paket prüft nur die Übergabe aggregierter Daten an externe Leser.
"""

from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable

STATISTICS_HEADER = "X-Classroom-Statistics-Schema"


@dataclass(frozen=True)
class StatisticsAdapter:
    """Ein versionierter Statistikexport mit Datenschutzvalidierung."""

    name: str
    schema: str
    validate: Callable[[Any], Any]


_REGISTRY: dict[str, StatisticsAdapter] = {}
_LOADED = False
_LOCK = RLock()


def register(adapter: StatisticsAdapter) -> None:
    if not adapter.name or not adapter.schema:
        raise ValueError("Statistikadaptername und Schema fehlen")
    with _LOCK:
        _REGISTRY[adapter.name] = adapter


def _load_defaults() -> None:
    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        from . import classroom

        _REGISTRY.setdefault(
            "classroom", StatisticsAdapter("classroom", classroom.SCHEMA, classroom.validate_export),
        )
        _LOADED = True


def adapters() -> dict[str, StatisticsAdapter]:
    _load_defaults()
    with _LOCK:
        return dict(_REGISTRY)


def adapter(name: str = "classroom") -> StatisticsAdapter:
    _load_defaults()
    with _LOCK:
        try:
            return _REGISTRY[name]
        except KeyError:
            raise KeyError(f"Kein Statistikadapter für {name!r} registriert") from None


def validate_statistics(payload: Any, *, name: str = "classroom") -> Any:
    """Prüft Form und Datenminimierung des Exports vor der Übergabe."""
    return adapter(name).validate(payload)


def statistics_headers(*, name: str = "classroom") -> dict[str, str]:
    """Kündigt die Vertragsversion an, ohne den bisherigen JSON-Body zu ändern."""
    return {STATISTICS_HEADER: adapter(name).schema}


def statistics_response(payload: Any, *, name: str = "classroom"):
    """Erzeugt die bisherige JSON-Antwort mit validiertem Vertragsheader."""
    from fastapi.responses import JSONResponse

    return JSONResponse(validate_statistics(payload, name=name), headers={
        "Cache-Control": "no-store",
        **statistics_headers(name=name),
    })


def reset_for_tests() -> None:
    global _LOADED
    with _LOCK:
        _REGISTRY.clear()
        _LOADED = False


__all__ = [
    "STATISTICS_HEADER",
    "StatisticsAdapter",
    "adapter",
    "adapters",
    "register",
    "reset_for_tests",
    "statistics_headers",
    "statistics_response",
    "validate_statistics",
]
