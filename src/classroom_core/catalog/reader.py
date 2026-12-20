"""Lesender Katalogzugriff — der einzige Weg zu veröffentlichten Inhalten (ADR 0001).

Konsumenten (Auswertung, Förderung, Player, Views) lesen Inhalte über einen CatalogReader,
nicht über Manifestdateien. Heute gibt es den Webroot-Leser für den Altbestand; ein Leser
gegen den Classroom-Releasebestand folgt mit dem Release-Endpunkt und erfüllt dieselbe
Schnittstelle. Bestehender Code, der noch mit Schema-1-Dicts arbeitet, erhält sie über
`manifest_v1()` — erzeugt aus dem Katalog, nicht aus der Datei.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .manifest_v1 import from_manifest_v1, to_manifest_v1
from .model import Catalog

LOG = logging.getLogger(__name__)
SCOPE_RE = re.compile(r"klasse-\d{2}")


class CatalogReader(Protocol):
    def scopes(self) -> list[str]: ...

    def catalog(self, scope: str) -> Catalog | None: ...

    def manifest_v1(self, scope: str) -> dict | None: ...


@dataclass(frozen=True)
class _Stand:
    key: tuple[int, ...]
    catalog: Catalog | None
    manifest_text: str | None     # Schema-1-Projektion als JSON; jeder Aufruf erhält eine eigene Kopie


class WebrootCatalogReader:
    """Liest veröffentlichte Klassenmanifeste (`<webroot>/klasse-NN/manifest.json`).

    Je Datei wird der Stand (Inode, mtime, ctime, Größe) zwischengespeichert; eine neu
    veröffentlichte Datei wird beim nächsten Zugriff gelesen. Bei jedem neuen Stand wird
    die Schema-1-Projektion des Katalogs mit der Datei verglichen. Lässt sich ein Manifest
    nicht als Katalog darstellen oder weicht die Projektion ab, liefert `catalog()` None,
    `manifest_v1()` aber weiterhin den Dateiinhalt wie bisher `load_manifest` — mit einer
    Logmeldung, damit nicht konforme Altbestände sichtbar werden, ohne Auswertungen zu brechen.
    """

    def __init__(self, webroot: str | Path):
        self.webroot = Path(webroot)
        self._cache: dict[str, _Stand] = {}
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

    def _stand(self, scope: str) -> _Stand | None:
        pfad = self._pfad(scope)
        if pfad is None:
            return None
        try:
            stat = pfad.stat()
        except OSError:
            return None
        key = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        with self._lock:
            stand = self._cache.get(scope)
        if stand is not None and stand.key == key:
            return stand
        stand = _Stand(key, *self._laden(pfad, scope))
        with self._lock:
            self._cache[scope] = stand
        return stand

    @staticmethod
    def _laden(pfad: Path, scope: str) -> tuple[Catalog | None, str | None]:
        try:
            roh = json.loads(pfad.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, None
        if not isinstance(roh, dict) or roh.get("schema") != 1:
            return None, None
        try:
            katalog = from_manifest_v1(roh, scope)
            projektion = to_manifest_v1(katalog)
        except ValueError as error:
            LOG.warning("Katalog %s nicht darstellbar, Manifest wird unverändert gelesen: %s",
                        scope, str(error).splitlines()[0][:200])
            return None, json.dumps(roh, ensure_ascii=False)
        if projektion != roh:
            LOG.error("Katalogprojektion %s weicht vom Manifest ab, Manifest wird unverändert gelesen", scope)
            return None, json.dumps(roh, ensure_ascii=False)
        return katalog, json.dumps(projektion, ensure_ascii=False)

    def catalog(self, scope: str) -> Catalog | None:
        stand = self._stand(scope)
        return stand.catalog if stand else None

    def manifest_v1(self, scope: str) -> dict | None:
        stand = self._stand(scope)
        return json.loads(stand.manifest_text) if stand and stand.manifest_text else None


_LESER: dict[str, WebrootCatalogReader] = {}
_LESER_LOCK = threading.Lock()


def webroot_reader(webroot: str | Path) -> WebrootCatalogReader:
    """Gemeinsamer Leser je Webroot, damit sich alle Konsumenten einen Zwischenspeicher teilen."""
    key = str(Path(webroot).resolve())
    with _LESER_LOCK:
        leser = _LESER.get(key)
        if leser is None:
            leser = _LESER[key] = WebrootCatalogReader(key)
        return leser
