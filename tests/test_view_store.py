from contextlib import closing
from dataclasses import replace

import pytest

from classroom_core import db, instances
from classroom_core.config import Settings
from classroom_core.view_store import (
    ViewError,
    create_view,
    delete_view,
    get_view,
    grant_access,
    list_views,
    public_view,
    rename_view,
    set_public,
    set_view_release,
)

RELEASE_A = "a" * 64
RELEASE_B = "b" * 64


def _datenbank(tmp_path):
    database = db.connect(tmp_path / "views.db")
    database.executemany(
        "INSERT INTO classroom_lehrer(id, username, passwort_hash, created, rolle) VALUES (?,?,?,?,?)",
        [(1, "eins", "x", "2026-01-01", "admin"), (2, "zwei", "x", "2026-01-01", "lehrer")],
    )
    database.commit()
    return database


def test_view_crud_eigentuemer_und_eigene_release_auswahl(tmp_path):
    with closing(_datenbank(tmp_path)) as database:
        assert database.execute("PRAGMA user_version").fetchone() == (len(db.MIGRATIONS),)
        view = create_view(database, owner_id=1, kind="material", name="  Klasse 5  ",
                           scope="klasse-05", release_id=RELEASE_A)
        assert view.name == "Klasse 5" and view.owner_id == 1 and view.release_id == RELEASE_A
        assert list_views(database, owner_id=1, kind="material") == [view]
        assert list_views(database, owner_id=2, kind="material") == []
        assert get_view(database, view.id, owner_id=2) is None
        assert get_view(database, view.id, kind="course") is None

        with pytest.raises(ViewError, match="Berechtigung"):
            create_view(database, owner_id=2, kind="material", name="Zweite",
                        scope="klasse-05", release_id=RELEASE_B)
        grant_access(database, 1, "zwei", "material", "klasse-05", "manage")
        other = create_view(database, owner_id=2, kind="material", name="Andere Sicht",
                            scope="klasse-05", release_id=RELEASE_B)
        assert other.id != view.id and other.release_id == RELEASE_B
        with pytest.raises(ViewError, match="bereits eine View"):
            create_view(database, owner_id=1, kind="material", name="Duplikat",
                        scope="klasse-05", release_id=RELEASE_A)
        assert rename_view(database, view_id=view.id, revision=view.revision, owner_id=2, name="Fremd") is None
        renamed = rename_view(database, view_id=view.id, revision=view.revision, owner_id=1, name="Neu")
        assert renamed is not None and renamed.name == "Neu"
        updated = set_view_release(database, view_id=view.id, revision=renamed.revision, owner_id=1, release_id=RELEASE_B)
        assert updated is not None and updated.release_id == RELEASE_B
        other_updated = set_view_release(database, view_id=other.id, revision=other.revision, owner_id=2, release_id=RELEASE_A)
        assert other_updated is not None and other_updated.release_id == RELEASE_A
        assert get_view(database, view.id).release_id == RELEASE_B
        assert get_view(database, other.id).release_id == RELEASE_A
        assert set_view_release(database, view_id=view.id, revision=view.revision, owner_id=2, release_id=RELEASE_A) is None
        assert not delete_view(database, view_id=view.id, revision=view.revision, owner_id=2)
        assert not delete_view(database, view_id=view.id, revision=view.revision, owner_id=1)
        assert delete_view(database, view_id=view.id, revision=updated.revision, owner_id=1)
        assert get_view(database, view.id) is None
        assert get_view(database, other.id) is not None
        grant_access(database, 1, "zwei", "material", "klasse-05", "read")
        other = get_view(database, other.id)
        assert rename_view(database, view_id=other.id, revision=other.revision, owner_id=2, name="Test") is None
        assert not delete_view(database, view_id=other.id, revision=other.revision, owner_id=2)
        assert set_view_release(database, view_id=other.id, revision=other.revision, owner_id=2, release_id=RELEASE_B) is None


