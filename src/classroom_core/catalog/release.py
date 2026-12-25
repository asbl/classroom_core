"""Unveränderliche Inhalts-Releases und ihr lesender Katalogzugriff.

Ein Release ist ein ZIP mit genau einer Metadatei (``release.json`` oder
``course-preview.json``) und Artefakten unter ``files/``. Die Metadaten werden
kanonisiert; ihre SHA-256 ist zugleich die Release-ID. Der Bestand liegt unter
``<root>/<scope>/releases/<id>`` und wird über eine atomar ersetzte ``state.json``
aktiviert. Alte Release-Verzeichnisse werden nie überschrieben.
"""

from __future__ import annotations
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import zipfile
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

from pydantic import ValidationError

from ..plugin_adapters.course_import import import_course
from .manifest_v1 import exercise_thumbnails, from_manifest_v1, normalize_paths_for_release, to_manifest_v1
from .schema_v1 import pruefe_manifest_v1
from .model import Catalog, thaw

LOG = logging.getLogger(__name__)
RELEASE_SCHEMA = "classroom.release/1"
SCOPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
RELEASE_ID_RE = re.compile(r"^[a-f0-9]{64}$")
SHA256_RE = RELEASE_ID_RE
MAX_BODY = 256 * 1024 * 1024
MAX_MEMBERS = 10_000
MAX_DIRECTORY = 8 * 1024 * 1024
MAX_METADATA = 4 * 1024 * 1024
MAX_ARTIFACT = 80 * 1024 * 1024
MAX_TOTAL = 1024 * 1024 * 1024
_METADATA_NAMES = {"release.json", "course-preview.json"}


class ReleaseError(ValueError):
    """Ein erwarteter Release-Fehler mit HTTP-Status."""
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class ReleaseValidationError(ReleaseError):
    pass


class ReleasePreconditionError(ReleaseError):
    def __init__(self, message: str):
        super().__init__(message, 412)


class ReleaseConflictError(ReleaseError):
    def __init__(self, message: str):
        super().__init__(message, 409)


class ReleaseNotFoundError(ReleaseError):
    def __init__(self, message: str):
        super().__init__(message, 404)


class ReleaseTooLargeError(ReleaseError):
    def __init__(self, message: str):
        super().__init__(message, 413)


class ReleaseStateError(ReleaseError):
    def __init__(self, message: str):
        super().__init__(message, 500)


@dataclass(frozen=True)
class Artifact:
    sha256: str
    bytes: int


@dataclass(frozen=True)
class ReleaseState:
    scope: str
    current: str
    history: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {"scope": self.scope, "current": self.current, "history": list(self.history)}


@dataclass(frozen=True)
class _Envelope:
    release_id: str
    metadata: bytes
    catalog: Catalog
    artifacts: dict[str, Artifact]
    raw: dict[str, Any]


@dataclass(frozen=True)
class ReleaseRecord:
    release_id: str
    scope: str
    catalog: Catalog
    metadata: bytes
    raw: dict[str, Any]
    artifacts: dict[str, Artifact]


def _scope(value: Any) -> str:
    if not isinstance(value, str) or not SCOPE_RE.fullmatch(value):
        raise ReleaseValidationError("Scope fehlt oder ist ungültig.")
    return value


def _release_id(value: Any) -> str:
    if not isinstance(value, str) or not RELEASE_ID_RE.fullmatch(value):
        raise ReleaseValidationError("Release-ID ist ungültig.")
    return value


def _href(value: Any, name: str = "Artefaktpfad") -> str:
    if not isinstance(value, str) or not value:
        raise ReleaseValidationError(f"{name} fehlt.")
    if (value.startswith(("/", "\\")) or "\\" in value or "\x00" in value
            or "://" in value or unquote(value) != value or re.match(r"^[A-Za-z]:", value)):
        raise ReleaseValidationError(f"{name} muss ein relativer, unkodierter Pfad sein.")
    path = PurePosixPath(value)
    if (path.is_absolute() or path.as_posix() in ("", ".")
            or any(part in ("", ".", "..") for part in path.parts)):
        raise ReleaseValidationError(f"{name} enthält unzulässige Pfadteile.")
    return path.as_posix()


