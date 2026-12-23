"""Registry für austauschbare Player- und Kursformat-Adapter.

Der Host registriert weder Legacy noch H5P fest. Standardadapter werden erst bei
der ersten Verwendung geladen; eigene Adapter können unter demselben Namen
registriert werden und bleiben dabei kompatibel zum Player-Vertrag.
"""

from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable


@dataclass(frozen=True)
class PlayerAdapter:
    name: str
    translate: Callable[[Any, str], list] | None = None
    resolve: Callable[[str, str, str], Any] | None = None
    factory: Callable[[], Any] | None = None
    # Wie resolve, aber mit Settings statt Webroot: für Inhalte, die auch in Releases liegen.
    locate: Callable[[Any, str, str], Any] | None = None


_REGISTRY: dict[str, PlayerAdapter] = {}
_LOADED = False
_LOCK = RLock()


def register(adapter: PlayerAdapter) -> None:
    """Registriert oder ersetzt einen Adapter unter seinem Player-Namen."""
    if not adapter.name:
        raise ValueError("Player-Name fehlt")
    with _LOCK:
        _REGISTRY[adapter.name] = adapter


def _load_defaults() -> None:
    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        from . import catalog, legacy, test, xapi
        for adapter in (
            PlayerAdapter(legacy.PLAYER_LEGACY, legacy.translate_legacy,
                          catalog.legacy_material_fuer_href, legacy.LegacyLernappPlayer),
            PlayerAdapter(xapi.PLAYER_H5P, xapi.translate_xapi,
                          catalog.h5p_material_fuer_href),
            PlayerAdapter(test.PLAYER_TEST, legacy.translate_legacy, locate=test.test_material_fuer_href),
        ):
            _REGISTRY.setdefault(adapter.name, adapter)
        _LOADED = True


def adapters() -> dict[str, PlayerAdapter]:
    """Liefert eine Kopie der registrierten Adapter inklusive Standardadapter."""
    _load_defaults()
    with _LOCK:
        return dict(_REGISTRY)


def adapter(name: str) -> PlayerAdapter:
    _load_defaults()
    with _LOCK:
        try:
            return _REGISTRY[name]
        except KeyError:
            raise KeyError(f"Kein Player-Adapter für {name!r} registriert") from None


def translate_with(name: str, raw: Any, attempt_id: str) -> list:
    """Übersetzt eine Nachricht mit dem aktuell registrierten Adapter."""
    translate = adapter(name).translate
    if translate is None:
        raise KeyError(f"Player-Adapter {name!r} hat keinen Übersetzer")
    return translate(raw, attempt_id)


def resolve_material(webroot: str, href: str, version: str = "1", *, settings: Any = None) -> Any | None:
    """Löst eine URL über die registrierten Format-Resolver auf."""
    for item in adapters().values():
        if item.locate is not None and settings is not None:
            material = item.locate(settings, href, version)
            if material is not None:
                return material
        if item.resolve is None:
            continue
        material = item.resolve(webroot, href, version)
        if material is not None:
            return material
    return None


def factories() -> dict[str, Callable[[], Any]]:
    """Liefert die registrierten Player-Factories für start_player."""
    return {name: item.factory for name, item in adapters().items() if item.factory is not None}


def reset_for_tests() -> None:
    """Setzt die Registry für isolierte Adaptertests zurück."""
    global _LOADED
    with _LOCK:
        _REGISTRY.clear()
        _LOADED = False
