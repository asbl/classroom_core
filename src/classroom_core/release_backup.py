"""Backup und Restore des Release-Bestands, getrennt von der SQLite-Sicherung.

Aufruf:
  python -m classroom_core.release_backup backup ZIELVERZEICHNIS
  python -m classroom_core.release_backup restore ARCHIV.ZIP NEUES_ZIEL

Backups sind je Scope konsistent und enthalten die vollständige History. Restore
akzeptiert ausschließlich ein neues Ziel und Überschreibt keinen Bestand.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

from .catalog.release import (
    RELEASE_ID_RE,
    SCOPE_RE,
    Artifact,
    ReleaseConflictError,
    ReleaseError,
    ReleaseStateError,
    ReleaseStore,
    ReleaseValidationError,
    _artifact,
    _href,
    _json_bytes,
    _zip_bytes,
    _zip_name,
)
from .config import Settings
from .instances import check_instance, readonly
from .view_releases import select_release

LOG = logging.getLogger(__name__)
BACKUP_SCHEMA = "classroom.release-backup/1"
MAX_BACKUP_METADATA = 16 * 1024 * 1024
MAX_BACKUP_MEMBERS = 100_000
_CHUNK = 1024 * 1024


def _scope_names(root: Path) -> list[str]:
    if not root.exists():
        return []
    if not root.is_dir():
        raise ReleaseStateError("Release-Wurzel ist kein Verzeichnis.")
    names = []
    for path in root.iterdir():
        if path.is_symlink():
            raise ReleaseStateError("Release-Scope ist ein Symlink.")
        if not SCOPE_RE.fullmatch(path.name) or not path.is_dir():
            raise ReleaseStateError(f"Unerwarteter Eintrag im Release-Bestand: {path.name}")
        names.append(path.name)
    return sorted(names)


def _regular_files(root: Path, scope: str) -> set[str]:
    result: set[str] = set()
    for path in (root / scope).rglob("*"):
        if path.is_symlink():
            raise ReleaseStateError("Release-Bestand enthält einen Symlink.")
        relative = path.relative_to(root).as_posix()
        if path.is_file():
            if relative != f"{scope}/.lock":
                result.add(relative)
        elif not path.is_dir():
            raise ReleaseStateError("Release-Bestand enthält einen speziellen Dateieintrag.")
    return result


def _scope_snapshot(store: ReleaseStore, root: Path, scope: str) -> dict[str, Artifact]:
    """Erwartete Dateien und Hashes nach vollständiger fachlicher Prüfung eines Scopes."""
    state_path = root / scope / "state.json"
    if not state_path.exists():
        expected: dict[str, Artifact] = {}
    else:
        state = store.state(scope)
        raw_state = state_path.read_bytes()
        expected = {
            f"{scope}/state.json": Artifact(hashlib.sha256(raw_state).hexdigest(), len(raw_state))
        }
        for release_id in state["history"]:
            record = store.read_release(scope, release_id)
            if record is None:
                raise ReleaseStateError("Ein Release aus der History fehlt.")
            base = f"{scope}/releases/{release_id}"
            expected[f"{base}/release.json"] = Artifact(release_id, len(record.metadata))
            for href, artifact in record.artifacts.items():
                expected[f"{base}/files/{href}"] = artifact
    actual = _regular_files(root, scope)
    if actual != set(expected):
        missing = sorted(set(expected) - actual)
        extra = sorted(actual - set(expected))
        raise ReleaseStateError(f"Release-Dateien passen nicht zum Status (fehlend={missing}, extra={extra})")
    return expected


def _validate_tree(root: Path) -> None:
    store = ReleaseStore(root)
    for scope in _scope_names(root):
        _scope_snapshot(store, root, scope)


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    return info


def _write_entry(archive: zipfile.ZipFile, source: Path, relative: str, expected: Artifact) -> None:
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as input_file, archive.open(_zip_info(f"files/{relative}"), "w") as output:
        while chunk := input_file.read(_CHUNK):
            size += len(chunk)
            digest.update(chunk)
            output.write(chunk)
    actual = Artifact(digest.hexdigest(), size)
    if actual != expected:
        raise ReleaseStateError(f"Datei änderte sich während des Backups: {relative}")


def create_backup(root: str | Path, target: str | Path) -> Path:
    """Schreibt ein vollständiges, je Scope konsistentes Backup in eine neue ZIP-Datei."""
    root = Path(root).resolve()
    target = Path(target)
    if os.path.lexists(target):
        raise ReleaseConflictError("Backup-Ziel existiert bereits.")
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".release-backup-", dir=target.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    linked = False
    try:
        store = ReleaseStore(root)
        scopes = _scope_names(root)
        manifest: dict[str, Any] = {"schema": BACKUP_SCHEMA, "files": {}}
        with zipfile.ZipFile(temporary, "w") as archive:
            for scope in scopes:
                with store._locked(scope):
                    expected = _scope_snapshot(store, root, scope)
                    for relative, artifact in sorted(expected.items()):
                        _write_entry(archive, root / relative, relative, artifact)
                        manifest["files"][relative] = {
                            "sha256": artifact.sha256,
                            "bytes": artifact.bytes,
                        }
            if _scope_names(root) != scopes:
                raise ReleaseConflictError("Der Release-Bestand wurde während des Backups erweitert.")
            metadata = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":"), allow_nan=False).encode("utf-8")
            if len(metadata) > MAX_BACKUP_METADATA:
                raise ReleaseValidationError("Backup-Metadaten sind zu groß.")
            archive.writestr(_zip_info("backup.json"), metadata)
        try:
            os.link(temporary, target)
        except FileExistsError as error:
            raise ReleaseConflictError("Backup-Ziel existiert bereits.") from error
        linked = True
        return target
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            LOG.warning("Temporäres Backup konnte nicht entfernt werden.", exc_info=True)
        if not linked and os.path.lexists(target):
            # Das Ziel wird erst nach vollständigem ZIP atomar per Hardlink angelegt.
            LOG.error("Backup-Ziel nach abgebrochenem Lauf vorhanden: %s", target)


def _backup_relative(value: Any) -> str:
    relative = _href(value, "Backup-Dateipfad")
    parts = PurePosixPath(relative).parts
    scope = parts[0]
    if not SCOPE_RE.fullmatch(scope):
        raise ReleaseValidationError("Backup-Dateipfad hat einen ungültigen Scope.")
    if relative == f"{scope}/state.json":
        return relative
    if len(parts) >= 4 and parts[1] == "releases" and RELEASE_ID_RE.fullmatch(parts[2]):
        if len(parts) == 4 and parts[3] == "release.json":
            return relative
        if len(parts) >= 5 and parts[3] == "files":
            href = PurePosixPath(*parts[4:]).as_posix()
            if _href(href, "Artefaktpfad") == href:
                return relative
    raise ReleaseValidationError(f"Unerwarteter Backup-Dateipfad: {relative}")


def _read_manifest(archive: zipfile.ZipFile) -> tuple[dict[str, Artifact], dict[str, zipfile.ZipInfo]]:
    infos = archive.infolist()
    if len(infos) > MAX_BACKUP_MEMBERS:
        raise ReleaseValidationError("Zu viele Einträge im Backup-ZIP.")
    members: dict[str, zipfile.ZipInfo] = {}
    metadata: list[str] = []
    for info in infos:
        name = _zip_name(info.orig_filename)
        if name in members:
            raise ReleaseValidationError(f"Doppelter ZIP-Pfad: {name}")
        if stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 0x1:
            raise ReleaseValidationError("Symlinks und verschlüsselte ZIP-Einträge sind unzulässig.")
        if info.is_dir():
            continue
        members[name] = info
        if name == "backup.json":
            metadata.append(name)
        elif not name.startswith("files/"):
            raise ReleaseValidationError(f"Unerwarteter ZIP-Pfad: {name}")
    if metadata != ["backup.json"]:
        raise ReleaseValidationError("Genau eine backup.json wird erwartet.")
    raw = _json_bytes(_zip_bytes(archive, members["backup.json"], MAX_BACKUP_METADATA, "backup.json"),
                      "backup.json")
    if not isinstance(raw, dict) or set(raw) != {"schema", "files"} or raw["schema"] != BACKUP_SCHEMA:
        raise ReleaseValidationError("Backup-Schema ist ungültig.")
    raw_files = raw["files"]
    if not isinstance(raw_files, dict):
        raise ReleaseValidationError("Backup-Dateiliste ist ungültig.")
    expected: dict[str, Artifact] = {}
    for name, value in raw_files.items():
        relative = _backup_relative(name)
        if relative != name:
            raise ReleaseValidationError("Backup-Dateipfad ist nicht kanonisch.")
        expected[relative] = _artifact(value, f"Backup-Datei {relative}")
    actual = {name[len("files/"):] for name in members if name.startswith("files/")}
    if actual != set(expected):
        raise ReleaseValidationError("ZIP-Dateien passen nicht zur Backup-Metadatei.")
    return expected, members


def _extract(archive: zipfile.ZipFile, info: zipfile.ZipInfo, target: Path, expected: Artifact) -> None:
    digest = hashlib.sha256()
    size = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(info) as source, target.open("xb") as output:
        while chunk := source.read(_CHUNK):
            size += len(chunk)
            if size > expected.bytes:
                raise ReleaseValidationError(f"Backup-Datei ist größer als deklariert: {target.name}")
            digest.update(chunk)
            output.write(chunk)
    if size != expected.bytes or digest.hexdigest() != expected.sha256:
        raise ReleaseValidationError(f"SHA-256 oder Bytegröße passt nicht: {target.name}")


def verify_view_references(root: Path, database: Path) -> None:
    """Prüft auch Entwürfe und historische Versionen vor der Bereitstellung."""
    try:
        with closing(readonly(database)) as db:
            rows = db.execute("SELECT DISTINCT scope, kind, release_id FROM classroom_views")
            for scope, kind, release_id in rows:
                try:
                    select_release(root, scope, kind, release_id)
                except ReleaseError as error:
                    raise ReleaseStateError("View verweist auf fehlendes oder unpassendes Release.") from error
    except sqlite3.Error as error:
        raise ReleaseStateError("Classroom-Views der Sicherung nicht lesbar.") from error


def restore_backup(source: str | Path, destination: str | Path, *, database: Path | None = None) -> Path:
    """Prüft ein Backup und stellt es atomar in ein bisher nicht vorhandenes Ziel her."""
    source = Path(source)
    destination = Path(destination)
    if os.path.lexists(destination):
        raise ReleaseConflictError("Restore-Ziel existiert bereits.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".release-restore-", dir=destination.parent))
    reserved = False
    installed = False
    try:
        with zipfile.ZipFile(source) as archive:
            expected, members = _read_manifest(archive)
            for relative, artifact in expected.items():
                _extract(archive, members[f"files/{relative}"], staging / relative, artifact)
        _validate_tree(staging)
        if database is not None:
            verify_view_references(staging, database)
        try:
            destination.mkdir(mode=0o700)
            reserved = True
        except FileExistsError as error:
            raise ReleaseConflictError("Restore-Ziel existiert bereits.") from error
        staging.rename(destination)       # ersetzt nur die eben reservierte, leere Inode
        reserved = False
        installed = True
        return destination
    except ReleaseError:
        raise
    except (ValueError, EOFError, RuntimeError, zipfile.BadZipFile) as error:
        raise ReleaseValidationError("Backup-ZIP ist ungültig oder nicht lesbar.") from error
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        if reserved and not installed:
            try:
                destination.rmdir()
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    backup = actions.add_parser("backup", help="Release-Bestand der konfigurierten Instanz sichern")
    backup.add_argument("target", type=Path, help="Zielverzeichnis für das ZIP-Archiv")
    restore = actions.add_parser("restore", help="Backup in ein neues Release-Wurzelverzeichnis wiederherstellen")
    restore.add_argument("source", type=Path)
    restore.add_argument("destination", type=Path,
                         help="neues Ziel, z. B. NEUES_DATA_DIR/releases; es darf noch nicht existieren")
    restore.add_argument("--database", type=Path, help="SQLite-Kopie zum Abgleich aller View-Verweise")
    arguments = parser.parse_args(argv)
    try:
        if arguments.action == "backup":
            settings = Settings.from_env()
            check_instance(settings)
            arguments.target.mkdir(parents=True, exist_ok=True)
            target = arguments.target / time.strftime("releases-%Y%m%dT%H%M%SZ.zip", time.gmtime())
            print(create_backup(settings.release_root, target))
        else:
            print(restore_backup(arguments.source, arguments.destination, database=arguments.database))
        return 0
    except (ReleaseError, OSError) as error:
        parser.exit(1, f"Fehler: {error}\n")


__all__ = ["BACKUP_SCHEMA", "create_backup", "restore_backup", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
