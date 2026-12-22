"""Adapter für den pfadbereinigten Kursraum-Export ``h5p-courses.preview/1``.

Der MDX-Parser und die Paketprüfung bleiben im Erzeuger ``h5p-courses``. Dieser
Adapter ist die eigene Importgrenze, wie ``manifest_v1`` für Schema 1: Er akzeptiert
nur den dokumentierten Export und erzeugt das kanonische Katalogmodell. Absolute
Serverpfade werden nicht übernommen.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote

from ...catalog.model import (
    Catalog,
    Collection,
    ContentItem,
    ContentVersion,
    FileRef,
    Placement,
    Section,
)
from . import CourseArtifact, CourseImport

COURSE_PREVIEW_SCHEMA = "h5p-courses.preview/1"
COURSE_PREVIEW_PRODUCER = "h5p-courses"
_HEX64 = re.compile(r"^[a-f0-9]{64}$")


@dataclass(frozen=True)
class _Package:
    href: str
    sha256: str
    bytes: int


@dataclass(frozen=True)
class _Activity:
    position: int
    identifier: str
    title: str
    kind: str
    player: str
    ref: str
    package: _Package | None


@dataclass(frozen=True)
class _Chapter:
    position: int
    slug: str
    title: str
    due: str | None
    optional: bool
    hidden: bool
    synced: bool
    source: str
    activities: tuple[_Activity, ...]


def _obj(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} ist kein Objekt.")
    if not all(isinstance(key, str) for key in value):
        raise ValueError(f"{name}: Objektschlüssel müssen Texte sein.")
    return value


def _fields(value: Mapping[str, Any], allowed: set[str], name: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"Unbekannte Felder in {name}: {sorted(unknown)}")


def _required(value: Mapping[str, Any], key: str, name: str) -> Any:
    if key not in value:
        raise ValueError(f"Feld {name}.{key} fehlt.")
    return value[key]


def _text(value: Any, name: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError(f"{name} muss ein {'Text' if empty else 'nichtleerer Text'} sein.")
    return value


def _bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} muss ein boolescher Wert sein.")
    return value


def _position(value: Any, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} muss eine nichtnegative Ganzzahl sein.")
    return value


def _hash(value: Any, name: str) -> str:
    text = _text(value, name)
    if not _HEX64.fullmatch(text):
        raise ValueError(f"{name} muss ein SHA-256-Hash sein.")
    return text


def _relative(value: Any, name: str) -> str:
    text = _text(value, name)
    if (text.startswith(("/", "\\")) or "\\" in text or "://" in text
            or "\x00" in text or unquote(text) != text or re.match(r"^[A-Za-z]:", text)):
        raise ValueError(f"{name} muss ein relativer Pfad sein.")
    path = PurePosixPath(text)
    if (path.is_absolute() or path.as_posix() in ("", ".")
            or any(part in ("", ".", "..") for part in path.parts)):
        raise ValueError(f"{name} muss ein relativer Pfad ohne '..' sein.")
    return path.as_posix()


def _package(value: Any, name: str) -> _Package | None:
    if value is None:
        return None
    raw = _obj(value, name)
    _fields(raw, {"href", "sha256", "bytes"}, name)
    return _Package(
        href=_relative(_required(raw, "href", name), f"{name}.href"),
        sha256=_hash(_required(raw, "sha256", name), f"{name}.sha256"),
        bytes=_position(_required(raw, "bytes", name), f"{name}.bytes"),
    )


def _activity(value: Any, name: str) -> _Activity:
    raw = _obj(value, name)
    _fields(raw, {"position", "identifier", "title", "kind", "player", "ref", "package"}, name)
    player = _text(_required(raw, "player", name), f"{name}.player")
    ref = _text(_required(raw, "ref", name), f"{name}.ref", empty=True)
    package = _package(_required(raw, "package", name), f"{name}.package")
    if player == "h5p" and package is None:
        raise ValueError(f"{name}: H5P-Aktivität ohne Paket.")
    if player != "h5p" and package is not None:
        raise ValueError(f"{name}: Externe Aktivität darf kein H5P-Paket haben.")
    if player != "h5p" and not ref:
        raise ValueError(f"{name}: Externe Aktivität ohne Materialreferenz.")
    return _Activity(
        position=_position(_required(raw, "position", name), f"{name}.position"),
        identifier=_text(_required(raw, "identifier", name), f"{name}.identifier"),
        title=_text(_required(raw, "title", name), f"{name}.title"),
        kind=_text(_required(raw, "kind", name), f"{name}.kind"),
        player=player,
        ref=ref,
        package=package,
    )


def _chapter(value: Any, name: str) -> _Chapter:
    raw = _obj(value, name)
    _fields(raw, {"position", "slug", "title", "due_date", "optional", "hidden", "synced",
                  "source", "source_missing", "activities"}, name)
    if _bool(_required(raw, "source_missing", name), f"{name}.source_missing"):
        raise ValueError(f"{name}: Kapitelquelle fehlt.")
    due = _text(_required(raw, "due_date", name), f"{name}.due_date", empty=True)
    raw_activities = _required(raw, "activities", name)
    if not isinstance(raw_activities, list):
        raise ValueError(f"{name}.activities muss eine Liste sein.")
    activities = tuple(_activity(item, f"{name}.activities[{index}]")
                       for index, item in enumerate(raw_activities))
    positions = [activity.position for activity in activities]
    if len(positions) != len(set(positions)):
        raise ValueError(f"{name}: Doppelte Aktivitätsposition.")
    return _Chapter(
        position=_position(_required(raw, "position", name), f"{name}.position"),
        slug=_text(_required(raw, "slug", name), f"{name}.slug"),
        title=_text(_required(raw, "title", name), f"{name}.title"),
        due=due or None,
        optional=_bool(_required(raw, "optional", name), f"{name}.optional"),
        hidden=_bool(_required(raw, "hidden", name), f"{name}.hidden"),
        synced=_bool(_required(raw, "synced", name), f"{name}.synced"),
        source=_relative(_required(raw, "source", name), f"{name}.source"),
        activities=tuple(sorted(activities, key=lambda activity: activity.position)),
    )


def _material_id(slug: str, activity: _Activity) -> str:
    return f"h5p:{slug}:{activity.identifier}" if activity.player == "h5p" else activity.ref


def from_course_preview(payload: Any, *, scope: str = "kurse") -> Catalog:
    """Bildet einen Export auf einen Katalog mit genau einer Kurs-Collection ab.

    H5P-Aktivitäten erhalten ``h5p:<kurs>:<aktivität>`` und eine gepinnte
    Paketversion. Bei anderen Playern ist ``ref`` die unveränderte Material-ID;
    ihr versionsloser Verweis folgt der aktuellen Version und enthält bewusst
    keinen erfundenen Hash. Mehrere Einsätze derselben externen Referenz teilen
    sich ein ContentItem.
    """
    root = _obj(payload, "Export")
    _fields(root, {"schema", "producer", "course"}, "Export")
    if _required(root, "schema", "Export") != COURSE_PREVIEW_SCHEMA:
        raise ValueError(f"Erwartet wird {COURSE_PREVIEW_SCHEMA}.")
    producer = _text(_required(root, "producer", "Export"), "Export.producer")
    if producer != COURSE_PREVIEW_PRODUCER:
        raise ValueError(f"Nicht unterstützter Kursraum-Erzeuger: {producer!r}.")
    raw_course = _obj(_required(root, "course", "Export"), "Export.course")
    _fields(raw_course, {"slug", "title", "revision", "source_fingerprint", "chapters"}, "Export.course")
    slug = _text(_required(raw_course, "slug", "Export.course"), "Export.course.slug")
    title = _text(_required(raw_course, "title", "Export.course"), "Export.course.title")
    revision = _hash(_required(raw_course, "revision", "Export.course"), "Export.course.revision")
    fingerprint = _hash(_required(raw_course, "source_fingerprint", "Export.course"),
                        "Export.course.source_fingerprint")
    raw_chapters = _required(raw_course, "chapters", "Export.course")
    if not isinstance(raw_chapters, list):
        raise ValueError("Export.course.chapters muss eine Liste sein.")
    chapters = [_chapter(item, f"Export.course.chapters[{index}]")
                for index, item in enumerate(raw_chapters)]
    chapter_positions = [chapter.position for chapter in chapters]
    if len(chapter_positions) != len(set(chapter_positions)):
        raise ValueError("Doppelte Kapitelposition.")
    chapter_slugs = [chapter.slug for chapter in chapters]
    if len(chapter_slugs) != len(set(chapter_slugs)):
        raise ValueError("Doppelter Kapitel-Slug.")
    identifiers = [activity.identifier for chapter in chapters for activity in chapter.activities]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Aufgaben-ID wird im Kurs mehrfach verwendet.")
    chapters.sort(key=lambda chapter: chapter.position)

    occurrences: dict[str, list[tuple[_Chapter, _Activity]]] = {}
    for chapter in chapters:
        for activity in chapter.activities:
            occurrences.setdefault(_material_id(slug, activity), []).append((chapter, activity))

    items: dict[str, ContentItem] = {}
    versions: dict[str, ContentVersion] = {}
    for material_id, uses in occurrences.items():
        first = uses[0][1]
        players = {activity.player for _, activity in uses}
        kinds = {activity.kind for _, activity in uses}
        if len(players) != 1 or len(kinds) != 1:
            raise ValueError(f"Material-ID {material_id!r} hat widersprüchliche Player oder Arten.")
        if first.player == "h5p":
            if len(uses) != 1 or first.package is None:
                raise ValueError(f"H5P-Material-ID {material_id!r} ist nicht eindeutig.")
            package = first.package
            version = ContentVersion(
                version=package.sha256,
                sha256=package.sha256,
                files=(FileRef(role="h5p", href=package.href),),
                entry=package.href,
                props={COURSE_PREVIEW_PRODUCER: {"bytes": package.bytes}},
            )
            item = ContentItem(
                material_id=material_id,
                category="activity",
                kind=first.kind,
                title=first.title,
                player=first.player,
                versions=(version,),
                props={COURSE_PREVIEW_PRODUCER: {
                    "course": slug, "identifier": first.identifier, "ref": first.ref,
                }},
            )
        else:
            titles = {activity.title for _, activity in uses}
            version = ContentVersion(
                version="ref",
                props={COURSE_PREVIEW_PRODUCER: {"unresolved": True}},
            )
            item = ContentItem(
                material_id=material_id,
                category="activity",
                kind=first.kind,
                title=next(iter(titles)) if len(titles) == 1 else None,
                player=first.player,
                versions=(version,),
                props={COURSE_PREVIEW_PRODUCER: {"reference": first.ref}},
            )
        items[material_id] = item
        versions[material_id] = version

    sections = []
    for chapter in chapters:
        entries = []
        for activity in chapter.activities:
            material_id = _material_id(slug, activity)
            entries.append(Placement(
                placement_id=f"{slug}:{chapter.slug}:{activity.identifier}",
                material_id=material_id,
                version=versions[material_id].version if activity.player == "h5p" else None,
                aliases=(activity.identifier,),
                attrs={COURSE_PREVIEW_PRODUCER: {
                    "identifier": activity.identifier,
                    "position": activity.position,
                    "title": activity.title,
                    "kind": activity.kind,
                    "ref": activity.ref,
                }},
            ))
        sections.append(Section(
            slug=chapter.slug,
            title=chapter.title,
            due=chapter.due,
            optional=chapter.optional,
            hidden=chapter.hidden,
            entries=tuple(entries),
            props={COURSE_PREVIEW_PRODUCER: {"source": chapter.source, "synced": chapter.synced}},
        ))
    collection = Collection(
        collection_id=slug,
        kind="course",
        title=title,
        sections=tuple(sections),
        props={COURSE_PREVIEW_PRODUCER: {
            "producer": producer, "revision": revision, "source_fingerprint": fingerprint,
        }},
    )
    return Catalog(scope=scope, collections=(collection,), items=items)


def import_preview(payload: Any, scope: str = "kurse") -> CourseImport:
    """Liefert Katalog und Paketangaben über den generischen Importer-Vertrag."""
    catalog = from_course_preview(payload, scope=scope)
    artifacts = []
    for chapter in payload["course"]["chapters"]:
        for activity in chapter["activities"]:
            package = activity["package"]
            if package is not None:
                artifacts.append(CourseArtifact(
                    href=package["href"],
                    sha256=package["sha256"],
                    bytes=package["bytes"],
                ))
    return CourseImport(catalog=catalog, artifacts=tuple(artifacts))


__all__ = [
    "COURSE_PREVIEW_PRODUCER",
    "COURSE_PREVIEW_SCHEMA",
    "from_course_preview",
    "import_preview",
]
