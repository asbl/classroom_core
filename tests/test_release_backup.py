"""Backup/Restore des Release-Bestands einschließlich Fehler- und Manipulationsfällen."""

import fcntl
import hashlib
import json
import os
import stat
import zipfile
from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_core import instances
from classroom_core.catalog import (
    Catalog,
    ReleaseCatalogReader,
    ReleaseStore,
    from_course_preview,
    from_manifest_v1,
)
from classroom_core.config import Settings
from classroom_core.routes import register_learning_routes
from classroom_core.catalog.release import (
    ReleaseConflictError,
    ReleaseStateError,
    ReleaseValidationError,
)
from classroom_core.release_backup import BACKUP_SCHEMA, create_backup, main, restore_backup

DATA = b"backup-h5p-paket"
HREF = "h5p/kap1/a1.h5p"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _payload(data=DATA, revision="a" * 64):
    return {
        "schema": "h5p-courses.preview/1",
        "producer": "h5p-courses",
        "course": {
            "slug": "pilot",
            "title": "Pilotkurs",
            "revision": revision,
            "source_fingerprint": "b" * 64,
            "chapters": [{
                "position": 0,
                "slug": "kap1",
                "title": "Kapitel",
                "due_date": "",
                "optional": False,
                "hidden": False,
                "synced": True,
                "source": "chapters/kap1/content.mdx",
                "source_missing": False,
                "activities": [{
                    "position": 0,
                    "identifier": "a1",
                    "title": "Aufgabe",
                    "kind": "python",
                    "player": "h5p",
                    "ref": "",
                    "package": {"href": HREF, "sha256": _sha(data), "bytes": len(data)},
                }],
            }],
        },
    }


def _course_zip(path, data=DATA, revision="a" * 64):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("course-preview.json", json.dumps(_payload(data, revision)))
        archive.writestr(f"files/{HREF}", data)
    return path


