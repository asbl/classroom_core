"""Unveränderliche Releases: Format, Byteprüfung, Aktivierung, Rollback und Leser."""

import fcntl
import hashlib
import json
import os
import shutil
import stat
import warnings
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import classroom_core.catalog.release as release_module
import classroom_core.release as release_http
from classroom_core.catalog import (
    Catalog,
    from_course_preview,
    from_manifest_v1,
    normalize_paths_for_release,
    to_manifest_v1,
)
from classroom_core.config import Settings
from classroom_core.routes import register_learning_routes
from classroom_core.view_releases import select_release, select_release_details
from classroom_core.catalog.release import (
    ReleaseCatalogReader,
    ReleaseConflictError,
    ReleaseNotFoundError,
    ReleasePreconditionError,
    ReleaseStateError,
    ReleaseStore,
    ReleaseTooLargeError,
    ReleaseValidationError,
)

DATA = b"synthetisches-h5p-paket"
REVISION = "c" * 64
FINGERPRINT = "d" * 64
HREF = "h5p/kap1/a1.h5p"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _preview(data=DATA, revision=REVISION):
    return {
        "schema": "h5p-courses.preview/1",
        "producer": "h5p-courses",
        "course": {
            "slug": "oop-2026",
            "title": "OOP 2026",
            "revision": revision,
            "source_fingerprint": FINGERPRINT,
            "chapters": [{
                "position": 0,
                "slug": "kap1",
                "title": "Kapitel 1",
                "due_date": "2027-01-01",
                "optional": False,
                "hidden": False,
                "synced": True,
                "source": "chapters/kap1/content.mdx",
                "source_missing": False,
                "activities": [
                    {
                        "position": 0,
                        "identifier": "a1",
                        "title": "Erste Aufgabe",
                        "kind": "python",
                        "player": "h5p",
                        "ref": "",
                        "package": {"href": HREF, "sha256": _sha(data), "bytes": len(data)},
                    },
                    {
                        "position": 1,
                        "identifier": "app1",
                        "title": "Externe App",
                        "kind": "lernapp",
                        "player": "lernapp",
                        "ref": "lernapp:a1_plaettchenfeld",
                        "package": None,
                    },
                ],
            }],
        },
    }


def _write_zip(path, metadata_name, metadata, members=(), *, raw_metadata=None):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(metadata_name, raw_metadata if raw_metadata is not None
                         else json.dumps(metadata, ensure_ascii=False))
        for name, data in members:
            archive.writestr(name, data)
    return path


def _course_zip(path, payload=None, data=DATA, members=None):
    payload = payload or _preview(data)
    if members is None:
        members = [(f"files/{HREF}", data)]
    return _write_zip(path, "course-preview.json", payload, members)


