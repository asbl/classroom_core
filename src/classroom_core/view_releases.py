"""Release-Auswahl für Views. Bildzugriff nur für die private Materialvorschau."""

import hashlib
import os
import stat
from contextlib import ExitStack
from functools import lru_cache
from pathlib import PurePosixPath

from .catalog.outline import _outline, public_outline
from .view_rules import ViewRules, apply_rules
from .catalog.release import (ReleaseStore, ReleaseNotFoundError, ReleaseValidationError,
                              ReleaseStateError, _envelope, _json_bytes)


@lru_cache(maxsize=16)
def _projection(scope, metadata, preview=False, learning=False):
    envelope = _envelope(_json_bytes(metadata, "release.json"), scope)
    if envelope.metadata != metadata:
        raise ReleaseStateError("Release-Metadaten sind nicht kanonisch.")
    kinds = [collection.kind for collection in envelope.catalog.collections]
    kind = None
    if kinds == ["course"]:
        kind = "course"
    elif kinds and all(value == "lesson" for value in kinds):
        kind = "material"
    if kind != "material":
        return kind, public_outline(envelope.catalog), {}, envelope

    images = {}

    def thumbnail(version):
        for file in version.files:
            if file.role != "thumb" or not file.href.lower().endswith((".jpg", ".jpeg")):
                continue
            artifact = envelope.artifacts[file.href]
            if artifact.bytes > 1024 * 1024:
                continue
            token = hashlib.sha256(f"{envelope.release_id}/{file.href}".encode()).hexdigest()
            images[token] = file.href, artifact
            return token
        return None

    outline = _outline(envelope.catalog, thumbnail if preview else None, editable=True, learning=learning)
    return kind, outline, images, envelope


def _selection(root, scope, kind, release_id, preview, learning=False):
    store = ReleaseStore(root)
    directory = store._directory(scope)
    state = store._read_state(directory, scope)
    if state is None:
        raise ReleaseNotFoundError("Für diesen Scope ist kein Release aktiv.")
    selected = state.current if release_id is None else release_id
    if selected not in state.history:
        raise ReleaseNotFoundError("Release wurde nicht gefunden.")
    actual, outline, images, envelope = _projection(scope, store._metadata(directory, selected), preview, learning)
    if actual != kind:
        raise ReleaseValidationError("Ein Material-Scope braucht ausschließlich Stunden." if kind == "material"
                                     else "Ein Kurs-Scope braucht genau einen Kurs.")
    return store, directory, state, selected, outline, images, envelope


def select_release(root, scope, kind, release_id=None, *, history=False, preview=False, rules=None):
    """Liefert ausgewählte ID, Gliederung und optional die typgleiche Historie."""
    store, directory, state, selected, outline, _, _ = _selection(root, scope, kind, release_id, preview)
    compatible = []
    if history:
        for candidate in state.history:
            if candidate == selected or _projection(scope, store._metadata(directory, candidate))[0] == kind:
                compatible.append(candidate)
    if kind == "material":
        outline = apply_rules(outline, rules or ViewRules())
    return selected, outline, compatible


def editor_outline(root, scope, release_id):
    """Private Auswahlbasis für den Editor, ohne Dateipfade oder versteckte Einträge."""
    _, _, _, selected, outline, _, _ = _selection(root, scope, "material", release_id, True)
    return selected, outline


def preview_image(root, scope, release_id, token):
    """Nur das ausgewählte, sichtbare JPEG lesen. Kein Dateipfad stammt aus der Anfrage."""
    _, directory, _, selected, _, images, _ = _selection(root, scope, "material", release_id, True)
    if token not in images:
        raise ReleaseNotFoundError("Bild nicht gefunden.")
    href, artifact = images[token]
    return read_jpeg(directory, selected, href, artifact)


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