def _empty_class_zip(path, scope="klasse-05"):
    catalog = Catalog(scope=scope)
    raw = {
        "schema": "classroom.release/1",
        "scope": scope,
        "catalog": json.loads(catalog.model_dump_json(by_alias=True)),
        "artifacts": {},
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("release.json", json.dumps(raw))
    return path


def _class_zip(path, data=b"pilot-pdf"):
    scope = "klasse-05"
    manifest = {
        "schema": 1,
        "klasse": scope,
        "stunden": [{
            "id": "std-pilot",
            "datum": "2027-01-01",
            "material": [{
                "name": "blatt",
                "titel": "Pilotblatt",
                "pdf": "pdf/blatt.pdf",
                "sha256": _sha(data),
            }],
        }],
    }
    catalog = from_manifest_v1(manifest, scope)
    raw = {
        "schema": "classroom.release/1",
        "scope": scope,
        "catalog": json.loads(catalog.model_dump_json(by_alias=True)),
        "artifacts": {"pdf/blatt.pdf": {"sha256": _sha(data), "bytes": len(data)}},
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("release.json", json.dumps(raw))
        archive.writestr("files/pdf/blatt.pdf", data)
    return path, manifest


def _filled_store(root, tmp_path):
    store = ReleaseStore(root)
    first = store.publish("kurse", _course_zip(tmp_path / "first.zip"), expected="-")
    second = store.publish("kurse", _course_zip(tmp_path / "second.zip", b"zweite-version", "c" * 64),
                           expected=first["release_id"])
    store.publish("klasse-05", _empty_class_zip(tmp_path / "class.zip"), expected="-")
    return store, first, second


def _tree(root):
    result = {}
    for path in root.rglob("*"):
        if path.is_file():
            relative = path.relative_to(root).as_posix()
            if not relative.endswith("/.lock"):
                result[relative] = _sha(path.read_bytes())
    return result


def _rewrite_backup(source, target, replacements, *, update_manifest=False):
    with zipfile.ZipFile(source) as original:
        infos = original.infolist()
        payloads = {info.filename: original.read(info) for info in infos if not info.is_dir()}
    if update_manifest:
        manifest = json.loads(payloads["backup.json"])
        for name, data in replacements.items():
            if name.startswith("files/"):
                relative = name[len("files/"):]
                manifest["files"][relative] = {"sha256": _sha(data), "bytes": len(data)}
        payloads["backup.json"] = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    payloads.update(replacements)
    with zipfile.ZipFile(target, "w") as changed:
        for info in infos:
            if not info.is_dir():
                changed.writestr(info, payloads[info.filename])
    return target


def test_backup_restore_roundtrip_mit_history_und_zwei_scopes(tmp_path):
    source = tmp_path / "source"
    store, first, second = _filled_store(source, tmp_path)
    backup = create_backup(source, tmp_path / "backup.zip")
    with zipfile.ZipFile(backup) as archive:
        assert "backup.json" in archive.namelist()
        assert not any(name.endswith("/.lock") for name in archive.namelist())
        manifest = json.loads(archive.read("backup.json"))
        assert manifest["schema"] == BACKUP_SCHEMA
        assert f"kurse/releases/{first['release_id']}/release.json" in manifest["files"]
        assert f"kurse/releases/{second['release_id']}/release.json" in manifest["files"]

    restored = restore_backup(backup, tmp_path / "restored")
    assert _tree(restored) == _tree(source)
    original_reader = ReleaseCatalogReader(store)
    restored_reader = ReleaseCatalogReader(ReleaseStore(restored))
    assert restored_reader.scopes() == ["klasse-05", "kurse"]
    assert restored_reader.catalog("kurse") == original_reader.catalog("kurse")
    assert restored_reader.catalog("klasse-05") == original_reader.catalog("klasse-05")
    assert ReleaseStore(restored).read_release("kurse", first["release_id"]).catalog == \
        store.read_release("kurse", first["release_id"]).catalog
    assert not list(tmp_path.glob(".release-restore-*"))


def test_restore_und_backup_ueberschreiben_keine_ziele(tmp_path):
    source = tmp_path / "source"
    _filled_store(source, tmp_path)
    backup = create_backup(source, tmp_path / "backup.zip")
    with pytest.raises(ReleaseConflictError):
        create_backup(source, backup)

    destination = tmp_path / "destination"
    destination.mkdir()
    marker = destination / "marker"
    marker.write_text("unverändert", encoding="utf-8")
    with pytest.raises(ReleaseConflictError):
        restore_backup(backup, destination)
    assert marker.read_text(encoding="utf-8") == "unverändert"


def test_restore_erkennt_veraenderte_artefaktbytes(tmp_path):
    source = tmp_path / "source"
    store, _, second = _filled_store(source, tmp_path)
    backup = create_backup(source, tmp_path / "backup.zip")
    artifact_name = f"files/kurse/releases/{second['release_id']}/files/{HREF}"
    changed = _rewrite_backup(backup, tmp_path / "changed.zip", {artifact_name: b"x" * len(b"zweite-version")})
    with pytest.raises(ReleaseValidationError, match="SHA-256 oder Bytegröße"):
        restore_backup(changed, tmp_path / "restored")
    assert not (tmp_path / "restored").exists()
    assert store.state("kurse")["current"] == second["release_id"]


def test_restore_prueft_fachlichen_bestand_nach_dem_hashcheck(tmp_path):
    source = tmp_path / "source"
    _filled_store(source, tmp_path)
    backup = create_backup(source, tmp_path / "backup.zip")
    changed = _rewrite_backup(backup, tmp_path / "bad-state.zip",
                              {"files/kurse/state.json": b"{}"}, update_manifest=True)
    with pytest.raises(ReleaseStateError):
        restore_backup(changed, tmp_path / "restored")
    assert not (tmp_path / "restored").exists()


def test_backup_bricht_bei_beschaedigter_quelle_und_lock_ab(tmp_path):
    source = tmp_path / "source"
    store, _, second = _filled_store(source, tmp_path)
    artifact = source / "kurse" / "releases" / second["release_id"] / "files" / HREF
    artifact.write_bytes(b"x" * len(b"zweite-version"))
    with pytest.raises(ReleaseStateError, match="Hash abweichend"):
        create_backup(source, tmp_path / "corrupt.zip")
    assert not (tmp_path / "corrupt.zip").exists()

    other = tmp_path / "other"
    store = ReleaseStore(other)
    store.publish("kurse", _course_zip(tmp_path / "course.zip"), expected="-")
    descriptor = os.open(other / "kurse" / ".lock", os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ReleaseConflictError, match="läuft bereits"):
            create_backup(other, tmp_path / "locked.zip")
        assert not (tmp_path / "locked.zip").exists()
    finally:
        os.close(descriptor)


def test_restore_lehnt_zip_slip_und_symlink_ab(tmp_path):
    metadata = json.dumps({"schema": BACKUP_SCHEMA, "files": {}})
    slip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip, "w") as archive:
        archive.writestr("backup.json", metadata)
        archive.writestr("files/../escape", "angriff")
    with pytest.raises(ReleaseValidationError):
        restore_backup(slip, tmp_path / "restored-slip")
    assert not (tmp_path / "escape").exists()

    symlink = tmp_path / "symlink.zip"
    with zipfile.ZipFile(symlink, "w") as archive:
        archive.writestr("backup.json", metadata)
        info = zipfile.ZipInfo("files/kurse/state.json")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "ziel")
    with pytest.raises(ReleaseValidationError, match="Symlinks"):
        restore_backup(symlink, tmp_path / "restored-symlink")
    assert not (tmp_path / "restored-symlink").exists()


