"""Kanonisches Katalogmodell `classroom.catalog/1` (ADR 0001).

Classroom ist die einzige schreibende Instanz für Inhalte. Das Modell beschreibt sie
unabhängig vom Quellformat:

- ContentItem: ein Inhalt mit stabiler Material-ID (Arbeitsblatt, Lernapp, Förderangebot …)
- Placement:   ein Einsatz dieses Inhalts in einer Sammlung, mit einsatzbezogenen Angaben
- Collection:  eine geordnete Sammlung — eine Unterrichtsstunde oder (später) ein Kurs
- Catalog:     alle Sammlungen und Inhalte eines Bereichs (heute: einer Klasse)

Ein Inhalt kommt im Katalog nur einmal vor, auch wenn er in mehreren Stunden eingesetzt
wird. Weicht ein Einsatz im Altbestand von den Inhaltsangaben ab, hält `Placement.overrides`
die abweichenden Angaben fest, statt sie stillschweigend zu verwerfen.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

CATALOG_SCHEMA = "classroom.catalog/1"

MaterialId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$")]
# Stundenkennungen des Altbestands dürfen wie STUNDE_RE in publish.py mit _ oder - beginnen.
CollectionId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}$")]
Slug = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]
Text = Annotated[str, Field(min_length=1, max_length=2048)]
Meta = dict[str, JsonValue]

Category = Literal["material", "exercise", "support"]
FileRole = Literal["pdf", "thumb", "html"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FileRef(_Model):
    role: FileRole
    href: Text


class ContentItem(_Model):
    material_id: MaterialId
    category: Category
    kind: Text | None = None          # feinere Art aus dem Quellformat (worksheet, loesung, start …)
    title: Text | None = None
    version: Text | None = None
    sha256: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")   # Inhalts-Hash (Player-Vertrag)
    player: Slug | None = None        # Player-Vertrag classroom.player/1, z. B. "lernapp"
    entry: Text | None = None         # Startdatei des Players (abgeleitet, nicht Teil des Quellformats)
    files: tuple[FileRef, ...] = ()
    subject: Text | None = None
    topic: Text | None = None
    subtopic: Text | None = None
    license: Text | None = None
    meta: Meta = Field(default_factory=dict)   # weitere Angaben des Quellformats, unverändert

    @model_validator(mode="after")
    def _eindeutige_rollen(self) -> ContentItem:
        rollen = [datei.role for datei in self.files]
        if len(rollen) != len(set(rollen)):
            raise ValueError("Jede Dateirolle darf je Inhalt nur einmal vorkommen.")
        return self

    def file(self, role: FileRole) -> str | None:
        return next((datei.href for datei in self.files if datei.role == role), None)


class Placement(_Model):
    material_id: MaterialId
    slot: Slug                        # Bereich der Sammlung: material, uebungen, foerder, Kapitel …
    attrs: Meta = Field(default_factory=dict)       # einsatzbezogene Angaben (set, pflicht, url …)
    overrides: Meta | None = None     # vollständige Inhaltsangaben, falls dieser Einsatz abweicht


class Section(_Model):
    """Abschnitt einer Sammlung, z. B. ein Kurskapitel. Unterrichtsstunden brauchen keine."""
    slug: Slug
    title: Text
    due: Text | None = None
    optional: bool = False
    hidden: bool = False


class Collection(_Model):
    collection_id: CollectionId
    kind: Literal["lesson", "course"]
    title: Text | None = None
    date: Text | None = None
    due: Text | None = None
    aliases: tuple[CollectionId, ...] = ()
    derived_id: bool = False          # Kennung aus Datum/Einheit/Titel abgeleitet, nicht angegeben
    slots: tuple[Slug, ...] = ()      # vorhandene Bereiche in Quellreihenfolge, auch leere
    sections: tuple[Section, ...] = ()
    entries: tuple[Placement, ...] = ()
    meta: Meta = Field(default_factory=dict)

    @model_validator(mode="after")
    def _bereiche(self) -> Collection:
        if len(self.slots) != len(set(self.slots)):
            raise ValueError("Doppelter Bereich in der Sammlung.")
        unbekannt = {entry.slot for entry in self.entries} - set(self.slots)
        if unbekannt:
            raise ValueError(f"Einsatz in nicht deklariertem Bereich: {sorted(unbekannt)}")
        return self

    def refs(self) -> tuple[str, ...]:
        """Alle Angaben, unter denen Altdaten diese Sammlung ansprechen (Kennung, Aliasse, Datum)."""
        return tuple(dict.fromkeys(x for x in (self.collection_id, *self.aliases, self.date) if x))


class Catalog(_Model):
    catalog_schema: Literal["classroom.catalog/1"] = Field(CATALOG_SCHEMA, alias="schema")
    scope: Slug
    generated: Text | None = None
    collections: tuple[Collection, ...] = ()
    items: dict[MaterialId, ContentItem] = Field(default_factory=dict)
    meta: Meta = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    @model_validator(mode="after")
    def _verweise(self) -> Catalog:
        for key, item in self.items.items():
            if key != item.material_id:
                raise ValueError(f"Katalogschlüssel {key!r} passt nicht zur Material-ID.")
        kennungen = [c.collection_id for c in self.collections]
        if len(kennungen) != len(set(kennungen)):
            raise ValueError("Doppelte Sammlungskennung im Katalog.")
        for collection in self.collections:
            for entry in collection.entries:
                if entry.material_id not in self.items:
                    raise ValueError(f"Einsatz verweist auf unbekannten Inhalt {entry.material_id!r}.")
        return self

    def collection(self, collection_id: str) -> Collection | None:
        return next((c for c in self.collections if c.collection_id == collection_id), None)

    def find_collections(self, ref: str) -> list[Collection]:
        """Sammlungen zu einer Kennung, früheren Kennung oder einem Datum, in Katalogreihenfolge.
        Ein Datum kann mehrere Stunden treffen; die Auswahl bleibt beim Aufrufer."""
        return [c for c in self.collections if ref and ref in c.refs()]

    def placements(self, material_id: str) -> list[tuple[Collection, Placement]]:
        return [(c, e) for c in self.collections for e in c.entries if e.material_id == material_id]

    def conflicts(self) -> list[tuple[Collection, Placement]]:
        """Einsätze, deren Inhaltsangaben vom Katalogeintrag abweichen (doppelt gepflegte Metadaten)."""
        return [(c, e) for c in self.collections for e in c.entries if e.overrides is not None]
