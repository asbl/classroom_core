"""Dokumente, HTML-Folien und Excalidraw-Decks im Klassenpaket: Prüfung und Weg ins Release."""

import copy
import hashlib
import json
import zipfile

import pytest

from classroom_core.catalog import ReleaseCatalogReader, ReleaseStore, from_manifest_v1, normalize_paths_for_release, to_manifest_v1
from classroom_core.catalog.schema_v1 import pruefe_manifest_v1, pruefe_material_dateien_v1


def _sha(daten):
    return hashlib.sha256(daten).hexdigest()


def _paket():
    """Manifest und Dateien so, wie der Paketbau der Materialwerkstatt sie schreibt."""
    js = b"navigation();"
    skript = f"folien-{_sha(js)[:16]}.js"
    dateien = {
        "dokumente/x/uebung.html": b"<p>Text</p>",
        "dokumente/x/uebung.qmd": b"# Text",
        "folien/x/slide.html": f'<script src="{skript}"></script>'.encode(),
        f"folien/x/{skript}": js,
        "folien/x/tafel.excalidraw": b"{}",
        "viewer/excalideck/index.html": b"<html></html>",
        "viewer/excalideck/app.js": b"app();",
    }

    def eintrag(name, kind, plan, **felder):
        summen = {rolle: _sha(dateien[pfad]) for rolle, pfad in plan.items()}
        return {"name": name, "titel": name, "kind": kind, **felder,
                **{rolle: pfad for rolle, pfad in plan.items() if rolle != "script"},
                "sha256": next(summen[r] for r in ("deck", "url") if r in summen), "hashes": summen,
                "artifacts": [{"role": r, "path": p, "sha256": summen[r]} for r, p in plan.items()]}

    qmd = eintrag("uebung.qmd", "qmd", {"url": "dokumente/x/uebung.html", "quelle": "dokumente/x/uebung.qmd"},
                  html_art="neutral")
    folien = eintrag("slide.qmd", "presentation",
                     {"url": "folien/x/slide.html", "script": f"folien/x/{skript}"}, html_art="folien")
    deck = eintrag("tafel.qmd", "presentation", {"deck": "folien/x/tafel.excalidraw"}, html_art="excalideck")
    deck["url"] = "viewer/excalideck/index.html?deck=..%2F..%2Ffolien/x/tafel.excalidraw"
    deck["hashes"]["viewer"] = _sha(json.dumps(
        {p: _sha(d) for p, d in sorted(dateien.items()) if p.startswith("viewer/")}, sort_keys=True).encode())
    manifest = {"schema": 1, "klasse": "klasse-05", "stunden": [
        {"id": "std-a", "datum": "2026-12-01", "titel": "A", "material": [qmd, folien, deck]}]}
    return manifest, dateien


def _pruefen(tmp_path, manifest, dateien):
    for pfad, daten in dateien.items():
        ziel = tmp_path / "klasse-05" / pfad
        ziel.parent.mkdir(parents=True, exist_ok=True)
        ziel.write_bytes(daten)
    pruefe_manifest_v1(manifest, "klasse-05", {f"klasse-05/{pfad}" for pfad in dateien})
    pruefe_material_dateien_v1(manifest, tmp_path / "klasse-05")


def test_paket_ohne_pdf_wird_verlustfrei_zum_release(tmp_path):
    manifest, dateien = _paket()
    _pruefen(tmp_path, manifest, dateien)
    catalog = normalize_paths_for_release(from_manifest_v1(manifest, "klasse-05"))
    assert to_manifest_v1(catalog) == manifest
    assert len(catalog.items) == 3
    # Der Betrachter gehört nicht zum Release: nur die Dateien der Materialien.
    files = {f"klasse-05/{pfad}": daten for pfad, daten in dateien.items() if not pfad.startswith("viewer/")}
    archiv = tmp_path / "release.zip"
    with zipfile.ZipFile(archiv, "w") as zf:
        for name, daten in files.items():
            zf.writestr("files/" + name, daten)
        zf.writestr("release.json", json.dumps({
            "schema": "classroom.release/1", "scope": "klasse-05",
            "catalog": json.loads(catalog.model_dump_json(by_alias=True)),
            "artifacts": {n: {"sha256": _sha(d), "bytes": len(d)} for n, d in files.items()}}))
    assert ReleaseStore(tmp_path / "releases").publish("klasse-05", archiv, expected="-")["release_id"]
    # Auch der Katalogleser prüft das Release erneut, dann ohne den Betrachter.
    reader = ReleaseCatalogReader(tmp_path / "releases")
    assert reader.public_class("klasse-05") is not None


def test_fremde_verweise_bleiben_angaben():
    manifest = {"schema": 1, "klasse": "klasse-05", "stunden": [{"id": "std-a", "datum": "2026-12-01", "material": [
        {"name": "ab", "pdf": "a.pdf", "url": "https://example.org/a", "quelle": "https://example.org/a.qmd"}]}]}
    catalog = normalize_paths_for_release(from_manifest_v1(manifest, "klasse-05"))
    assert to_manifest_v1(catalog) == manifest
    assert [f.role for item in catalog.items.values() for f in item.current.files] == ["pdf"]


@pytest.mark.parametrize("index,aenderung,meldung", [
    (0, {"url": None, "artifacts": None}, "QMD ohne URL"),
    (0, {"kind": "worksheet"}, "ohne Name oder PDF"),
    (0, {"quelle": "dokumente/fehlt.qmd", "artifacts": None}, "Datei zum Manifestverweis fehlt"),
    (1, {"kind": "qmd"}, "Foliensatz fehlt"),
    (1, {"artifacts": []}, "Unvollständiger Artefaktplan"),
    (2, {"url": "viewer/excalideck/index.html?deck=anders"}, "Ungültige Deck-Zuordnung"),
    (2, {"hashes": "x"}, "Ungültige Prüfsummen"),
])
def test_ungueltiges_manifest(index, aenderung, meldung):
    manifest, dateien = _paket()
    item = manifest["stunden"][0]["material"][index]
    for key, value in aenderung.items():
        if value is None:
            del item[key]
        else:
            item[key] = value
    with pytest.raises(ValueError, match=meldung):
        pruefe_manifest_v1(manifest, "klasse-05", {f"klasse-05/{pfad}" for pfad in dateien})


@pytest.mark.parametrize("pfad,meldung", [
    ("dokumente/x/uebung.qmd", "weicht vom Paketplan"),
    ("viewer/excalideck/app.js", "Present-App weicht"),
    ("viewer/excalideck/index.html", "Present-App weicht"),
    ("folien/x/tafel.excalidraw", "weicht vom Paketplan"),
])
def test_veraenderte_datei(tmp_path, pfad, meldung):
    manifest, dateien = _paket()
    dateien = copy.copy(dateien)
    dateien[pfad] = b"anders"
    with pytest.raises(ValueError, match=meldung):
        _pruefen(tmp_path, manifest, dateien)