def test_restore_lehnt_fremde_lock_datei_im_manifest_ab(tmp_path):
    data = b"lock"
    metadata = json.dumps({
        "schema": BACKUP_SCHEMA,
        "files": {"kurse/.lock": {"sha256": _sha(data), "bytes": len(data)}},
    })
    source = tmp_path / "lock.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("backup.json", metadata)
        archive.writestr("files/kurse/.lock", data)
    with pytest.raises(ReleaseValidationError, match="Unerwarteter Backup-Dateipfad"):
        restore_backup(source, tmp_path / "restored")
    assert not (tmp_path / "restored").exists()


def test_leerer_bestand_ist_roundtripfaehig(tmp_path):
    backup = create_backup(tmp_path / "missing", tmp_path / "empty.zip")
    restored = restore_backup(backup, tmp_path / "restored")
    assert restored.is_dir() and list(restored.iterdir()) == []


def test_kontrollierter_pilot_auf_provisionierter_testinstanz(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("OM_", "LTI_")) or key.endswith("_FILE") or key in {
                "CODE_PEPPER", "TEACHER_PASSWORD_HASH", "PUBLISH_KEY"}:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OM_PRODUCT", "classroom")
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OM_WEBROOT", str(tmp_path / "webroot"))
    monkeypatch.setenv("OM_BASE_URL", "https://classroom.example.org")
    monkeypatch.setenv("CODE_PEPPER", "test-pepper")
    monkeypatch.setenv("TEACHER_PASSWORD_HASH", "test-hash")
    monkeypatch.setenv("PUBLISH_KEY", "test-key")
    settings = Settings.from_env()
    instances.provision(settings, tmp_path / "initial", split=False)
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "initial" / "classroom"))
    settings = Settings.from_env()

    app = FastAPI()
    app.state.settings = settings
    app.state.product = "classroom"
    register_learning_routes(app)
    class_archive, expected_manifest = _class_zip(tmp_path / "class.zip")
    with TestClient(app) as client:
        response = client.put("/api/releases/kurse", content=_course_zip(tmp_path / "first.zip").read_bytes(),
                              headers={"Authorization": "Bearer test-key", "X-Release-Previous": "-"})
        assert response.status_code == 201, response.text
        first_id = response.json()["release_id"]
        class_response = client.put("/api/releases/klasse-05", content=class_archive.read_bytes(),
                                    headers={"Authorization": "Bearer test-key", "X-Release-Previous": "-"})
        assert class_response.status_code == 201, class_response.text

    backup_dir = tmp_path / "backups"
    assert main(["backup", str(backup_dir)]) == 0
    archives = list(backup_dir.glob("releases-*.zip"))
    assert len(archives) == 1
    restored_root = tmp_path / "restored" / "releases"
    assert main(["restore", str(archives[0]), str(restored_root)]) == 0
    assert _tree(restored_root) == _tree(settings.release_root)
    restored_reader = ReleaseCatalogReader(ReleaseStore(restored_root))
    assert restored_reader.manifest_v1("klasse-05") == expected_manifest
    class_record = ReleaseStore(restored_root).read_release("klasse-05")
    class_artifact = restored_root / "klasse-05" / "releases" / class_record.release_id / "files" / "pdf/blatt.pdf"
    assert class_artifact.read_bytes() == b"pilot-pdf"

    restored_settings = replace(settings, data_dir=tmp_path / "restored")
    restored_app = FastAPI()
    restored_app.state.settings = restored_settings
    restored_app.state.product = "classroom"
    register_learning_routes(restored_app)
    with TestClient(restored_app) as client:
        second = client.put("/api/releases/kurse",
                            content=_course_zip(tmp_path / "second.zip", b"zweite-version", "c" * 64).read_bytes(),
                            headers={"Authorization": "Bearer test-key", "X-Release-Previous": first_id})
        assert second.status_code == 201, second.text
    assert restored_reader.catalog("kurse") == from_course_preview(_payload(b"zweite-version", "c" * 64))


