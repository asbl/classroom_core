"""Registry für optionale LTI-Integrationen.

Der Host registriert Routen nur über diesen Vertrag. Identität, Codes, Rechte und
Speicherung bleiben in classroom_core; Plattformprotokolle liegen in Adaptern.
"""

from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable


@dataclass(frozen=True)
class LtiAdapter:
    """Eine LTI-Integration mit ihrer bisherig kompatiblen Routenregistrierung."""

    name: str
    register_routes: Callable[[Any, Any], None]


_REGISTRY: dict[str, LtiAdapter] = {}
_LOADED = False
_LOCK = RLock()


def register(adapter: LtiAdapter) -> None:
    """Registriert oder ersetzt eine Integration unter ihrem Namen."""
    if not adapter.name:
        raise ValueError("LTI-Adaptername fehlt")
    with _LOCK:
        _REGISTRY[adapter.name] = adapter


def _load_defaults() -> None:
    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        from . import moodle

        _REGISTRY.setdefault("moodle", LtiAdapter("moodle", moodle.register_lti))
        _LOADED = True


def adapters() -> dict[str, LtiAdapter]:
    """Liefert eine Kopie der registrierten Integrationen."""
    _load_defaults()
    with _LOCK:
        return dict(_REGISTRY)


def adapter(name: str = "moodle") -> LtiAdapter:
    _load_defaults()
    with _LOCK:
        try:
            return _REGISTRY[name]
        except KeyError:
            raise KeyError(f"Kein LTI-Adapter für {name!r} registriert") from None


def register_lti(app: Any, classroom: Any = None, *, name: str = "moodle") -> None:
    """Registriert die Routen des gewählten Adapters am bestehenden Host."""
    adapter(name).register_routes(app, classroom)


def reset_for_tests() -> None:
    """Setzt die Registry für isolierte Adaptertests zurück."""
    global _LOADED
    with _LOCK:
        _REGISTRY.clear()
        _LOADED = False


__all__ = [
    "LtiAdapter",
    "adapter",
    "adapters",
    "register",
    "register_lti",
    "reset_for_tests",
]
