"""Registry für optionale LTI-Integrationen.

Der Host registriert Routen nur über diesen Vertrag. Identität, Codes, Rechte und
Speicherung bleiben in classroom_core; Plattformprotokolle liegen in Adaptern.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class LtiAdapter:
    """Eine LTI-Integration mit ihrer bisherig kompatiblen Routenregistrierung."""

    name: str
    register_routes: Callable[[Any, Any], None]


_REGISTRY: dict[str, LtiAdapter] = {}
_LOADED = False


def register(adapter: LtiAdapter) -> None:
    """Registriert oder ersetzt eine Integration unter ihrem Namen."""
    if not adapter.name:
        raise ValueError("LTI-Adaptername fehlt")
    _REGISTRY[adapter.name] = adapter


def _load_defaults() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    from . import moodle

    _REGISTRY.setdefault("moodle", LtiAdapter("moodle", moodle.register_lti))


def adapters() -> dict[str, LtiAdapter]:
    """Liefert eine Kopie der registrierten Integrationen."""
    _load_defaults()
    return dict(_REGISTRY)


def adapter(name: str = "moodle") -> LtiAdapter:
    _load_defaults()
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