def test_view_validierung_und_cascade(tmp_path):
    with closing(_datenbank(tmp_path)) as database:
        for kwargs in (
            {"owner_id": 1, "kind": "anders", "name": "X", "scope": "klasse-05", "release_id": RELEASE_A},
            {"owner_id": 1, "kind": "material", "name": "", "scope": "klasse-05", "release_id": RELEASE_A},
            {"owner_id": 1, "kind": "material", "name": "X", "scope": "../klasse-05", "release_id": RELEASE_A},
            {"owner_id": 1, "kind": "material", "name": "X", "scope": "klasse-05", "release_id": "kurz"},
            {"owner_id": 99, "kind": "material", "name": "X", "scope": "klasse-05", "release_id": RELEASE_A},
        ):
            with pytest.raises(ViewError):
                create_view(database, **kwargs)
        view = create_view(database, owner_id=1, kind="course", name="Kurs",
                           scope="kurs-oop", release_id=RELEASE_A)
        database.execute("DELETE FROM classroom_lehrer WHERE id=1")
        database.commit()
        assert get_view(database, view.id) is None
        assert not database.execute("PRAGMA foreign_key_check").fetchall()


def test_view_split_gehoert_zur_classroom(tmp_path, monkeypatch):
    monkeypatch.setenv("OM_PRODUCT", "classroom")
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CODE_PEPPER", "test-pepper")
    monkeypatch.setenv("TEACHER_PASSWORD_HASH", "test-hash")
    monkeypatch.setenv("PUBLISH_KEY", "test-key")
    legacy = replace(Settings.from_env(), product="legacy")
    with closing(db.connect(legacy.database)) as database:
        database.execute("INSERT INTO classroom_lehrer(id, username, passwort_hash, created, rolle)"
                         " VALUES (1, 'eins', 'x', '2026-01-01', 'lehrer')")
        database.execute("INSERT INTO classroom_lehrer(id, username, passwort_hash, created, rolle)"
                         " VALUES (2, 'admin', 'x', '2026-01-01', 'admin')")
        database.commit()
        grant_access(database, 2, "eins", "material", "klasse-05", "manage")
        create_view(database, owner_id=1, kind="material", name="Klasse", scope="klasse-05",
                    release_id=RELEASE_A)
    ziel = tmp_path / "export"
    instances.provision(legacy, ziel, split=True)
    for product in instances.PRODUCTS:
        with closing(instances.readonly(ziel / product / f"{product}.sqlite3")) as database:
            assert database.execute("SELECT lehrer_id, permission FROM classroom_view_access").fetchall() == (
                [(1, "manage")] if product == "classroom" else [])
            rows = database.execute(
                "SELECT lehrer_id, kind, name, scope, release_id FROM classroom_views").fetchall()
            assert rows == ([(1, "material", "Klasse", "klasse-05", RELEASE_A)]
                            if product == "classroom" else [])
    with closing(instances.readonly(legacy.database)) as database:
        assert database.execute("SELECT count(*) FROM classroom_views").fetchone() == (1,)


def test_zurueckziehen_und_erneutes_veroeffentlichen_behaelt_domainbindung(tmp_path):
    with closing(_datenbank(tmp_path)) as database:
        view = create_view(database, owner_id=1, kind="material", name="Klasse",
                           scope="klasse-05", release_id=RELEASE_A)
        set_public(database, view, True)
        published = public_view(database, "material", get_view(database, view.id).public_id)
        assert published is not None and published.published
        public_id = published.public_id

        set_public(database, published, False)
        withdrawn = get_view(database, view.id)
        assert withdrawn.public_id == public_id
        assert not withdrawn.published
        assert public_view(database, "material", public_id) is None

        set_public(database, withdrawn, True)
        republished = public_view(database, "material", public_id)
        assert republished is not None
        assert republished.public_id == public_id and republished.published
