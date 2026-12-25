from __future__ import annotations

import copy

import pytest

from classroom_core.catalog import from_manifest_v1, to_manifest_v1
from classroom_core.catalog.schema_v1 import pruefe_manifest_v1
from classroom_core.config import Settings


def _manifest():
    hashes = {role: "a" * 64 for role in ("pdf", "quelle", "renderpaket")}
    item = {"name": "ab.qmd", "titel": "Blatt", "kind": "worksheet",
            "pdf": "pdf/ab.pdf", "quelle": "lehrkraft/qmd/ab.qmd", "renderpaket": "lehrkraft/qmd/ab.render.zip",
            "hashes": hashes,
            "artifacts": [{"role": role, "path": path, "sha256": hashes[role]}
                          for role, path in (("pdf", "pdf/ab.pdf"), ("quelle", "lehrkraft/qmd/ab.qmd"),
                                             ("renderpaket", "lehrkraft/qmd/ab.render.zip"))]}
    return {"schema": 1, "klasse": "klasse-05", "stunden": [
        {"id": "s1", "datum": "2026-12-01", "material": [item]},
    ]}


def test_renderpaket_ist_schema1_und_katalog_roundtrip_faehig():
    manifest = _manifest()
    dateien = {"klasse-05/pdf/ab.pdf", "klasse-05/lehrkraft/qmd/ab.qmd", "klasse-05/lehrkraft/qmd/ab.render.zip"}
    pruefe_manifest_v1(copy.deepcopy(manifest), "klasse-05", dateien)
    catalog = from_manifest_v1(copy.deepcopy(manifest), "klasse-05")
    assert to_manifest_v1(catalog) == manifest
    version = next(iter(catalog.items.values())).versions[0]
    assert version.file("renderpaket") == "lehrkraft/qmd/ab.render.zip"


def test_renderpaket_ausserhalb_des_lehrkraftpfads_wird_abgelehnt():
    manifest = _manifest()
    item = manifest["stunden"][0]["material"][0]
    item["renderpaket"] = "qmd/ab.render.zip"
    item["artifacts"][2]["path"] = "qmd/ab.render.zip"
    dateien = {"klasse-05/pdf/ab.pdf", "klasse-05/lehrkraft/qmd/ab.qmd",
               "klasse-05/qmd/ab.render.zip"}
    with pytest.raises(ValueError, match="geschützte Lehrerdateien"):
        pruefe_manifest_v1(manifest, "klasse-05", dateien)


def _secret_env(monkeypatch, tmp_path):
    monkeypatch.setenv("OM_PRODUCT", "classroom")
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CODE_PEPPER", "pepper")
    monkeypatch.setenv("TEACHER_PASSWORD_HASH", "hash")
    monkeypatch.setenv("PUBLISH_KEY", "publish")
    monkeypatch.delenv("OM_RENDERER_URL", raising=False)
    monkeypatch.delenv("OM_RENDERER_TOKEN", raising=False)
    monkeypatch.delenv("OM_RENDERER_TOKEN_FILE", raising=False)
    monkeypatch.delenv("OM_RENDERER_ALLOW_PRIVATE", raising=False)


def test_renderer_konfiguration_loopback_und_token_datei(monkeypatch, tmp_path):
    _secret_env(monkeypatch, tmp_path)
    token = tmp_path / "renderer-token"
    token.write_text("0123456789abcdef\n", encoding="utf-8")
    monkeypatch.setenv("OM_RENDERER_URL", "http://127.0.0.1:18108/")
    monkeypatch.setenv("OM_RENDERER_TOKEN_FILE", str(token))
    settings = Settings.from_env()
    assert settings.renderer_url == "http://127.0.0.1:18108"
    assert settings.renderer_token == "0123456789abcdef"
    assert settings.renderer_timeout == 300


def test_renderer_konfiguration_private_http_nur_mit_freigabe(monkeypatch, tmp_path):
    _secret_env(monkeypatch, tmp_path)
    monkeypatch.setenv("OM_RENDERER_URL", "http://renderer:18108")
    monkeypatch.setenv("OM_RENDERER_TOKEN", "0123456789abcdef")
    with pytest.raises(RuntimeError, match="ALLOW_PRIVATE"):
        Settings.from_env()
    monkeypatch.setenv("OM_RENDERER_ALLOW_PRIVATE", "1")
    assert Settings.from_env().renderer_allow_private is True
