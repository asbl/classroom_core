"""Verträge des eigenen Lesers für den App-Katalog."""

import json
import os

import pytest

from classroom_core.catalog import WebrootAppCatalogReader, app_catalog_reader


def _schreiben(root, inhalt):
    ordner = root / "klasse-katalog"
    ordner.mkdir(parents=True, exist_ok=True)
    datei = ordner / "katalog.json"
    datei.write_text(inhalt if isinstance(inhalt, str) else json.dumps(inhalt), encoding="utf-8")
    return datei


def test_app_reader_cache_und_eigene_kopien(tmp_path, monkeypatch):
    daten = {"addition.html": {"titel": "Addieren", "modi": []}}
    datei = _schreiben(tmp_path, daten)
    leser = WebrootAppCatalogReader(tmp_path)
    original = leser._laden
    aufrufe = []

    def laden(pfad):
        aufrufe.append(pfad)
        return original(pfad)

    monkeypatch.setattr(leser, "_laden", laden)
    erste = leser.read()
    assert erste == daten
    erste["addition.html"]["titel"] = "verändert"
    assert leser.read() == daten
    assert len(aufrufe) == 1

    neu = {"addition.html": {"titel": "Neu", "modi": []}}
    datei.write_text(json.dumps(neu), encoding="utf-8")
    stat = datei.stat()
    os.utime(datei, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert leser.read() == neu
    assert len(aufrufe) == 2


@pytest.mark.parametrize("inhalt", [None, "kein json", "[]", "null", '"text"'])
def test_app_reader_fehlender_oder_defekter_stand(tmp_path, inhalt):
    if inhalt is not None:
        _schreiben(tmp_path, inhalt)
    assert WebrootAppCatalogReader(tmp_path).read() is None


def test_app_reader_folgt_keinem_symlink_nach_aussen(tmp_path):
    aussen = tmp_path / "aussen"
    aussen.mkdir()
    (aussen / "katalog.json").write_text(json.dumps({"app.html": {}}), encoding="utf-8")
    root = tmp_path / "webroot"
    root.mkdir()
    (root / "klasse-katalog").symlink_to(aussen, target_is_directory=True)
    assert WebrootAppCatalogReader(root).read() is None


def test_app_reader_factory_teilt_den_leser_pro_webroot(tmp_path):
    assert app_catalog_reader(tmp_path) is app_catalog_reader(str(tmp_path) + "/")