def _lesson_zip(path, data=b"pdf-inhalt"):
    scope = "klasse-05"
    manifest = {
        "schema": 1,
        "klasse": scope,
        "stunden": [{
            "id": "std-1",
            "datum": "2027-01-01",
            "material": [{
                "name": "blatt",
                "titel": "Arbeitsblatt",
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
    _write_zip(path, "release.json", raw, [("files/pdf/blatt.pdf", data)])
    return manifest, raw


def test_course_publish_reader_idempotenz_und_rollback(tmp_path):
    store = ReleaseStore(tmp_path / "releases")
    first_payload = _preview()
    first_zip = _course_zip(tmp_path / "first.zip", first_payload)
    first = store.publish("kurse", first_zip, expected="-")
    assert first["created"] is True and first["current"] == first["release_id"]
    assert first["history"] == [first["release_id"]]

    reader = ReleaseCatalogReader(store)
    assert reader.scopes() == ["kurse"]
    expected_catalog = from_course_preview(first_payload)
    assert reader.catalog("kurse") == expected_catalog
    # Die Release-Kanonisierung sortiert Objektschlüssel; JSON-Werte bleiben gleich.
    assert json.loads(reader.catalog("kurse").model_dump_json(by_alias=True)) == json.loads(
        expected_catalog.model_dump_json(by_alias=True))
    assert reader.manifest_v1("kurse") is None
    release_dir = tmp_path / "releases" / "kurse" / "releases" / first["release_id"]
    inode = (release_dir / "release.json").stat().st_ino

    again = store.publish("kurse", first_zip, expected=first["release_id"])
    assert again["created"] is False and again["history"] == first["history"]
    assert (release_dir / "release.json").stat().st_ino == inode

    second_payload = _preview(b"zweites-paket", revision="e" * 64)
    second = store.publish("kurse", _course_zip(tmp_path / "second.zip", second_payload, b"zweites-paket"),
                           expected=first["release_id"])
    assert second["created"] is True and second["history"] == [first["release_id"], second["release_id"]]
    assert reader.catalog("kurse") == from_course_preview(second_payload)

    rolled = store.rollback("kurse")
    assert rolled["current"] == first["release_id"]
    assert reader.catalog("kurse") == from_course_preview(first_payload)
    assert store.read_release("kurse", second["release_id"]).catalog == from_course_preview(second_payload)
    assert store.rollback("kurse", second["release_id"])["current"] == second["release_id"]
    assert reader.catalog("kurse") == from_course_preview(second_payload)


def test_canonical_release_json_und_schema1_leser(tmp_path):
    store = ReleaseStore(tmp_path / "releases")
    manifest, raw = _lesson_zip(tmp_path / "lesson.zip")
    published = store.publish("klasse-05", tmp_path / "lesson.zip", expected="-")
    reader = ReleaseCatalogReader(store)
    assert reader.catalog("klasse-05").scope == "klasse-05"
    assert reader.manifest_v1("klasse-05") == manifest

    copy = reader.manifest_v1("klasse-05")
    copy["stunden"].clear()
    assert reader.manifest_v1("klasse-05") == manifest

    reordered = {
        "artifacts": raw["artifacts"],
        "catalog": raw["catalog"],
        "scope": raw["scope"],
        "schema": raw["schema"],
    }
    _write_zip(tmp_path / "reordered.zip", "release.json", reordered,
               [("files/pdf/blatt.pdf", b"pdf-inhalt")])
    again = store.publish("klasse-05", tmp_path / "reordered.zip", expected=published["release_id"])
    assert again["created"] is False and again["release_id"] == published["release_id"]


def test_sha256_bei_mehrdateien_nur_eindeutig(tmp_path):
    def write_archive(path, scope, pdf, thumb, hash_value=None):
        digest = hash_value or hashlib.sha256(pdf).hexdigest()
        catalog = Catalog.model_validate({
            "scope": scope,
            "items": {
                "doc:test": {
                    "material_id": "doc:test",
                    "category": "material",
                    "versions": [{
                        "version": "v1",
                        "sha256": digest,
                        "files": [
                            {"role": "pdf", "href": "pdf/test.pdf"},
                            {"role": "thumb", "href": "thumb/test.jpg"},
                        ],
                    }],
                },
            },
        })
        raw = {
            "schema": "classroom.release/1",
            "scope": scope,
            "catalog": json.loads(catalog.model_dump_json(by_alias=True)),
            "artifacts": {
                "pdf/test.pdf": {"sha256": hashlib.sha256(pdf).hexdigest(), "bytes": len(pdf)},
                "thumb/test.jpg": {"sha256": hashlib.sha256(thumb).hexdigest(), "bytes": len(thumb)},
            },
        }
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("release.json", json.dumps(raw))
            archive.writestr("files/pdf/test.pdf", pdf)
            archive.writestr("files/thumb/test.jpg", thumb)
        return path

    store = ReleaseStore(tmp_path / "releases")
    unique = write_archive(tmp_path / "unique.zip", "klasse-05", b"pdf", b"thumb")
    store.publish("klasse-05", unique, expected="-")
    assert store.read_release("klasse-05") is not None

    missing = write_archive(tmp_path / "missing.zip", "klasse-06", b"pdf", b"thumb", "0" * 64)
    with pytest.raises(ReleaseValidationError, match="eindeutige hash-passende Datei"):
        store.publish("klasse-06", missing, expected="-")
    ambiguous = write_archive(tmp_path / "ambiguous.zip", "klasse-07", b"gleich", b"gleich")
    with pytest.raises(ReleaseValidationError, match="eindeutige hash-passende Datei"):
        store.publish("klasse-07", ambiguous, expected="-")


def test_legacy_app_prueft_html_revision_statt_erzeuger_hash(tmp_path):
    def write_app(path, scope, revision_data, artifact_data, semantics=None):
        revision = hashlib.sha256(revision_data).hexdigest()[:16]
        manifest = {
            "schema": 1,
            "klasse": scope,
            "stunden": [{
                "id": "std-app",
                "uebungen": [{
                    "set": "s1",
                    "url": f"/{scope}/apps/m5_mal.html?set=s1",
                    "app": "m5_mal.html",
                    "v": revision,
                    "sha256": "cd" * 32,
                }],
            }],
        }
        catalog = normalize_paths_for_release(from_manifest_v1(manifest, scope))
        assert to_manifest_v1(catalog) == manifest
        item = next(iter(catalog.items.values()))
        version = item.versions[0]
        artifact = {"sha256": hashlib.sha256(artifact_data).hexdigest(), "bytes": len(artifact_data)}
        catalog_raw = json.loads(catalog.model_dump_json(by_alias=True))
        if semantics is not None:
            catalog_raw["legacy_v1"]["source_paths"][item.material_id][version.version]["artifact_hash"] = semantics
        raw = {
            "schema": "classroom.release/1",
            "scope": scope,
            "catalog": catalog_raw,
            "artifacts": {version.entry: artifact},
        }
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("release.json", json.dumps(raw))
            archive.writestr(f"files/{version.entry}", artifact_data)
        return path, manifest

    store = ReleaseStore(tmp_path / "releases")
    valid, manifest = write_app(tmp_path / "app.zip", "klasse-05", b"app-v1", b"app-v1")
    store.publish("klasse-05", valid, expected="-")
    assert ReleaseCatalogReader(store).manifest_v1("klasse-05") == manifest

    manipulated, _ = write_app(tmp_path / "manipulated.zip", "klasse-06", b"app-v1", b"manipuliert")
    with pytest.raises(ReleaseValidationError, match="App-Revision passt nicht zum Artefakt"):
        store.publish("klasse-06", manipulated, expected="-")

    invalid, _ = write_app(tmp_path / "invalid-semantics.zip", "klasse-07", b"app-v1", b"app-v1", [])
    with pytest.raises(ReleaseValidationError, match="Unbekannte Hash-Semantik"):
        store.publish("klasse-07", invalid, expected="-")


def test_hash_und_bytegroesse_aktivieren_nichts(tmp_path):
    store = ReleaseStore(tmp_path / "releases")
    for index, field in enumerate(("sha256", "bytes")):
        payload = _preview()
        package = payload["course"]["chapters"][0]["activities"][0]["package"]
        package[field] = "0" * 64 if field == "sha256" else package[field] + 1
        archive = _course_zip(tmp_path / f"invalid-{index}.zip", payload)
        with pytest.raises(ReleaseValidationError, match="SHA-256 oder Bytegröße"):
            store.publish("kurse", archive, expected="-")
        assert store.state("kurse") == {"scope": "kurse", "current": None, "history": []}
        assert not (tmp_path / "releases" / "kurse" / "state.json").exists()


@pytest.mark.parametrize("members", [
    [],
    [("files/h5p/kap1/a1.h5p", DATA), ("files/extra.bin", b"extra")],
    [("files/h5p/kap1/a1.h5p", DATA), ("../escape", b"escape")],
    [("files/h5p/kap1/a1.h5p", DATA), ("/tmp/escape", b"escape")],
    [("files/h5p/kap1/a1.h5p", DATA), ("files\\escape", b"escape")],
])
def test_zip_artefaktmenge_und_pfade(tmp_path, members):
    store = ReleaseStore(tmp_path / "releases")
    archive = _course_zip(tmp_path / "invalid.zip", members=members)
    with pytest.raises(ReleaseValidationError):
        store.publish("kurse", archive, expected="-")
    assert store.state("kurse")["current"] is None
    assert not (tmp_path / "escape").exists()


def test_zip_symlink_doppelte_pfade_und_metadateien(tmp_path):
    store = ReleaseStore(tmp_path / "releases")
    payload = _preview()
    symlink_zip = tmp_path / "symlink.zip"
    with zipfile.ZipFile(symlink_zip, "w") as archive:
        archive.writestr("course-preview.json", json.dumps(payload))
        info = zipfile.ZipInfo(f"files/{HREF}")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "ziel")
    with pytest.raises(ReleaseValidationError, match="Symlinks"):
        store.publish("kurse", symlink_zip, expected="-")

    duplicate_zip = tmp_path / "duplicate.zip"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        _write_zip(duplicate_zip, "course-preview.json", payload,
                   [(f"files/{HREF}", DATA), (f"files/{HREF}", DATA)])
    with pytest.raises(ReleaseValidationError, match="Doppelter ZIP-Pfad"):
        store.publish("kurse", duplicate_zip, expected="-")

    _write_zip(tmp_path / "two-metadata.zip", "course-preview.json", payload)
    with zipfile.ZipFile(tmp_path / "two-metadata.zip", "a") as archive:
        archive.writestr("release.json", "{}")
    with pytest.raises(ReleaseValidationError, match="Genau eine"):
        store.publish("kurse", tmp_path / "two-metadata.zip", expected="-")
    assert store.state("kurse")["current"] is None


def test_doppelte_json_schluessel_werden_abgelehnt(tmp_path):
    _, raw = _lesson_zip(tmp_path / "lesson.zip")
    text = json.dumps(raw)
    replaced = text.replace('"scope": "klasse-05"', '"scope": "klasse-05", "scope": "klasse-05"', 1)
    assert replaced != text
    _write_zip(tmp_path / "duplicate-json.zip", "release.json", raw,
               [("files/pdf/blatt.pdf", b"pdf-inhalt")], raw_metadata=replaced)
    with pytest.raises(ReleaseValidationError, match="kein gültiges JSON"):
        ReleaseStore(tmp_path / "releases").publish("klasse-05", tmp_path / "duplicate-json.zip", expected="-")


def test_scope_und_releases_symlinks_verlassen_den_bestand_nicht(tmp_path):
    archive = _course_zip(tmp_path / "course.zip")
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    (root / "kurse").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ReleaseStateError, match="Scope ist ein Symlink"):
        ReleaseStore(root).publish("kurse", archive, expected="-")
    assert list(outside.iterdir()) == []

    root2 = tmp_path / "root2"
    (root2 / "kurse").mkdir(parents=True)
    outside2 = tmp_path / "outside2"
    outside2.mkdir()
    (root2 / "kurse" / "releases").symlink_to(outside2, target_is_directory=True)
    with pytest.raises(ReleaseStateError, match="Release-Verzeichnis ist ein Symlink"):
        ReleaseStore(root2).publish("kurse", archive, expected="-")
    assert list(outside2.iterdir()) == []


def test_beschaedigter_bestand_wird_nicht_gelesen(tmp_path):
    store = ReleaseStore(tmp_path / "releases")
    published = store.publish("kurse", _course_zip(tmp_path / "course.zip"), expected="-")
    artifact = (tmp_path / "releases" / "kurse" / "releases" / published["release_id"]
                / "files" / HREF)
    artifact.write_bytes(b"x" * len(DATA))
    with pytest.raises(ReleaseStateError, match="Hash abweichend"):
        store.read_release("kurse")
    assert ReleaseCatalogReader(store).catalog("kurse") is None

    state = tmp_path / "releases" / "kurse" / "state.json"
    state.write_text("{}", encoding="utf-8")
    with pytest.raises(ReleaseStateError, match="beschädigt"):
        store.state("kurse")


def test_precondition_lock_und_rollback_grenzen(tmp_path):
    store = ReleaseStore(tmp_path / "releases")
    with pytest.raises(ReleaseNotFoundError):
        store.rollback("kurse")
    first = store.publish("kurse", _course_zip(tmp_path / "first.zip"), expected="-")
    with pytest.raises(ReleasePreconditionError):
        store.publish("kurse", _course_zip(tmp_path / "second.zip", _preview(b"zweit", "e" * 64), b"zweit"),
                      expected="-")
    with pytest.raises(ReleaseConflictError, match="keinen früheren"):
        store.rollback("kurse")
    with pytest.raises(ReleaseNotFoundError):
        store.rollback("kurse", "0" * 64)
    assert store.state("kurse")["current"] == first["release_id"]

    lock = os.open(tmp_path / "releases" / "kurse" / ".lock", os.O_RDWR)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ReleaseConflictError, match="läuft bereits"):
            store.rollback("kurse")
    finally:
        os.close(lock)


def test_upload_und_metadatenlimits(tmp_path, monkeypatch):
    archive = _course_zip(tmp_path / "course.zip")
    monkeypatch.setattr(release_module, "MAX_BODY", 10)
    with pytest.raises(ReleaseTooLargeError, match="ZIP ist zu groß"):
        ReleaseStore(tmp_path / "releases").publish("kurse", archive, expected="-")

    monkeypatch.setattr(release_module, "MAX_BODY", 256 * 1024 * 1024)
    store = ReleaseStore(tmp_path / "other")
    store.publish("kurse", archive, expected="-")
    monkeypatch.setattr(release_module, "MAX_METADATA", 10)
    with pytest.raises(ReleaseStateError):
        store.state("kurse")


def test_kanonische_metadaten_haben_eigenes_limit(tmp_path, monkeypatch):
    payload = _preview()
    archive = _course_zip(tmp_path / "course.zip", payload)
    store = ReleaseStore(tmp_path / "normal")
    published = store.publish("kurse", archive, expected="-")
    metadata = (tmp_path / "normal" / "kurse" / "releases" / published["release_id"] / "release.json")
    raw_size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    assert metadata.stat().st_size > raw_size

    monkeypatch.setattr(release_module, "MAX_METADATA", raw_size)
    limited = ReleaseStore(tmp_path / "limited")
    with pytest.raises(ReleaseTooLargeError, match="Kanonische Release-Metadaten"):
        limited.publish("kurse", archive, expected="-")
    assert limited.state("kurse")["current"] is None


def test_release_ohne_artefakte_bleibt_lesbar(tmp_path):
    catalog = Catalog(scope="klasse-05")
    raw = {
        "schema": "classroom.release/1",
        "scope": "klasse-05",
        "catalog": json.loads(catalog.model_dump_json(by_alias=True)),
        "artifacts": {},
    }
    archive = tmp_path / "empty.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("release.json", json.dumps(raw))
    store = ReleaseStore(tmp_path / "releases")
    published = store.publish("klasse-05", archive, expected="-")
    assert store.read_release("klasse-05").catalog == catalog
    assert ReleaseCatalogReader(store).manifest_v1("klasse-05") == {"schema": 1, "stunden": []}
    assert published["current"] == published["release_id"]


def test_fehlende_artefakte_werden_weiterhin_abgelehnt(tmp_path):
    store = ReleaseStore(tmp_path / "releases")
    published = store.publish("kurse", _course_zip(tmp_path / "course.zip"), expected="-")
    release_dir = tmp_path / "releases" / "kurse" / "releases" / published["release_id"]
    shutil.rmtree(release_dir / "files")
    with pytest.raises(ReleaseStateError, match="Release-Artefakte fehlen"):
        store.read_release("kurse")


# --- HTTP-Schicht -------------------------------------------------------------------------

AUTH = {"Authorization": "Bearer test-key"}


def _http_app(tmp_path, product="classroom", *, defer_settings=False):
    settings = Settings(
        base_url="https://classroom.example.org",
        data_dir=tmp_path / "data",
        webroot=str(tmp_path / "webroot"),
        code_pepper="pepper",
        teacher_password_hash="hash",
        publish_key="test-key",
        lti_state_key=b"",
        lti_tool_key_pem="",
        lti_tool_kid="test",
        lti_salt_current="",
        product=product,
    )
    app = FastAPI()
    app.state.product = product
    if not defer_settings:
        app.state.settings = settings
    register_learning_routes(app)
    app.state.settings = settings
    return app, settings


def _publish(client, archive, previous="-", method="PUT", scope="kurse"):
    return client.request(method, f"/api/releases/{scope}", content=archive.read_bytes(),
                          headers={**AUTH, "X-Release-Previous": previous})


@pytest.mark.parametrize("product", ["legacy", "material", "courses"])
def test_release_routen_nur_fuer_classroom(tmp_path, product):
    app, _ = _http_app(tmp_path, product)
    with TestClient(app) as client:
        assert client.post("/api/releases/kurse", content=b"").status_code == 404
        assert client.post("/api/releases/kurse/rollback", json={}).status_code == 404


def test_http_route_mit_product_state_und_spaeterem_settings(tmp_path):
    app, _ = _http_app(tmp_path, defer_settings=True)
    with TestClient(app) as client:
        assert _publish(client, _course_zip(tmp_path / "course.zip")).status_code == 201


def test_http_auth_scope_und_precondition(tmp_path):
    app, _ = _http_app(tmp_path)
    archive = _course_zip(tmp_path / "course.zip")
    with TestClient(app) as client:
        assert client.put("/api/releases/kurse", content=archive.read_bytes()).status_code == 401
        assert client.put("/api/releases/kurse", content=archive.read_bytes(),
                          headers={"Authorization": "Bearer falsch"}).status_code == 401
        assert client.put("/api/releases/kurse", content=archive.read_bytes(),
                          headers=AUTH).status_code == 428
        assert _publish(client, archive, previous="ungueltig").status_code == 428
        assert _publish(client, archive, scope="bad%20scope").status_code == 400
        assert client.put("/api/releases/kurse", content=b"",
                          headers={**AUTH, "X-Release-Previous": "-"}).status_code == 400


def test_http_publish_idempotenz_precondition_und_rollback(tmp_path):
    app, settings = _http_app(tmp_path)
    first_zip = _course_zip(tmp_path / "first.zip")
    with TestClient(app) as client:
        first_response = _publish(client, first_zip)
        assert first_response.status_code == 201
        first = first_response.json()
        assert first["created"] is True and first["current"] == first["release_id"]
        assert str(tmp_path) not in first_response.text

        again = _publish(client, first_zip, previous=first["release_id"], method="POST")
        assert again.status_code == 200 and again.json()["created"] is False
        assert _publish(client, first_zip, previous="-").status_code == 412

        second_zip = _course_zip(tmp_path / "second.zip", _preview(b"zweit", "e" * 64), b"zweit")
        second_response = _publish(client, second_zip, previous=first["release_id"])
        assert second_response.status_code == 201
        second = second_response.json()
        assert second["history"] == [first["release_id"], second["release_id"]]

        rolled = client.post("/api/releases/kurse/rollback", json={}, headers=AUTH)
        assert rolled.status_code == 200 and rolled.json()["current"] == first["release_id"]
        explicit = client.post("/api/releases/kurse/rollback", json={"release_id": second["release_id"]},
                               headers=AUTH)
        assert explicit.status_code == 200 and explicit.json()["current"] == second["release_id"]
        assert client.post("/api/releases/kurse/rollback", json={"release_id": "0" * 64},
                           headers=AUTH).status_code == 404

    reader = ReleaseCatalogReader(ReleaseStore(settings.release_root))
    assert reader.catalog("kurse") == from_course_preview(_preview(b"zweit", "e" * 64))
    assert list(settings.data_dir.glob(".release-upload-*")) == []


def test_http_invalid_upload_und_rollback_body_ändern_nichts(tmp_path):
    app, settings = _http_app(tmp_path)
    first_zip = _course_zip(tmp_path / "first.zip")
    with TestClient(app) as client:
        first = _publish(client, first_zip).json()
        invalid_payload = _preview(b"zweit", "e" * 64)
        package = invalid_payload["course"]["chapters"][0]["activities"][0]["package"]
        package["sha256"] = "0" * 64
        invalid_zip = _course_zip(tmp_path / "invalid.zip", invalid_payload, b"zweit")
        assert _publish(client, invalid_zip, previous=first["release_id"]).status_code == 400
        assert ReleaseStore(settings.release_root).state("kurse")["current"] == first["release_id"]

        url = "/api/releases/kurse/rollback"
        assert client.post(url, content=b"{", headers=AUTH).status_code == 400
        assert client.post(url, json={"anders": True}, headers=AUTH).status_code == 400
        assert client.post(url, json={"release_id": None}, headers=AUTH).status_code == 400
        assert client.post(url, json={"release_id": "0" * 64}, headers=AUTH).status_code == 404
        assert ReleaseStore(settings.release_root).state("kurse")["current"] == first["release_id"]


def test_http_limits_und_fehler_ohne_serverpfade(tmp_path, monkeypatch):
    app, settings = _http_app(tmp_path)
    archive = _course_zip(tmp_path / "course.zip")
    monkeypatch.setattr(release_http, "MAX_BODY", 10)
    with TestClient(app) as client:
        response = _publish(client, archive)
        assert response.status_code == 413
        monkeypatch.setattr(release_http, "MAX_BODY", 256 * 1024 * 1024)
        assert _publish(client, archive).status_code == 201

        monkeypatch.setattr(release_http, "MAX_ROLLBACK_BODY", 2)
        assert client.post("/api/releases/kurse/rollback", json={"release_id": "0" * 64},
                           headers=AUTH).status_code == 413
        monkeypatch.setattr(release_http, "MAX_ROLLBACK_BODY", 4096)

    state = settings.release_root / "kurse" / "state.json"
    state.write_text("{}", encoding="utf-8")
    with TestClient(app) as client:
        response = client.post("/api/releases/kurse/rollback", json={}, headers=AUTH)
        assert response.status_code == 500
        assert response.json() == {"detail": "Release-Bestand ist nicht lesbar."}
        assert str(tmp_path) not in response.text


def test_vorschaubilder_pro_einsatz_und_historische_releases(tmp_path):
    scope = "klasse-05"
    manifest = {"schema": 1, "klasse": scope, "stunden": [{
        "datum": "2026-12-01", "uebungen": [
            {"set": str(i), "url": f"/klasse-05/apps/m5_mal.html?set={i}",
             "app": "m5_mal.html", "thumb": thumb}
            for i, thumb in enumerate(("a.jpg", "/klasse-05/b.jpg?v=2", "a.jpg", "https://example.org/c.jpg"))
        ],
    }]}
    catalog = normalize_paths_for_release(from_manifest_v1(manifest, scope))
    assert normalize_paths_for_release(catalog) == catalog
    assert to_manifest_v1(catalog) == manifest
    raw = json.loads(catalog.model_dump_json(by_alias=True))
    store = ReleaseStore(tmp_path / "store")

    def archive(*bilder):
        names = ["klasse-05/apps/m5_mal.html", *bilder]
        meta = {"schema": "classroom.release/1", "scope": scope, "catalog": raw,
                "artifacts": {name: {"sha256": _sha(DATA), "bytes": len(DATA)} for name in names}}
        return _write_zip(tmp_path / "release.zip", "release.json", meta,
                          [(f"files/{name}", DATA) for name in names])

    with pytest.raises(ReleaseValidationError, match="fehlend=.*b.jpg"):
        store.publish(scope, archive("klasse-05/a.jpg"), expected="-")
    with pytest.raises(ReleaseValidationError, match="extra=.*c.jpg"):
        store.publish(scope, archive("klasse-05/a.jpg", "klasse-05/b.jpg", "klasse-05/c.jpg"), expected="-")
    current = store.publish(scope, archive("klasse-05/a.jpg", "klasse-05/b.jpg"), expected="-")
    assert ReleaseCatalogReader(store).manifest_v1(scope) == manifest
    del raw["legacy_v1"]["exercise_thumbnails"]
    store.publish(scope, archive(), expected=current["release_id"])
    assert ReleaseCatalogReader(store).manifest_v1(scope) == manifest


@pytest.mark.parametrize("selection", ["klasse-05,klasse-05", "kurse", "klasse-05,", "*", "klasse-5"])
def test_ungueltige_katalogauswahl(monkeypatch, selection):
    for key in ("CODE_PEPPER", "TEACHER_PASSWORD_HASH", "PUBLISH_KEY"):
        monkeypatch.setenv(key, "test")
    monkeypatch.setenv("OM_PRODUCT", "classroom")
    monkeypatch.setenv("OM_CATALOG_RELEASE_CLASSES", selection)
    with pytest.raises(RuntimeError, match="OM_CATALOG_RELEASE_CLASSES"):
        Settings.from_env()


def test_lernstand_bei_quellenwechsel_und_rollback(tmp_path):
    from contextlib import closing
    from dataclasses import replace
    import bcrypt
    from classroom_core import db, klasse, stats
    from classroom_core.catalog import classroom_reader
    from classroom_core.codes import create_code
    from classroom_core.lti import register_lti

    app, settings = _http_app(tmp_path)
    register_lti(app)
    settings = replace(settings, teacher_password_hash=bcrypt.hashpw(b"test", bcrypt.gensalt(4)).decode())
    app.state.settings = settings
    scope = "klasse-05"
    folder = tmp_path / "webroot" / scope
    folder.mkdir(parents=True)
    store = ReleaseStore(settings.release_root)

    def publish(data, expected):
        revision = _sha(data)[:16]
        manifest = {"schema": 1, "klasse": scope, "stunden": [{
            "datum": "2026-12-01", "id": "neu", "id_alt": ["alt"], "titel": "Brüche",
            "material": [{"name": "bogen", "titel": "Selbsttest", "kind": "worksheet", "pdf": "ab.pdf",
                          "diagnose": [{"nr": "1", "text": "Teilen"}]},
                         {"name": "antwort", "kind": "loesung", "pdf": "loesung.pdf", "zu": "bogen"}],
            "uebungen": [{"set": "eins", "titel": "Nr. 1 Teilen", "v": revision,
                          "url": "/klasse-05/apps/a.html?set=eins&stunde=neu"}],
        }]}
        catalog = normalize_paths_for_release(from_manifest_v1(manifest, scope))
        files = {"klasse-05/ab.pdf": b"ab", "klasse-05/loesung.pdf": b"loesung", "klasse-05/apps/a.html": data}
        raw = {"schema": "classroom.release/1", "scope": scope,
               "catalog": json.loads(catalog.model_dump_json(by_alias=True)),
               "artifacts": {k: {"sha256": _sha(v), "bytes": len(v)} for k, v in files.items()}}
        archive = _write_zip(tmp_path / "stand.zip", "release.json", raw,
                             [(f"files/{k}", v) for k, v in files.items()])
        return store.publish(scope, archive, expected=expected)["release_id"], manifest

    first, source = publish(b"eins", "-")
    path = folder / "manifest.json"
    path.write_text(json.dumps(source))
    with closing(db.connect(settings.database)) as conn, TestClient(app, base_url=settings.base_url) as client:
        app.state.db = conn
        code = create_code(conn, klasse=scope, lerngruppe="Gruppe", pepper=settings.code_pepper, expires="2099-12-31")
        headers = {"X-Code": code}
        event = {"id": "task1", "v": 1, "type": "task", "ts": 1700000000, "stunde": "alt", "set": "eins",
                 "data": {"ok": True, "ms": 1000}}
        assert client.post("/api/events", headers=headers, json={"events": [event]}).json()["accepted"] == 1
        for key, value in [("done", {"om:alt:eins": {"stars": 2}}),
                           ("diagnose", {"klasse-05|alt|bogen": {"1": "ueben"}})]:
            assert client.put("/api/userstorage", headers=headers, json={"key": key, "value": value}).status_code == 200
        klasse.freigabe_speichern(conn, scope, {"2026-12-01|antwort": "gesperrt"})
        klasse.foerder_anlegen(conn, scope, "alt", {"url": "/klasse-05/apps/a.html?set=eins&stunde=alt"},
                               "Wiederholen", "", "alle")
        before = client.get("/api/whoami", headers=headers).json()
        assert before["loesungen_gesperrt"]["2026-12-01|antwort"]["modus"] == "gesperrt"
        assert "stunde=neu" in before["foerder"][0]["url"]
        assert client.post("/lehrkraft/login", json={"password": "test"}).status_code == 200
        assert client.get("/api/stats", headers=headers).json()["sets"]["om:neu:eins"]["n"] == 1

        # Bei einem Konflikt hat nur der ausgewählte Release Gültigkeit.
        path.write_text(json.dumps({"schema": 1, "stunden": []}))
        app.state.settings = replace(settings, catalog_release_classes=(scope,))
        assert client.get("/api/whoami", headers=headers).json() == before
        assert "Nr. 1 Teilen" in client.get("/lehrkraft/foerder?klasse=klasse-05&typ=TEILEN").text
        assert "Selbsttest" in client.get("/lehrkraft/api/diagnose?klasse=klasse-05").text
        change = {"key": "diagnose", "bogen": "alt|bogen", "vorher": {"1": "ueben"}, "value": {"1": "ok"}}
        assert client.patch("/api/userstorage", headers=headers, json=change).status_code == 200
        assert client.patch("/api/userstorage", headers=headers, json=change).status_code == 409
        saved = client.get("/api/userstorage", headers=headers).json()["items"]
        assert saved["diagnose"]["klasse-05|neu|bogen|erst"] == {"1": "ueben"}
        assert stats.done_einsaetze(saved["done"], stats.manifest_index(source)) == {"om:neu:eins": {"stars": 2}}
        reader = classroom_reader(app.state.settings, required=True)
        assert reader.manifest_v1(scope) == source
        second, _ = publish(b"zwei", first)
        assert reader.manifest_v1(scope) == source
        assert client.get("/api/stats", headers=headers).json()["sets"] == {}
        assert client.post("/api/events", headers=headers, json={"events": [dict(event, id="task2")]}).status_code == 200
        assert client.get("/api/stats", headers=headers).json()["sets"]["om:neu:eins"]["v"] == _sha(b"zwei")[:16]
        assert store.state(scope)["current"] == second
        store.rollback(scope, first)
        assert client.get("/api/stats", headers=headers).json()["sets"]["om:neu:eins"]["v"] == _sha(b"eins")[:16]
        assert client.get("/api/userstorage", headers=headers).json()["items"] == saved
        (settings.release_root / scope / "state.json").unlink()
        for endpoint in ("/api/whoami", "/api/stats", "/lehrkraft/api/klasse?klasse=klasse-05"):
            assert client.get(endpoint, headers=headers).status_code == 503
        assert client.patch("/api/userstorage", headers=headers, json=change).status_code == 503
        assert client.post("/api/events", headers=headers, json={"events": [dict(event, id="task3")]}).status_code == 503
        assert conn.execute("SELECT COUNT(*) FROM events WHERE type='task'").fetchone()[0] == 2
        assert client.get("/api/userstorage", headers=headers).json()["items"] == saved


def test_versionskarte_ignoriert_mehrdeutige_altangaben(tmp_path):
    from classroom_core.events import versionskarte
    _, settings = _http_app(tmp_path)
    folder = tmp_path / "webroot" / "klasse-05"
    folder.mkdir(parents=True)
    stunden = [{"datum": "2026-12-01", "id": name, "id_alt": ["frueher"],
                "uebungen": [{"set": "eins", "url": "/klasse-05/apps/a.html", "v": name}]}
               for name in ("erste", "zweite")]
    (folder / "manifest.json").write_text(json.dumps({"schema": 1, "stunden": stunden}))
    assert versionskarte(settings, "klasse-05") == {("erste", "eins"): "erste", ("zweite", "eins"): "zweite"}


def test_release_auswahl_und_historie_teilen_einen_scope_snapshot(tmp_path, monkeypatch):
    store = ReleaseStore(tmp_path / "releases")
    _lesson_zip(tmp_path / "first.zip", b"eins")
    _lesson_zip(tmp_path / "second.zip", b"zwei")
    first = store.publish("klasse-05", tmp_path / "first.zip", expected="-")
    second = store.publish("klasse-05", tmp_path / "second.zip", expected=first["release_id"])
    original = ReleaseStore._directory
    calls = []

    def only_once(self, scope, *, create=False):
        calls.append(scope)
        if len(calls) > 1:
            raise ReleaseStateError("Scope wurde während der Auswahl erneut aufgelöst")
        return original(self, scope, create=create)

    monkeypatch.setattr(ReleaseStore, "_directory", only_once)
    selection = select_release_details(store.root, "klasse-05", "material")
    assert selection.release_id == second["release_id"]
    assert selection.record.scope == "klasse-05"
    with pytest.raises(ReleaseNotFoundError):
        selection.read_artifact("fehlt.pdf")
    assert calls == ["klasse-05"]
    calls.clear()
    selected, _, history = select_release(store.root, "klasse-05", "material", history=True)
    assert selected == second["release_id"]
    assert history == [first["release_id"], second["release_id"]]
    assert calls == ["klasse-05"]
