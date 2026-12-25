"""Release-Auswahl für Views. Bildzugriff nur für die private Materialvorschau."""

import hashlib
import os
import stat
from contextlib import ExitStack
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from .catalog.outline import editable_outline, public_outline
from .view_rules import ViewRules, apply_rules
from .catalog.release import (Artifact, ReleaseRecord, ReleaseState, ReleaseStore,
                              ReleaseNotFoundError, ReleaseValidationError, ReleaseStateError,
                              parse_release_metadata)


@dataclass(frozen=True)
class ReleaseSelection:
    """Geprüfte Auswahl eines Releases mit Katalog und sicherem Artefaktzugriff."""
    store: ReleaseStore
    directory: Path
    state: ReleaseState
    release_id: str
    outline: list[dict[str, Any]]
    images: dict[str, tuple[str, Artifact]]
    record: ReleaseRecord

    @property
    def catalog(self):
        return self.record.catalog

    @property
    def artifacts(self):
        return self.record.artifacts

    def read_artifact(self, href: str) -> bytes:
        """Liest eine im Auswahlrecord enthaltene Datei mit Hash- und Symlinkprüfung."""
        try:
            artifact = self.record.artifacts[href]
        except (KeyError, TypeError):
            raise ReleaseNotFoundError("Datei wurde nicht gefunden.") from None
        return read_artifact(self.directory, self.release_id, href, artifact)


@lru_cache(maxsize=16)
def _projection(scope, metadata, preview=False, learning=False):
    record = parse_release_metadata(metadata, scope)
    kinds = [collection.kind for collection in record.catalog.collections]
    kind = None
    if kinds == ["course"]:
        kind = "course"
    elif kinds and all(value == "lesson" for value in kinds):
        kind = "material"
    if kind != "material":
        return kind, public_outline(record.catalog), {}, record

    images = {}

    def thumbnail(version):
        for file in version.files:
            if file.role != "thumb" or not file.href.lower().endswith((".jpg", ".jpeg")):
                continue
            artifact = record.artifacts[file.href]
            if artifact.bytes > 1024 * 1024:
                continue
            token = hashlib.sha256(f"{record.release_id}/{file.href}".encode()).hexdigest()
            images[token] = file.href, artifact
            return token
        return None

    outline = editable_outline(record.catalog, thumbnail if preview else None, learning=learning)
    return kind, outline, images, record


def select_release_details(root, scope, kind, release_id=None, *, preview=False, learning=False) -> ReleaseSelection:
    """Wählt ein Release und liefert seine geprüfte Projektion als öffentliches Objekt."""
    store = ReleaseStore(root)
    directory = store.directory(scope)
    state = store.read_state(scope, directory=directory)
    if state is None:
        raise ReleaseNotFoundError("Für diesen Scope ist kein Release aktiv.")
    selected = state.current if release_id is None else release_id
    if selected not in state.history:
        raise ReleaseNotFoundError("Release wurde nicht gefunden.")
    actual, outline, images, record = _projection(
        scope, store.read_metadata(scope, selected, directory=directory), preview, learning)
    if actual != kind:
        raise ReleaseValidationError("Ein Material-Scope braucht ausschließlich Stunden." if kind == "material"
                                     else "Ein Kurs-Scope braucht genau einen Kurs.")
    return ReleaseSelection(store, directory, state, selected, outline, images, record)


def _selection(root, scope, kind, release_id, preview, learning=False):
    """Kompatibilitätsadapter für externe Aufrufer der früheren Tuple-API."""
    selected = select_release_details(root, scope, kind, release_id, preview=preview, learning=learning)
    return (selected.store, selected.directory, selected.state, selected.release_id,
            selected.outline, selected.images, selected.record)


def select_release(root, scope, kind, release_id=None, *, history=False, preview=False, rules=None):
    """Liefert ausgewählte ID, Gliederung und optional die typgleiche Historie."""
    selected = select_release_details(root, scope, kind, release_id, preview=preview)
    compatible = []
    if history:
        for candidate in selected.state.history:
            if candidate == selected.release_id or _projection(
                    scope, selected.store.read_metadata(
                        scope, candidate, directory=selected.directory))[0] == kind:
                compatible.append(candidate)
    outline = selected.outline
    if kind == "material":
        outline = apply_rules(outline, rules or ViewRules())
    return selected.release_id, outline, compatible


def editor_outline(root, scope, release_id):
    """Private Auswahlbasis für den Editor, ohne Dateipfade oder versteckte Einträge."""
    selected = select_release_details(root, scope, "material", release_id, preview=True)
    return selected.release_id, selected.outline


def preview_image(root, scope, release_id, token):
    """Nur das ausgewählte, sichtbare JPEG lesen. Kein Dateipfad stammt aus der Anfrage."""
    selected = select_release_details(root, scope, "material", release_id, preview=True)
    if token not in selected.images:
        raise ReleaseNotFoundError("Bild nicht gefunden.")
    href, artifact = selected.images[token]
    return read_jpeg(selected.directory, selected.release_id, href, artifact)


def read_jpeg(directory, selected, href, artifact):
    data = read_artifact(directory, selected, href, artifact)
    if not data.startswith(b"\xff\xd8\xff") or not data.endswith(b"\xff\xd9"):
        raise ReleaseStateError("Vorschaubild ungültig.")
    return data


def read_artifact(directory, selected, href, artifact):
    """Liest ausschließlich aufgelöste Release-Dateien ohne Symlinks und prüft den Inhalt."""
    parts = PurePosixPath(href).parts
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent = None
        for part in (directory, "releases", selected, "files", *parts[:-1]):
            parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            stack.callback(os.close, parent)
        fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size != artifact.bytes:
                raise ReleaseStateError("Datei nicht lesbar.")
            data = source.read(artifact.bytes + 1)
    if hashlib.sha256(data).hexdigest() != artifact.sha256:
        raise ReleaseStateError("Datei ungültig.")
    return data


__all__ = [
    "ReleaseSelection", "editor_outline", "preview_image", "read_artifact", "read_jpeg",
    "select_release", "select_release_details",
]