def _object(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise ReleaseValidationError(f"{name} ist kein JSON-Objekt.")
    return value


def _fields(value: Mapping[str, Any], expected: set[str], name: str) -> None:
    if set(value) != expected:
        raise ReleaseValidationError(f"{name} hat fehlende oder unbekannte Felder.")


def _constant(value: str) -> None:
    raise ValueError(f"Ungültige JSON-Zahl {value}")


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Doppelter JSON-Schlüssel: {key}")
        result[key] = value
    return result


def _json_bytes(value: Any, name: str) -> Any:
    try:
        return json.loads(value.decode("utf-8"), parse_constant=_constant,
                          object_pairs_hook=_json_object)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise ReleaseValidationError(f"{name} ist kein gültiges JSON.") from error


def _zip_bytes(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int, name: str) -> bytes:
    chunks: list[bytes] = []
    size = 0
    with zf.open(info) as source:
        while chunk := source.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise ReleaseTooLargeError(f"{name} ist zu groß.")
            chunks.append(chunk)
    return b"".join(chunks)


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as error:
        raise ReleaseValidationError("Release-Metadaten sind nicht serialisierbar.") from error


def _artifact(value: Any, name: str) -> Artifact:
    raw = _object(value, name)
    _fields(raw, {"sha256", "bytes"}, name)
    digest = raw["sha256"]
    size = raw["bytes"]
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        raise ReleaseValidationError(f"{name}.sha256 ist ungültig.")
    if type(size) is not int or not 0 <= size <= MAX_ARTIFACT:
        raise ReleaseValidationError(f"{name}.bytes ist ungültig oder zu groß.")
    return Artifact(digest, size)


def _catalog_json(catalog: Catalog) -> dict[str, Any]:
    return json.loads(catalog.model_dump_json(by_alias=True))


def _hash_semantics(catalog: Catalog, material_id: str, version_id: str) -> str:
    legacy = thaw(catalog.legacy_v1) if catalog.legacy_v1 else {}
    source_paths = legacy.get("source_paths", {})
    if not isinstance(source_paths, dict):
        raise ReleaseValidationError("Ungültige Quellpfade im Katalog.")
    if not source_paths:
        return "sha256"
    item = source_paths.get(material_id, {})
    source = item.get(version_id, {}) if isinstance(item, dict) else None
    if not isinstance(source, dict):
        raise ReleaseValidationError("Ungültige Quellpfade im Katalog.")
    semantics = source.get("artifact_hash", "sha256")
    if not isinstance(semantics, str) or semantics not in {"sha256", "revision-prefix"}:
        raise ReleaseValidationError("Unbekannte Hash-Semantik im Katalog.")
    return semantics


def _envelope(raw: Any, scope: str) -> _Envelope:
    scope = _scope(scope)
    obj = _object(raw, "Release")
    _fields(obj, {"schema", "scope", "catalog", "artifacts"}, "Release")
    if obj["schema"] != RELEASE_SCHEMA or obj["scope"] != scope:
        raise ReleaseValidationError("Release-Schema oder Scope passt nicht.")
    try:
        catalog = Catalog.model_validate(obj["catalog"])
    except ValidationError as error:
        raise ReleaseValidationError(f"Katalog ist ungültig: {error.errors()[0]['msg']}") from error
    if catalog.scope != scope:
        raise ReleaseValidationError("Katalog und Release haben verschiedene Scopes.")
    raw_artifacts = _object(obj["artifacts"], "Release.artifacts")
    artifacts: dict[str, Artifact] = {}
    for name, value in raw_artifacts.items():
        href = _href(name, "Artefaktpfad")
        if href != name or href in artifacts:
            raise ReleaseValidationError("Artefaktpfade sind nicht eindeutig kanonisch.")
        artifacts[href] = _artifact(value, f"Artefakt {href}")

    required: set[str] = set()
    for item in catalog.items.values():
        for version in item.versions:
            for file in version.files:
                href = _href(file.href, "Dateiverweis")
                if href != file.href:
                    raise ReleaseValidationError("Dateiverweise müssen kanonisch sein.")
                required.add(href)
            if version.entry is not None:
                href = _href(version.entry, "Player-Startdatei")
                if href != version.entry:
                    raise ReleaseValidationError("Player-Startdateien müssen kanonisch sein.")
                required.add(href)
            semantics = _hash_semantics(catalog, item.material_id, version.version)
            if semantics == "revision-prefix":
                revision = version.revision
                if (version.entry is None or not isinstance(revision, str)
                        or not re.fullmatch(r"[a-f0-9]{8,64}", revision)):
                    raise ReleaseValidationError("App-Revision ist nicht als Hash-Präfix verwendbar.")
                primary = _href(version.entry, "Startdatei")
                if primary not in artifacts or not artifacts[primary].sha256.startswith(revision):
                    raise ReleaseValidationError("App-Revision passt nicht zum Artefakt.")
            elif version.sha256 is not None:
                if version.entry is not None:
                    primary = _href(version.entry, "Startdatei")
                    if primary not in artifacts or artifacts[primary].sha256 != version.sha256:
                        raise ReleaseValidationError("ContentVersion.sha256 passt nicht zum Artefakt.")
                else:
                    matches = [file.href for file in version.files
                               if file.href in artifacts
                               and artifacts[file.href].sha256 == version.sha256]
                    if len(matches) != 1:
                        raise ReleaseValidationError("sha256 ohne eindeutige hash-passende Datei.")
    if catalog.legacy_v1 and "exercise_thumbnails" in catalog.legacy_v1:
        if catalog.legacy_v1["exercise_thumbnails"] is not True:
            raise ReleaseValidationError("Ungültige Kennzeichnung der Übungsvorschaubilder.")
        try:
            thumbnails = exercise_thumbnails(catalog)
        except ValueError as error:
            raise ReleaseValidationError("Ungültiges Übungsvorschaubild.") from error
        for path in thumbnails:
            if _href(path, "Übungsvorschaubild") != path:
                raise ReleaseValidationError("Übungsvorschaubilder müssen kanonische Pfade haben.")
            required.add(path)
    if set(artifacts) != required:
        missing = sorted(required - set(artifacts))
        extra = sorted(set(artifacts) - required)
        raise ReleaseValidationError(f"Artefakte passen nicht zum Katalog (fehlend={missing}, extra={extra}).")
    normalized = {
        "schema": RELEASE_SCHEMA,
        "scope": scope,
        "catalog": _catalog_json(catalog),
        "artifacts": {href: {"sha256": artifact.sha256, "bytes": artifact.bytes}
                      for href, artifact in sorted(artifacts.items())},
    }
    metadata = _canonical(normalized)
    return _Envelope(hashlib.sha256(metadata).hexdigest(), metadata, catalog, artifacts, normalized)


def parse_release_metadata(metadata: bytes, scope: str) -> ReleaseRecord:
    """Öffentlicher Lesezugriff auf kanonische Release-Metadaten ohne Artefaktprüfung."""
    envelope = _envelope(_json_bytes(metadata, "release.json"), scope)
    if envelope.metadata != metadata:
        raise ReleaseStateError("Release-Metadaten sind nicht kanonisch.")
    return ReleaseRecord(envelope.release_id, scope, envelope.catalog, envelope.metadata,
                         envelope.raw, envelope.artifacts)


def _from_preview(raw: Any, scope: str) -> _Envelope:
    try:
        imported = import_course(raw, scope)
    except (ValueError, ValidationError) as error:
        raise ReleaseValidationError(f"Kursvorschau ist ungültig: {error}") from error
    artifacts: dict[str, Artifact] = {}
    for imported_artifact in imported.artifacts:
        href = _href(imported_artifact.href, "Paketpfad")
        artifact = _artifact({
            "sha256": imported_artifact.sha256,
            "bytes": imported_artifact.bytes,
        }, f"Paket {href}")
        if href in artifacts and artifacts[href] != artifact:
            raise ReleaseValidationError(f"Paketpfad {href} ist mehrdeutig.")
        artifacts[href] = artifact
    return _envelope({"schema": RELEASE_SCHEMA, "scope": scope,
                      "catalog": _catalog_json(imported.catalog), "artifacts": {
                          href: {"sha256": artifact.sha256, "bytes": artifact.bytes}
                          for href, artifact in artifacts.items()
                      }}, scope)


def _zip_name(value: str) -> str:
    if not isinstance(value, str) or not value or value.startswith(("/", "\\")):
        raise ReleaseValidationError("Ungültiger ZIP-Pfad.")
    name = value.rstrip("/")
    if not name or "\\" in name or "\x00" in name or "://" in name:
        raise ReleaseValidationError("Ungültiger ZIP-Pfad.")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ReleaseValidationError("Ungültiger ZIP-Pfad.")
    return name


def _members(archive: Path, zf: zipfile.ZipFile) -> tuple[dict[str, zipfile.ZipInfo], str]:
    with archive.open("rb") as source:
        end = zipfile._EndRecData(source)
        if (end is None or end[zipfile._ECD_SIZE] > MAX_DIRECTORY
                or end[zipfile._ECD_ENTRIES_TOTAL] > MAX_MEMBERS):
            raise ReleaseValidationError("ZIP-Inhaltsverzeichnis ist ungültig oder zu groß.")
    infos = zf.infolist()
    if len(infos) > MAX_MEMBERS:
        raise ReleaseTooLargeError("Zu viele ZIP-Einträge.")
    members: dict[str, zipfile.ZipInfo] = {}
    metadata: list[str] = []
    seen: set[str] = set()
    declared_total = 0
    for info in infos:
        name = _zip_name(info.orig_filename)
        if name in seen:
            raise ReleaseValidationError(f"Doppelter ZIP-Pfad: {name}")
        seen.add(name)
        if stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 0x1:
            raise ReleaseValidationError("Symlinks und verschlüsselte ZIP-Einträge sind unzulässig.")
        if info.is_dir():
            if name == "files" or name.startswith("files/"):
                continue
            raise ReleaseValidationError(f"Unerwartetes ZIP-Verzeichnis: {name}")
        if info.file_size < 0:
            raise ReleaseValidationError("Ungültige Dateigröße im ZIP.")
        if name in _METADATA_NAMES:
            if info.file_size > MAX_METADATA:
                raise ReleaseTooLargeError("Release-Metadaten sind zu groß.")
            metadata.append(name)
        elif not name.startswith("files/") or len(name.split("/")) < 2:
            raise ReleaseValidationError(f"Unerwarteter ZIP-Pfad: {name}")
        else:
            if info.file_size > MAX_ARTIFACT:
                raise ReleaseTooLargeError(f"Artefakt ist zu groß: {name}")
            declared_total += info.file_size
            if declared_total > MAX_TOTAL:
                raise ReleaseTooLargeError("Release-Artefakte sind zusammen zu groß.")
        members[name] = info
    if len(metadata) != 1:
        raise ReleaseValidationError("Genau eine Release-Metadatei wird erwartet.")
    for name in members:
        for parent in PurePosixPath(name).parents:
            if parent.as_posix() in members:
                raise ReleaseValidationError("Datei und Verzeichnis kollidieren im ZIP.")
    return members, metadata[0]


def _prepare(archive: Path, scope: str, staging: Path) -> _Envelope:
    try:
        if archive.stat().st_size > MAX_BODY:
            raise ReleaseTooLargeError("Release-ZIP ist zu groß.")
        with zipfile.ZipFile(archive) as zf:
            members, metadata_name = _members(archive, zf)
            metadata_info = members[metadata_name]
            raw = _json_bytes(_zip_bytes(zf, metadata_info, MAX_METADATA, metadata_name), metadata_name)
            envelope = (_from_preview(raw, scope) if metadata_name == "course-preview.json"
                        else _envelope(raw, scope))
            if len(envelope.metadata) > MAX_METADATA:
                raise ReleaseTooLargeError("Kanonische Release-Metadaten sind zu groß.")
            expected = {f"files/{href}" for href in envelope.artifacts}
            actual = set(members) - {metadata_name}
            if actual != expected:
                raise ReleaseValidationError("ZIP-Artefakte passen nicht zu den Release-Metadaten.")
            (staging / "release.json").write_bytes(envelope.metadata)
            total = 0
            for href, artifact in envelope.artifacts.items():
                info = members[f"files/{href}"]
                target = staging / "files" / href
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                size = 0
                with zf.open(info) as source, target.open("xb") as output:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > artifact.bytes or size > MAX_ARTIFACT:
                            raise ReleaseTooLargeError(f"Artefakt ist zu groß: {href}")
                        digest.update(chunk)
                        output.write(chunk)
                total += size
                if total > MAX_TOTAL:
                    raise ReleaseTooLargeError("Release-Artefakte sind zusammen zu groß.")
                if size != artifact.bytes or digest.hexdigest() != artifact.sha256:
                    raise ReleaseValidationError(f"SHA-256 oder Bytegröße passt nicht: {href}")
            return envelope
    except ReleaseError:
        raise
    except (OSError, ValueError, EOFError, RuntimeError, zipfile.BadZipFile) as error:
        raise ReleaseValidationError("Release-ZIP ist ungültig.") from error


def _state_from_json(raw: Any, scope: str) -> ReleaseState:
    try:
        obj = _object(raw, "Release-Status")
        _fields(obj, {"scope", "current", "history"}, "Release-Status")
        if obj["scope"] != scope:
            raise ValueError("Scope")
        current = _release_id(obj["current"])
        history_raw = obj["history"]
        if not isinstance(history_raw, list):
            raise ValueError("History")
        history = tuple(_release_id(value) for value in history_raw)
        if len(set(history)) != len(history) or current not in history:
            raise ValueError("History")
        return ReleaseState(scope, current, history)
    except (ReleaseError, ValueError, TypeError) as error:
        raise ReleaseStateError("Release-Status ist beschädigt.") from error


class ReleaseStore:
    """Dateibasierter, atomar aktivierter Bestand unveränderlicher Releases."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _directory(self, scope: str, *, create: bool = False) -> Path:
        scope = _scope(scope)
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
        root = self.root.resolve()
        directory = self.root / scope
        if directory.is_symlink():
            raise ReleaseStateError("Release-Scope ist ein Symlink.")
        if directory.exists() and not directory.is_dir():
            raise ReleaseStateError("Release-Scope ist kein Verzeichnis.")
        if create:
            directory.mkdir(parents=True, exist_ok=True)
        if not directory.resolve().is_relative_to(root):
            raise ReleaseStateError("Release-Scope verlässt den Release-Bestand.")
        return directory

    @staticmethod
    def _releases_directory(directory: Path, *, create: bool = False) -> Path:
        releases = directory / "releases"
        if releases.is_symlink():
            raise ReleaseStateError("Release-Verzeichnis ist ein Symlink.")
        if releases.exists() and not releases.is_dir():
            raise ReleaseStateError("Release-Verzeichnis ist kein Verzeichnis.")
        if create:
            releases.mkdir(exist_ok=True)
        if releases.resolve() != directory.resolve() / "releases":
            raise ReleaseStateError("Release-Verzeichnis verlässt den Scope.")
        return releases

    @contextmanager
    def _locked(self, scope: str):
        directory = self._directory(scope, create=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(directory / ".lock", flags, 0o600)
        except OSError as error:
            raise ReleaseStateError("Release-Sperre ist nicht sicher öffnbar.") from error
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ReleaseStateError("Release-Sperre ist keine reguläre Datei.")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ReleaseConflictError("Für diesen Scope läuft bereits eine Release-Änderung.") from error
            yield directory
        finally:
            os.close(descriptor)

    def _read_state(self, directory: Path, scope: str) -> ReleaseState | None:
        path = directory / "state.json"
        if not path.exists():
            return None
        if path.is_symlink() or not path.is_file():
            raise ReleaseStateError("Release-Status ist kein regulärer Datei-Eintrag.")
        try:
            if path.stat().st_size > MAX_METADATA:
                raise ReleaseStateError("Release-Status ist zu groß.")
            raw = _json_bytes(path.read_bytes(), "state.json")
        except ReleaseError as error:
            raise ReleaseStateError("Release-Status ist unlesbar.") from error
        except OSError as error:
            raise ReleaseStateError("Release-Status ist unlesbar.") from error
        state = _state_from_json(raw, scope)
        releases = self._releases_directory(directory)
        for release_id in state.history:
            release_dir = releases / release_id
            if release_dir.is_symlink() or not release_dir.is_dir():
                raise ReleaseStateError("Ein Release aus der History fehlt.")
        return state

    def _write_state(self, directory: Path, state: ReleaseState) -> None:
        payload = _canonical(state.as_dict()) + b"\n"
        if len(payload) > MAX_METADATA:
            raise ReleaseStateError("Release-Status ist zu groß.")
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(mode="wb", dir=directory, prefix=".state-", delete=False) as output:
                temporary = Path(output.name)
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, directory / "state.json")
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def directory(self, scope: str) -> Path:
        """Geprüfter Scope-Pfad für öffentliche Lesezugriffe."""
        return self._directory(scope)

    def read_state(self, scope: str, *, directory: Path | None = None) -> ReleaseState | None:
        """Aktuellen Status lesen; ``directory`` hält zusammengehörige Lesezugriffe auf einem Snapshot."""
        if directory is None:
            directory = self._directory(scope)
        return self._read_state(directory, scope)

    def read_metadata(self, scope: str, release_id: str, *, directory: Path | None = None) -> bytes:
        """Kanonische Metadaten lesen, optional aus dem zuvor geprüften Scope-Verzeichnis."""
        if directory is None:
            directory = self._directory(scope)
        return self._metadata(directory, release_id)

    def state(self, scope: str) -> dict[str, Any]:
        directory = self._directory(scope)
        state = self._read_state(directory, scope)
        return state.as_dict() if state else {"scope": scope, "current": None, "history": []}

    def publish(self, scope: str, archive: str | Path, expected: str | None = None) -> dict[str, Any]:
        scope = _scope(scope)
        if expected is not None and expected != "-":
            _release_id(expected)
        with self._locked(scope) as directory:
            previous = self._read_state(directory, scope)
            current = previous.current if previous else "-"
            if expected is not None and expected != current:
                raise ReleasePreconditionError("Der aktive Release-Stand wurde inzwischen geändert.")
            staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=directory))
            created = False
            release_id: str | None = None
            try:
                envelope = _prepare(Path(archive), scope, staging)
                release_id = envelope.release_id
                releases = self._releases_directory(directory, create=True)
                target = releases / release_id
                if target.is_symlink():
                    raise ReleaseStateError("Release-Ziel ist ein Symlink.")
                if os.path.lexists(target):
                    if not target.is_dir():
                        raise ReleaseStateError("Release-Ziel ist kein Verzeichnis.")
                    existing = self._load_release(directory, scope, release_id)
                    if existing.metadata != envelope.metadata:
                        raise ReleaseConflictError("Die Release-ID ist bereits mit anderem Inhalt belegt.")
                else:
                    staging.rename(target)
                    created = True
                history = list(previous.history if previous else ())
                if release_id not in history:
                    history.append(release_id)
                state = ReleaseState(scope, release_id, tuple(history))
                try:
                    self._write_state(directory, state)
                except BaseException:
                    if created and (previous is None or release_id not in previous.history):
                        shutil.rmtree(target, ignore_errors=True)
                    raise
                return {**state.as_dict(), "release_id": release_id, "created": created}
            finally:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)

    def rollback(self, scope: str, release_id: str | None = None) -> dict[str, Any]:
        scope = _scope(scope)
        with self._locked(scope) as directory:
            state = self._read_state(directory, scope)
            if state is None:
                raise ReleaseNotFoundError("Für diesen Scope existiert kein Release.")
            if release_id is None:
                position = state.history.index(state.current)
                if position == 0:
                    raise ReleaseConflictError("Es gibt keinen früheren Release für einen Rollback.")
                target_id = state.history[position - 1]
            else:
                target_id = _release_id(release_id)
                if target_id not in state.history:
                    raise ReleaseNotFoundError("Der gewünschte Release ist nicht in der History.")
            self._load_release(directory, scope, target_id)
            new_state = ReleaseState(scope, target_id, state.history)
            self._write_state(directory, new_state)
            return {**new_state.as_dict(), "release_id": target_id, "created": False}

    def _metadata(self, directory: Path, release_id: str) -> bytes:
        release_id = _release_id(release_id)
        releases = self._releases_directory(directory)
        release_dir = releases / release_id
        if release_dir.is_symlink():
            raise ReleaseStateError("Release-Verzeichnis ist ein Symlink.")
        if not release_dir.exists():
            raise ReleaseNotFoundError("Release wurde nicht gefunden.")
        if not release_dir.is_dir():
            raise ReleaseStateError("Release-Eintrag ist kein Verzeichnis.")
        metadata_path = release_dir / "release.json"
        if metadata_path.is_symlink() or not metadata_path.is_file():
            raise ReleaseStateError("Release-Metadaten fehlen.")
        try:
            if metadata_path.stat().st_size > MAX_METADATA:
                raise ReleaseStateError("Release-Metadaten sind zu groß.")
            metadata = metadata_path.read_bytes()
            if hashlib.sha256(metadata).hexdigest() != release_id:
                raise ReleaseStateError("Release-ID und Metadaten passen nicht zusammen.")
            return metadata
        except OSError as error:
            raise ReleaseStateError("Release-Metadaten sind nicht lesbar.") from error

    def _load_release(self, directory: Path, scope: str, release_id: str) -> ReleaseRecord:
        metadata = self._metadata(directory, release_id)
        release_dir = directory / "releases" / release_id
        try:
            raw = _json_bytes(metadata, "release.json")
            envelope = _envelope(raw, scope)
            if envelope.metadata != metadata:
                raise ReleaseStateError("Release-Metadaten sind nicht kanonisch.")
        except ReleaseStateError:
            raise
        except (OSError, ReleaseError, ValueError) as error:
            raise ReleaseStateError("Release-Metadaten sind ungültig.") from error
        self._verify_artifacts(release_dir, envelope.artifacts)
        return ReleaseRecord(release_id, scope, envelope.catalog, metadata, envelope.raw, envelope.artifacts)

    @staticmethod
    def _verify_artifacts(release_dir: Path, artifacts: dict[str, Artifact]) -> None:
        root = release_dir / "files"
        if root.is_symlink():
            raise ReleaseStateError("Release-Artefakte enthalten einen Symlink.")
        if not root.exists():
            if artifacts:
                raise ReleaseStateError("Release-Artefakte fehlen.")
            return
        if not root.is_dir():
            raise ReleaseStateError("Release-Artefakte fehlen.")
        actual: set[str] = set()
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ReleaseStateError("Release-Artefakte enthalten einen Symlink.")
            if path.is_file():
                actual.add(path.relative_to(root).as_posix())
            elif not path.is_dir():
                raise ReleaseStateError("Release-Artefakte enthalten einen speziellen Dateieintrag.")
        if actual != set(artifacts):
            raise ReleaseStateError("Release-Artefakte passen nicht zu den Metadaten.")
        for href, artifact in artifacts.items():
            path = root / href
            if not path.is_file() or path.stat().st_size != artifact.bytes:
                raise ReleaseStateError(f"Artefaktgröße abweichend: {href}")
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != artifact.sha256:
                raise ReleaseStateError(f"Artefakt-Hash abweichend: {href}")

    def read_release(self, scope: str, release_id: str | None = None) -> ReleaseRecord | None:
        scope = _scope(scope)
        directory = self._directory(scope)
        state = self._read_state(directory, scope)
        if state is None:
            return None
        selected = state.current if release_id is None else _release_id(release_id)
        if selected not in state.history:
            raise ReleaseNotFoundError("Release ist nicht in der History.")
        return self._load_release(directory, scope, selected)


@dataclass(frozen=True)
class _ReaderStand:
    key: tuple[int, ...]
    record: ReleaseRecord | None
    manifest_text: str | None

    @cached_property
    def public_class(self) -> tuple[Catalog, str] | None:
        """Nur verlustfrei importierte öffentliche Klassenpakete dürfen in die Übungsauswahl."""
        if self.record is None or self.manifest_text is None:
            return None
        record = self.record
        try:
            manifest = pruefe_manifest_v1(json.loads(self.manifest_text), record.scope, record.artifacts)
            # Die Rückprojektion alleine verliert u.a. visibility und hidden.
            imported = normalize_paths_for_release(from_manifest_v1(manifest, record.scope))
            if (imported == record.catalog
                    and all(path.startswith(record.scope + "/") for path in record.artifacts)
                    and all(imported.items[ref.placement.material_id].player in ("lernapp", "test")
                            for ref in imported.placement_refs() if ref.section.slug == "uebungen")):
                return record.catalog, self.manifest_text
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            LOG.warning("Klassenrelease %s nicht für den Katalog geeignet: %s", record.scope, error)
            return None
        LOG.warning("Klassenrelease %s weicht vom öffentlichen Importformat ab.", record.scope)
        return None


class ReleaseCatalogReader:
    """CatalogReader für den aktiven Stand des Release-Bestands."""

    def __init__(self, root: str | Path | ReleaseStore):
        self.store = root if isinstance(root, ReleaseStore) else ReleaseStore(root)
        self._cache: dict[str, _ReaderStand] = {}
        self._lock = threading.Lock()

    def scopes(self) -> list[str]:
        try:
            candidates = sorted(path for path in self.store.root.iterdir()
                                if SCOPE_RE.fullmatch(path.name) and not path.is_symlink())
        except OSError:
            return []
        result = []
        for path in candidates:
            if not (path / "state.json").is_file():
                continue
            try:
                self.store.state(path.name)
            except ReleaseError as error:
                LOG.warning("Release-Scope %s nicht lesbar: %s", path.name, error)
                continue
            result.append(path.name)
        return result

    def _stand(self, scope: str) -> _ReaderStand | None:
        try:
            directory = self.store._directory(scope)
        except (OSError, ReleaseError):
            return None
        path = directory / "state.json"
        for _ in range(3):
            try:
                info = path.stat()
            except OSError:
                return None
            key = (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
            with self._lock:
                cached = self._cache.get(scope)
            if cached is not None and cached.key == key:
                return cached
            try:
                record = self.store.read_release(scope)
                manifest_text = None
                if record is not None and not any(c.kind == "course" for c in record.catalog.collections):
                    manifest_text = json.dumps(to_manifest_v1(record.catalog), ensure_ascii=False)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
                LOG.warning("Release %s nicht lesbar: %s", scope, error)
                record, manifest_text = None, None
            try:
                current = path.stat()
            except OSError:
                return None
            current_key = (current.st_ino, current.st_mtime_ns, current.st_ctime_ns, current.st_size)
            if key != current_key:
                continue       # State wechselte während der Prüfung; niemals unter fremden Schlüssel cachen.
            stand = _ReaderStand(key, record, manifest_text)
            with self._lock:
                self._cache[scope] = stand
            return stand
        LOG.warning("Release-Status %s ändert sich fortlaufend.", scope)
        return None

    def public_class(self, scope: str) -> tuple[Catalog, str] | None:
        stand = self._stand(scope)
        return stand.public_class if stand else None

    def catalog(self, scope: str) -> Catalog | None:
        stand = self._stand(scope)
        return stand.record.catalog if stand and stand.record else None

    def manifest_v1(self, scope: str) -> dict | None:
        stand = self._stand(scope)
        return json.loads(stand.manifest_text) if stand and stand.manifest_text else None


_READERS: dict[str, ReleaseCatalogReader] = {}
_READERS_LOCK = threading.Lock()


def release_reader(root: str | Path) -> ReleaseCatalogReader:
    """Gemeinsamer Leser je Release-Wurzel, analog zu ``webroot_reader``."""
    key = str(Path(root).resolve())
    with _READERS_LOCK:
        reader = _READERS.get(key)
        if reader is None:
            reader = _READERS[key] = ReleaseCatalogReader(key)
        return reader


__all__ = [
    "Artifact", "RELEASE_SCHEMA", "ReleaseCatalogReader", "ReleaseConflictError", "ReleaseError",
    "ReleaseNotFoundError", "ReleasePreconditionError", "ReleaseRecord", "ReleaseState",
    "ReleaseStateError", "ReleaseStore", "ReleaseTooLargeError", "ReleaseValidationError",
    "parse_release_metadata", "release_reader",
]
