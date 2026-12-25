"""Lesender Zugriff auf den App-Katalog `klasse-katalog/katalog.json`.

Der App-Katalog hat ein eigenes Layout und wird deshalb über einen eigenen Port
statt über den klassenbezogenen `CatalogReader` erschlossen. Diese erste Stufe
liefert bewusst noch die bisherige Dict-Projektion; ein fachliches App-Modell
kann später hinter derselben Schnittstelle ergänzt werden.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class AppCatalogReader(Protocol):
    """Liest die Dict-Projektion eines App-Katalogs oder `None` bei fehlendem/defektem Stand."""

    def read(self) -> dict | None: ...


@dataclass(frozen=True)
class _Stand:
    key: tuple[int, ...]
    text: str | None


class WebrootAppCatalogReader:
    """Liest `<webroot>/klasse-katalog/katalog.json` mit invalidierendem Cache.

    Der Cache-Schlüssel enthält Inode, mtime, ctime und Größe. Gespeichert wird
    JSON-Text, damit jeder Aufruf eine eigene Dict-Kopie erhält und Aufrufer den
    zwischengespeicherten Stand nicht verändern können.
    """

    def __init__(self, webroot: str | Path):
        self.webroot = Path(webroot)
        self._cache: _Stand | None = None
        self._lock = threading.Lock()

    def _pfad(self) -> Path | None:
        base = self.webroot.resolve()
        pfad = (base / "klasse-katalog" / "katalog.json").resolve()
        return pfad if pfad.is_relative_to(base) else None

    def _stand(self) -> _Stand | None:
        pfad = self._pfad()
        if pfad is None:
            with self._lock:
                self._cache = None
            return None
        try:
            stat = pfad.stat()
        except OSError:
            with self._lock:
                self._cache = None
            return None
        key = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        with self._lock:
            stand = self._cache
        if stand is not None and stand.key == key:
            return stand
        stand = _Stand(key, self._laden(pfad))
        with self._lock:
            self._cache = stand
        return stand

    @staticmethod
    def _laden(pfad: Path) -> str | None:
        try:
            data = json.loads(pfad.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        return json.dumps(data, ensure_ascii=False)

    def read(self) -> dict | None:
        stand = self._stand()
        return json.loads(stand.text) if stand and stand.text is not None else None


_APP_LESER: dict[str, WebrootAppCatalogReader] = {}
_APP_LESER_LOCK = threading.Lock()


def app_catalog_reader(webroot: str | Path) -> WebrootAppCatalogReader:
    """Gemeinsamer Reader je Webroot, damit alle Konsumenten denselben Cache verwenden."""
    key = str(Path(webroot).resolve())
    with _APP_LESER_LOCK:
        leser = _APP_LESER.get(key)
        if leser is None:
            leser = _APP_LESER[key] = WebrootAppCatalogReader(key)
        return leser
