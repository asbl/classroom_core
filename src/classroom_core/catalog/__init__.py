"""Inhaltskatalog `classroom.catalog/1` — öffentlicher Einstieg (ADR 0001).

- model:          ContentItem, ContentVersion, Placement, Section, Collection, Catalog
- manifest_v1:    verlustfreie Abbildung Klassenmanifest Schema 1 <-> Katalog
- course_preview: Import des pfadbereinigten Kursraum-Exports
- reader:         CatalogReader-Schnittstelle und Webroot-Leser für den Altbestand
- release:        unveränderliche Releases, Aktivierung/Rollback und Release-Leser
"""

from .course_preview import COURSE_PREVIEW_PRODUCER, COURSE_PREVIEW_SCHEMA, from_course_preview
from .manifest_v1 import (
    conflicts_v1,
    datei_pfad,
    from_manifest_v1,
    item_fields_v1,
    material_id_v1,
    normalize_paths_for_release,
    placement_v1,
    to_manifest_v1,
    version_fields_v1,
)
from .model import (
    CATALOG_SCHEMA,
    Catalog,
    Collection,
    ContentItem,
    ContentVersion,
    FileRef,
    Placement,
    PlacementRef,
    Section,
    thaw,
)
from .reader import CatalogReader, WebrootCatalogReader, classroom_reader, webroot_reader
from .release import (
    RELEASE_SCHEMA,
    ReleaseCatalogReader,
    ReleaseConflictError,
    ReleaseError,
    ReleaseNotFoundError,
    ReleasePreconditionError,
    ReleaseStateError,
    ReleaseStore,
    ReleaseTooLargeError,
    ReleaseValidationError,
    release_reader,
)

__all__ = [
    "CATALOG_SCHEMA",
    "COURSE_PREVIEW_PRODUCER",
    "COURSE_PREVIEW_SCHEMA",
    "Catalog",
    "CatalogReader",
    "Collection",
    "ContentItem",
    "ContentVersion",
    "FileRef",
    "Placement",
    "PlacementRef",
    "RELEASE_SCHEMA",
    "ReleaseCatalogReader",
    "ReleaseConflictError",
    "ReleaseError",
    "ReleaseNotFoundError",
    "ReleasePreconditionError",
    "ReleaseStateError",
    "ReleaseStore",
    "ReleaseTooLargeError",
    "ReleaseValidationError",
    "Section",
    "WebrootCatalogReader",
    "classroom_reader",
    "conflicts_v1",
    "datei_pfad",
    "from_course_preview",
    "from_manifest_v1",
    "item_fields_v1",
    "material_id_v1",
    "normalize_paths_for_release",
    "placement_v1",
    "thaw",
    "to_manifest_v1",
    "version_fields_v1",
    "release_reader",
    "webroot_reader",
]
