"""Inhaltskatalog `classroom.catalog/1` — öffentlicher Einstieg (ADR 0001).

- model:       ContentItem, Placement, Collection, Catalog
- manifest_v1: verlustfreie Abbildung Klassenmanifest Schema 1 <-> Katalog
- reader:      CatalogReader-Schnittstelle und Webroot-Leser für den Altbestand
"""

from .manifest_v1 import from_manifest_v1, item_fields_v1, material_id_v1, placement_v1, to_manifest_v1
from .model import (
    CATALOG_SCHEMA,
    Catalog,
    Collection,
    ContentItem,
    FileRef,
    Placement,
    Section,
)
from .reader import CatalogReader, WebrootCatalogReader, webroot_reader

__all__ = [
    "CATALOG_SCHEMA",
    "Catalog",
    "CatalogReader",
    "Collection",
    "ContentItem",
    "FileRef",
    "Placement",
    "Section",
    "WebrootCatalogReader",
    "from_manifest_v1",
    "item_fields_v1",
    "material_id_v1",
    "placement_v1",
    "to_manifest_v1",
    "webroot_reader",
]
