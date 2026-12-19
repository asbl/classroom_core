"""Player-Vertrag v1 und seine Adapter/Host — öffentlicher Einstieg.

- contract: Material, Launch, Event, accept_event, start_player (reiner Vertrag)
- legacy:   bestehende Mathe-/Informatik-Apps (ggs-lernapp-result, report.js)
- xapi:     H5P-Kurse (xAPI-Statements, Player `h5p`)
- catalog:  Material-Auflösung aus Webroot-URLs
- host:     Endpunkte und Speicherung am Classroom-Host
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
from .legacy import (
    LEGACY_CAPABILITIES,
    PLAYER_LEGACY,
    LegacyLernappPlayer,
    legacy_material,
    translate_legacy,
)
from .xapi import (
    H5P_CAPABILITIES,
    PLAYER_H5P,
    h5p_material,
    translate_xapi,
)
from .catalog import material_fuer_href
from .host import (
    activity_id_fuer,
    load_launch,
    pos_aus_activity,
    post_attempt,
    post_events,
    post_legacy,
    post_xapi,
)

__all__ = [
    "Activity", "Capability", "Event", "Identifier", "Launch", "Material", "MaterialRef",
    "Player", "accept_event", "start_player",
    "LEGACY_CAPABILITIES", "PLAYER_LEGACY", "LegacyLernappPlayer", "legacy_material", "translate_legacy",
    "H5P_CAPABILITIES", "PLAYER_H5P", "h5p_material", "translate_xapi",
    "material_fuer_href",
    "activity_id_fuer", "load_launch", "pos_aus_activity",
    "post_attempt", "post_events", "post_legacy", "post_xapi",
]
