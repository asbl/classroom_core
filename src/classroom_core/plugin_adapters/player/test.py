"""Kompetenztests (`classroom.test/1`) als Player-Material.

Die Seite `/classroom/test/<klasse>/<name>` meldet ihr Ergebnis im selben Format wie die
Lernapps (`ggs-lernapp-result`), daher gibt es hier nur die Auflösung der Adresse.
"""

import hashlib
import re

from ...catalog.schema_v1 import test_id
from ...kompetenztest import PLAYER_TEST, TestFehler, lade_test, test_bytes
from ...player.contract import Material, MaterialRef

_SEITE_RE = re.compile(r"/classroom/test/(klasse-(?:katalog|[0-9]{2}))/([a-z0-9][a-z0-9-]{0,79})")


def test_material_fuer_href(settings, href: str, version: str = "1") -> Material | None:
    treffer = _SEITE_RE.fullmatch(href or "")
    data = test_bytes(settings, *treffer.groups()) if treffer else None
    if data is None:
        return None
    try:
        titel = lade_test(data).titel
    except TestFehler:
        return None
    return Material(
        protocol="classroom.player/1",
        ref=MaterialRef(material_id=test_id(*treffer.groups()), version=version,
                        sha256=hashlib.sha256(data).hexdigest()),
        player=PLAYER_TEST, title=titel, capabilities=frozenset({"scoring", "completion"}))
