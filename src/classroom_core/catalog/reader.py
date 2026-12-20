"""Lesender Katalogzugriff.

Konsumenten (Auswertung, Förderung, Player, Views) sollen Inhalte nur noch über einen
CatalogReader lesen, nicht mehr über Manifestdateien im Webroot. Heute gibt es den
Webroot-Leser für den Altbestand; ein HTTP-Leser gegen die Classroom-Katalog-API folgt
mit dem Release-Endpunkt und erfüllt dieselbe Schnittstelle.
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path
from typing import Protocol

from ..stats import load_manifest
from .manifest_v1 import from_manifest_v1
from .model import Catalog

LOG = logging.getLogger(__name__)
SCOPE_RE = re.compile(r"klasse-\d{2}")


class CatalogReader(Protocol):
    def scopes(self) -> list[str]: ...

    def catalog(self, scope: str) -> Catalog | None: ...


class WebrootCatalogReader:
    """Liest veröffentlichte Klassenmanifeste (`<webroot>/klasse-NN/manifest.json`).

    Ergebnisse werden je Datei nach (mtime, Größe) zwischengespeichert; ein neu
    veröffentlichtes Manifest wird beim nächsten Zugriff gelesen. Ungültige Manifeste
    ergeben None und eine Logmeldung, wie bisher bei `load_manifest`.
    """

    def __init__(self, webroot: str | Path):
        self.webroot = Path(webroot)
        self._cache: dict[str, tuple[tuple[int, int], Catalog | None]] = {}
        self._lock = threading.Lock()

    def _pfad(self, scope: str) -> Path | None:
        if not SCOPE_RE.fullmatch(str(scope or "")):
            return None
        base = self.webroot.resolve()
        pfad = (base / scope / "manifest.json").resolve()
        return pfad if pfad.is_relative_to(base) else None

    def scopes(self) -> list[str]:
        try:
            kandidaten = sorted(p.name for p in self.webroot.iterdir() if SCOPE_RE.fullmatch(p.name))
        except OSError:
            return []
        return [scope for scope in kandidaten if (pfad := self._pfad(scope)) is not None and pfad.is_file()]

    def catalog(self, scope: str) -> Catalog | None:
        pfad = self._pfad(scope)
        if pfad is None:
            return None
        try:
            stat = pfad.stat()
        except OSError:
            return None
        stand = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            treffer = self._cache.get(scope)
        if treffer and treffer[0] == stand:
            return treffer[1]
        manifest = load_manifest(self.webroot, scope)
        katalog = None
        if manifest is not None:
            try:
                katalog = from_manifest_v1(manifest, scope)
            except ValueError as error:
                LOG.warning("Katalog %s nicht lesbar: %s", scope, str(error).splitlines()[0][:200])
        with self._lock:
            self._cache[scope] = (stand, katalog)
        return katalog
