"""Player-Vertrag und lazy Kompatibilitäts-Exports für Formatadapter und Host.

Der Vertrag wird eager geladen. Fachadapter und Host werden erst bei Zugriff
nachgeladen, damit Adapter den Vertrag ohne Importzyklus verwenden können.
"""

from .contract import (
    Activity,
    Capability,
    Event,
    Identifier,
    Launch,
    Material,
    MaterialRef,
    Player,
    accept_event,
    start_player,
)

_LEGACY_NAMES = {
    "LEGACY_CAPABILITIES", "PLAYER_LEGACY", "LegacyLernappPlayer",
    "legacy_material", "translate_legacy",
}
_H5P_NAMES = {"H5P_CAPABILITIES", "PLAYER_H5P", "h5p_material", "translate_xapi"}
_HOST_NAMES = {
    "activity_id_fuer", "load_launch", "pos_aus_activity",
    "post_attempt", "post_events", "post_legacy", "post_xapi",
}

__all__ = [
    "Activity", "Capability", "Event", "Identifier", "Launch", "Material", "MaterialRef",
    "Player", "accept_event", "start_player",
    *_LEGACY_NAMES, *_H5P_NAMES, "material_fuer_href", *_HOST_NAMES,
]


def __getattr__(name: str):
    if name in _LEGACY_NAMES:
        from ..plugin_adapters.player import legacy
        return getattr(legacy, name)
    if name in _H5P_NAMES:
        from ..plugin_adapters.player import xapi
        return getattr(xapi, name)
    if name == "material_fuer_href":
        from ..plugin_adapters.player import catalog
        return catalog.material_fuer_href
    if name in _HOST_NAMES:
        from . import host
        return getattr(host, name)
    raise AttributeError(name)
