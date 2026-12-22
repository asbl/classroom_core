"""Versionierte Registry für formatspezifische Kursimporte.

Der Release-Host kennt nur diesen Vertrag. Parser, Paketangaben und die Abbildung
auf das kanonische Katalogmodell liegen in den registrierten Adaptern.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable


@dataclass(frozen=True)
class CourseArtifact:
    """Ein vom Kursformat benanntes Paket, noch ohne Release-Pfadprüfung."""

    href: str
    sha256: str
    bytes: int


@dataclass(frozen=True)
class CourseImport:
    """Kanonischer Katalog und die vom Adapter gemeldeten Paketartefakte."""

    catalog: Any
    artifacts: tuple[CourseArtifact, ...] = ()


@dataclass(frozen=True)
class CourseImporter:
    """Ein Importer für genau ein Schema und einen Erzeuger."""

    schema: str
    producer: str
    load: Callable[[Any, str], CourseImport]


_REGISTRY: dict[tuple[str, str], CourseImporter] = {}
_LOADED = False
_LOCK = RLock()


def register(importer: CourseImporter) -> None:
    """Registriert oder ersetzt einen Importer unter ``(schema, producer)``."""
    if (not isinstance(importer.schema, str) or not importer.schema
            or not isinstance(importer.producer, str) or not importer.producer):
        raise ValueError("Schema und Erzeuger müssen nichtleere Texte sein")
    with _LOCK:
        _REGISTRY[(importer.schema, importer.producer)] = importer


def _load_defaults() -> None:
    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        from . import h5p_courses

        _REGISTRY.setdefault(
            (h5p_courses.COURSE_PREVIEW_SCHEMA, h5p_courses.COURSE_PREVIEW_PRODUCER),
            CourseImporter(
                h5p_courses.COURSE_PREVIEW_SCHEMA,
                h5p_courses.COURSE_PREVIEW_PRODUCER,
                h5p_courses.import_preview,
            ),
        )
        _LOADED = True


def adapters() -> dict[tuple[str, str], CourseImporter]:
    """Liefert eine Kopie der registrierten Importer inklusive Standardadapter."""
    _load_defaults()
    with _LOCK:
        return dict(_REGISTRY)


def importer_for(payload: Any) -> CourseImporter:
    """Wählt den Adapter anhand der versionierten Exportkennzeichnung."""
    if not isinstance(payload, Mapping):
        raise ValueError("Export ist kein Objekt.")
    schema = payload.get("schema")
    producer = payload.get("producer")
    if (not isinstance(schema, str) or not schema
            or not isinstance(producer, str) or not producer):
        raise ValueError("Schema und Erzeuger müssen nichtleere Texte sein.")
    available = adapters()
    try:
        return available[(schema, producer)]
    except KeyError:
        pass
    # Bei bekanntem Schema bleibt die ausführliche Erzeugerprüfung im Adapter.
    matches = [item for (candidate, _), item in available.items() if candidate == schema]
    if len(matches) == 1:
        return matches[0]
    raise ValueError(f"Kein Kursimport-Adapter für Schema {schema!r} registriert.")


def import_course(payload: Any, scope: str = "kurse") -> CourseImport:
    """Importiert einen Export mit dem aktuell registrierten Formatadapter."""
    return importer_for(payload).load(payload, scope)


def reset_for_tests() -> None:
    """Setzt die Registry für isolierte Adaptertests zurück."""
    global _LOADED
    with _LOCK:
        _REGISTRY.clear()
        _LOADED = False


__all__ = [
    "CourseArtifact",
    "CourseImport",
    "CourseImporter",
    "adapters",
    "import_course",
    "importer_for",
    "register",
    "reset_for_tests",
]
