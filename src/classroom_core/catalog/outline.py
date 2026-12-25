"""Öffentliche, datenminimierte Gliederung eines Katalogs."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from .course_preview import COURSE_PREVIEW_PRODUCER
from .manifest_v1 import display_item_for_placement
from .model import Catalog, ContentItem, Placement

_TITEL_FELDER = ("titel", "app_titel", "title")


def _titel(item: ContentItem, placement: Placement) -> str:
    for feld in _TITEL_FELDER:
        wert = placement.attrs.get(feld)
        if isinstance(wert, str) and wert.strip():
            return wert.strip()
    course = placement.attrs.get(COURSE_PREVIEW_PRODUCER)
    if isinstance(course, Mapping):
        title = course.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
    return item.title or item.kind or item.category


def public_outline(catalog: Catalog) -> list[dict[str, Any]]:
    """Gibt nur öffentliche Anzeigetexte aus; niemals IDs, Pfade oder Inhaltsdaten."""
    return _outline(catalog)


def editable_outline(catalog: Catalog, thumbnail=None, *, learning=False) -> list[dict[str, Any]]:
    """Gliederung für Editor und Lernansicht, weiterhin ohne Quellpfade oder Lösungen."""
    return _outline(catalog, thumbnail, editable=True, learning=learning)


def _outline(catalog: Catalog, thumbnail=None, *, editable=False, learning=False) -> list[dict[str, Any]]:
    collections: list[dict[str, Any]] = []
    for collection in catalog.collections:
        sections: list[dict[str, Any]] = []
        sheets = set()
        exercises = []
        for section in collection.sections:
            if section.hidden:
                continue
            entries: list[dict[str, Any]] = []
            for placement in section.entries:
                item = display_item_for_placement(catalog, placement)
                if item.visibility != "public" or item.kind == "loesung":
                    continue
                entry: dict[str, Any] = {
                    "title": _titel(item, placement),
                    "kind": item.kind or item.category,
                }
                if editable:
                    entry["key"] = hashlib.sha256(placement.placement_id.encode()).hexdigest()
                # Nur die Anzeigekategorie übernehmen, keine Rollen oder Quellen exportieren.
                if collection.kind == "lesson":
                    if item.category == "exercise":
                        entry["display"] = "exercises"
                        exercises.append((entry, placement.attrs.get("gruppe")))
                    elif item.kind == "presentation":
                        entry["display"] = "slides"
                    else:
                        sheets.add(entry["title"])
                        if item.role == "foerder" or item.category == "support":
                            entry["display"] = "support"
                if thumbnail and collection.kind == "lesson" and item.category == "material":
                    token = thumbnail(catalog.version_of(placement))
                    if token:
                        entry["thumbnail"] = token
                for feld in ("subject", "topic", "subtopic"):
                    wert = getattr(item, feld)
                    if wert:
                        entry[feld] = wert
                entries.append(entry)
            if entries:
                sections.append({"title": section.title or "Abschnitt", "entries": entries})
        # Nur bereits sichtbare Blatttitel für die Zuordnung verwenden.
        for exercise, label in exercises:
            if isinstance(label, str) and label in sheets:
                exercise["sheet"] = label
        if not sections:
            continue
        daten: dict[str, Any] = {
            "kind": collection.kind,
            "title": collection.title or collection.unit_title or (
                "Kurs" if collection.kind == "course" else "Stunde"),
            "sections": sections,
        }
        if collection.date:
            daten["date"] = collection.date
        if collection.topic:
            daten["topic"] = collection.topic
        if learning and collection.kind == "lesson":
            legacy = catalog.legacy_v1 if isinstance(catalog.legacy_v1, Mapping) else {}
            derived = legacy.get("derived_ids", ())
            daten["refs"] = list(collection.refs())
            daten["event"] = (collection.date if collection.collection_id in derived and collection.date
                              else collection.collection_id)
        collections.append(daten)
    return collections


__all__ = ["editable_outline", "public_outline"]