def test_restore_prueft_views_vor_bereitstellung(tmp_path):
    from contextlib import closing
    from classroom_core.db import connect
    from classroom_core.view_store import create_view

    root = tmp_path / "releases"
    release = ReleaseStore(root).publish("kurse", _course_zip(tmp_path / "pilot.zip"))
    archive = create_backup(root, tmp_path / "backup.zip")
    database = tmp_path / "classroom.sqlite3"
    target = tmp_path / "restore"
    with closing(connect(database)) as db:
        db.execute("""INSERT INTO classroom_lehrer(id, username, passwort_hash, created, rolle)
                      VALUES (1, 'test', 'x', '2026', 'admin')""")
        create_view(db, owner_id=1, name="Test", scope="kurse", kind="course", release_id="a" * 64)
        for kind in ("course", "material"):
            with pytest.raises(ReleaseStateError, match="View verweist"):
                restore_backup(archive, target, database=database)
            assert not target.exists()
            with db:
                db.execute("UPDATE classroom_views SET release_id=?, kind=?",
                           (release["release_id"], "material" if kind == "course" else "course"))
    assert main(["restore", str(archive), str(target), "--database", str(database)]) == 0


def test_vorschau_cache_prueft_metadaten_ohne_paketdateien(tmp_path):
    from classroom_core.view_releases import select_release

    root = tmp_path / "releases"
    store = ReleaseStore(root)
    release_id = store.publish("kurse", _course_zip(tmp_path / "pilot.zip"))["release_id"]
    directory = root / "kurse" / "releases" / release_id
    _, outline, _ = select_release(root, "kurse", "course", release_id)
    assert outline[0]["title"] == "Pilotkurs"
    (directory / "files" / HREF).write_bytes(b"defekt")
    assert select_release(root, "kurse", "course", release_id)[1] == outline
    with pytest.raises(ReleaseStateError):
        store.read_release("kurse", release_id)
    (directory / "release.json").write_bytes(b"{}")
    with pytest.raises(ReleaseStateError):
        select_release(root, "kurse", "course", release_id)
