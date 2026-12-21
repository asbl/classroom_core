"""Release-Auswahl für Views. Nur geprüfte Metadaten, kein Zugriff auf Dateiinhalte."""

from functools import lru_cache

from .catalog.outline import public_outline
from .catalog.release import (ReleaseStore, ReleaseNotFoundError, ReleaseValidationError,
                              ReleaseStateError, _envelope, _json_bytes)


@lru_cache(maxsize=16)
def _projection(scope, metadata):
    envelope = _envelope(_json_bytes(metadata, "release.json"), scope)
    if envelope.metadata != metadata:
        raise ReleaseStateError("Release-Metadaten sind nicht kanonisch.")
    kinds = [collection.kind for collection in envelope.catalog.collections]
    kind = None
    if kinds == ["course"]:
        kind = "course"
    elif kinds and all(value == "lesson" for value in kinds):
        kind = "material"
    return kind, public_outline(envelope.catalog)


def select_release(root, scope, kind, release_id=None, *, history=False):
    """Liefert ausgewählte ID, Gliederung und optional die typgleiche Historie."""
    store = ReleaseStore(root)
    directory = store._directory(scope)
    state = store._read_state(directory, scope)
    if state is None:
        raise ReleaseNotFoundError("Für diesen Scope ist kein Release aktiv.")
    selected = state.current if release_id is None else release_id
    if selected not in state.history:
        raise ReleaseNotFoundError("Release wurde nicht gefunden.")
    actual, outline = _projection(scope, store._metadata(directory, selected))
    if actual != kind:
        raise ReleaseValidationError("Ein Material-Scope braucht ausschließlich Stunden." if kind == "material"
                                     else "Ein Kurs-Scope braucht genau einen Kurs.")
    compatible = []
    if history:
        for candidate in state.history:
            if candidate == selected or _projection(scope, store._metadata(directory, candidate))[0] == kind:
                compatible.append(candidate)
    return selected, outline, compatible
