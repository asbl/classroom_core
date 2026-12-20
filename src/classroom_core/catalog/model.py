"""Kanonisches Katalogmodell `classroom.catalog/1` (ADR 0001).

Classroom ist die einzige schreibende Instanz für Inhalte. Das Modell beschreibt sie
unabhängig vom Quellformat:

- ContentItem:    ein Inhalt mit stabiler Material-ID (Arbeitsblatt, Lernapp, Förderangebot …)
- ContentVersion: ein unveränderlicher Stand dieses Inhalts (Dateien, Hash, Player-Start)
- Placement:      ein Einsatz eines Inhalts in einer Sammlung, mit eigener Kennung und den
                  früheren Schlüsseln, unter denen gespeicherte Daten ihn ansprechen
- Section:        geordneter Abschnitt einer Sammlung (Bereich einer Stunde, Kurskapitel)
- Collection:     eine Unterrichtsstunde oder ein Kurs
- Catalog:        alle Sammlungen und Inhalte eines Bereichs (heute: einer Klasse)

Alle Objekte sind tief unveränderlich: Listen werden zu Tupeln, Objekte zu schreibgeschützten
Mappings. Ein zwischengespeicherter Katalog kann deshalb gefahrlos geteilt werden.

Angaben, die nur für die exakte Rückübersetzung in ein Quellformat nötig sind, stehen nicht
in den kanonischen Feldern, sondern gekapselt in `Catalog.legacy_v1`; nur `manifest_v1.py`
kennt deren Aufbau.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Any, Literal, NamedTuple

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    WrapSerializer,
    model_validator,
)

CATALOG_SCHEMA = "classroom.catalog/1"

MaterialId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$")]
# Stundenkennungen des Altbestands dürfen wie STUNDE_RE in publish.py mit _ oder - beginnen.
CollectionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}$")]
PlacementId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._:-]{0,299}$")]
VersionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
Slug = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]
Text = Annotated[str, Field(min_length=1, max_length=2048)]
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]

FileRole = Literal["pdf", "thumb", "html", "h5p"]
Visibility = Literal["public", "teacher"]


def _freeze(value: Any) -> Any:
    """JSON-Wert prüfen und tief unveränderlich machen."""
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("Objektschlüssel müssen Texte sein.")
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise ValueError(f"Kein JSON-Wert: {type(value).__name__}")


def thaw(value: Any) -> Any:
    """Gefrorenen JSON-Wert wieder in gewöhnliche Listen und Dicts umwandeln."""
    if isinstance(value, Mapping):
        return {key: thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [thaw(item) for item in value]
    return value


Json = Annotated[Any, BeforeValidator(_freeze), PlainSerializer(thaw)]
Props = Annotated[Mapping[str, Any], AfterValidator(_freeze), PlainSerializer(thaw)]


def _leer() -> Mapping[str, Any]:
    return MappingProxyType({})


def _frozen_mapping(value: dict) -> Mapping:
    return MappingProxyType(dict(value))


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FileRef(_Model):
    role: FileRole
    href: Text


class ContentVersion(_Model):
    """Unveränderlicher Stand eines Inhalts. Neue Dateien ergeben eine neue Version."""
    version: VersionId
    revision: Text | None = None      # Versionskennung des Erzeugers (Schema 1: `v`, landet in Events)
    sha256: Sha256 | None = None
    files: tuple[FileRef, ...] = ()
    entry: Text | None = None         # Startdatei des Players
    props: Props = Field(default_factory=_leer)

    @model_validator(mode="after")
    def _eindeutige_rollen(self) -> ContentVersion:
        rollen = [datei.role for datei in self.files]
        if len(rollen) != len(set(rollen)):
            raise ValueError("Jede Dateirolle darf je Version nur einmal vorkommen.")
        return self

    def file(self, role: FileRole) -> str | None:
        return next((datei.href for datei in self.files if datei.role == role), None)


class ContentItem(_Model):
    material_id: MaterialId
    category: Slug                    # material, exercise, support; Kurse ergänzen eigene Arten
    kind: Text | None = None          # feinere Art des Erzeugers (worksheet, loesung, presentation …)
    role: Text | None = None          # didaktische Rolle (unterricht, foerder)
    title: Text | None = None
    subject: Text | None = None
    topic: Text | None = None
    subtopic: Text | None = None
    license: Text | None = None
    player: Slug | None = None        # Player-Vertrag classroom.player/1, z. B. "lernapp"
    visibility: Visibility = "public"
    aliases: tuple[MaterialId, ...] = ()
    versions: tuple[ContentVersion, ...] = Field(min_length=1)   # Veröffentlichungsreihenfolge
    props: Props = Field(default_factory=_leer)

    @model_validator(mode="after")
    def _versionen(self) -> ContentItem:
        kennungen = [v.version for v in self.versions]
        if len(kennungen) != len(set(kennungen)):
            raise ValueError("Doppelte Versionskennung.")
        if self.material_id in self.aliases:
            raise ValueError("Ein Inhalt ist nicht sein eigener Alias.")
        return self

    @property
    def current(self) -> ContentVersion:
        return self.versions[-1]

    def version(self, version: str | None = None) -> ContentVersion | None:
        if version is None:
            return self.current
        return next((v for v in self.versions if v.version == version), None)


class Placement(_Model):
    placement_id: PlacementId
    material_id: MaterialId
    version: VersionId | None = None  # gepinnte Version; None folgt der aktuellen
    aliases: tuple[Text, ...] = ()    # frühere Schlüssel gespeicherter Daten (Events, Freigaben …)
    attrs: Props = Field(default_factory=_leer)              # einsatzbezogene Angaben (Set, Titel der Variante, URL …)


class Section(_Model):
    """Abschnitt einer Sammlung: Bereich einer Stunde (material, uebungen …) oder Kurskapitel."""
    slug: Slug
    title: Text | None = None
    due: Text | None = None
    optional: bool = False
    hidden: bool = False
    entries: tuple[Placement, ...] = ()
    props: Props = Field(default_factory=_leer)  # erzeugerbezogene Angaben, z. B. Kursquelle


class Collection(_Model):
    collection_id: CollectionId
    kind: Literal["lesson", "course"]
    title: Text | None = None
    date: Text | None = None
    due: Text | None = None
    group: Text | None = None         # Lerngruppe
    topic: Text | None = None
    unit: Text | None = None          # Einheit (Quellpfad des Erzeugers)
    unit_title: Text | None = None
    aliases: tuple[CollectionId, ...] = ()
    sections: tuple[Section, ...] = ()
    props: Props = Field(default_factory=_leer)

    @model_validator(mode="after")
    def _abschnitte(self) -> Collection:
        slugs = [s.slug for s in self.sections]
        if len(slugs) != len(set(slugs)):
            raise ValueError("Doppelter Abschnitt in der Sammlung.")
        return self

    def refs(self) -> tuple[str, ...]:
        """Angaben, unter denen Altdaten diese Sammlung ansprechen: Kennung, frühere Kennungen,
        Datum und `<datum>|<einheit>` (Hervorhebungen)."""
        einheit = f"{self.date}|{self.unit or ''}" if self.date else None
        return tuple(dict.fromkeys(x for x in (self.collection_id, *self.aliases, self.date, einheit) if x))

    def section(self, slug: str) -> Section | None:
        return next((s for s in self.sections if s.slug == slug), None)


class PlacementRef(NamedTuple):
    collection: Collection
    section: Section
    placement: Placement


Items = Annotated[dict[MaterialId, ContentItem], AfterValidator(_frozen_mapping),
                  WrapSerializer(lambda value, handler: handler(dict(value)))]


class Catalog(_Model):
    catalog_schema: Literal["classroom.catalog/1"] = Field(CATALOG_SCHEMA, alias="schema")
    scope: Slug
    generated: Text | None = None
    collections: tuple[Collection, ...] = ()
    items: Items = Field(default_factory=_leer)
    props: Props = Field(default_factory=_leer)
    legacy_v1: Json = None            # nur für die Schema-1-Rückübersetzung, siehe manifest_v1.py

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    @model_validator(mode="after")
    def _verweise(self) -> Catalog:
        namen: dict[str, str] = {}
        for key, item in self.items.items():
            if key != item.material_id:
                raise ValueError(f"Katalogschlüssel {key!r} passt nicht zur Material-ID.")
            for name in (item.material_id, *item.aliases):
                if namen.setdefault(name, key) != key:
                    raise ValueError(f"Material-ID oder Alias {name!r} ist mehrdeutig.")
        kennungen = [c.collection_id for c in self.collections]
        if len(kennungen) != len(set(kennungen)):
            raise ValueError("Doppelte Sammlungskennung im Katalog.")
        einsaetze = set()
        for ref in self.placement_refs():
            placement = ref.placement
            if placement.placement_id in einsaetze:
                raise ValueError(f"Doppelte Einsatzkennung {placement.placement_id!r}.")
            einsaetze.add(placement.placement_id)
            item = self.items.get(placement.material_id)
            if item is None:
                raise ValueError(f"Einsatz verweist auf unbekannten Inhalt {placement.material_id!r}.")
            if item.version(placement.version) is None:
                raise ValueError(f"Einsatz verweist auf unbekannte Version {placement.version!r}.")
        return self

    # --- Auflösung ---------------------------------------------------------------------

    def item(self, ref: str) -> ContentItem | None:
        """Inhalt zu Material-ID oder früherer Material-ID."""
        if ref in self.items:
            return self.items[ref]
        return next((i for i in self.items.values() if ref in i.aliases), None)

    def collection(self, collection_id: str) -> Collection | None:
        return next((c for c in self.collections if c.collection_id == collection_id), None)

    def find_collections(self, ref: str) -> list[Collection]:
        """Sammlungen zu Kennung, früherer Kennung, Datum oder `<datum>|<einheit>`, in Katalog-
        reihenfolge. Ein Datum kann mehrere Stunden treffen; die Auswahl bleibt beim Aufrufer."""
        return [c for c in self.collections if ref and ref in c.refs()]

    def placement_refs(self) -> list[PlacementRef]:
        return [PlacementRef(c, s, p) for c in self.collections for s in c.sections for p in s.entries]

    def find_placements(self, ref: str) -> list[PlacementRef]:
        """Einsätze zu Einsatzkennung oder früherem Schlüssel (z. B. `om:<stunde>:<set>`)."""
        return [r for r in self.placement_refs()
                if ref and (ref == r.placement.placement_id or ref in r.placement.aliases)]

    def placements(self, material_id: str) -> list[PlacementRef]:
        return [r for r in self.placement_refs() if r.placement.material_id == material_id]

    def version_of(self, placement: Placement) -> ContentVersion:
        return self.items[placement.material_id].version(placement.version)
