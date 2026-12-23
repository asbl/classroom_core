"""Schema 1 an einer Stelle: Prüfung, Webroot-Layout, Weiterleitung, Wache gegen Doppelungen."""

import ast
import copy
from pathlib import Path

import pytest

from classroom_core import manifest, stats
from classroom_core.catalog import schema_v1
from classroom_core.catalog.schema_v1 import (
    kurs_pfad,
    lernapp_pfad,
    parse_due,
    pruefe_manifest_v1,
    webroot_pfad,
)

QUELLE = Path(__file__).resolve().parents[1] / "src" / "classroom_core"

GUELTIG = {
    "schema": 1, "klasse": "klasse-05",
    "stunden": [{
        "id": "std2-a", "datum": "2026-12-03", "titel": "Mal", "einheit": "x", "due": "2026-12-03T23:59:00",
        "material": [{"name": "ab", "titel": "AB", "kind": "worksheet", "pdf": "pdf/ab.pdf",
                      "diagnose": [{"nr": "1", "text": "Ich kann", "ziel": {"blatt": "ab", "seite": 1, "aufgabe": "1a"}}]}],
        "uebungen": [{"set": "s1", "url": "/klasse-05/apps/m_a.html?set=s1", "pflicht": True,
                      "erklaerungen": [{"id": "e1", "titel": "So"}]},
                     {"set": "ext", "url": "https://example.org/x", "pflicht": False}],
        "foerder": [],
    }],
}
DATEIEN = {"klasse-05/pdf/ab.pdf", "klasse-05/apps/m_a.html"}


def geaendert(pfad, wert):
    manifest = copy.deepcopy(GUELTIG)
    ziel = manifest
    for schritt in pfad[:-1]:
        ziel = ziel[schritt]
    if wert is KeyError:
        del ziel[pfad[-1]]
    else:
        ziel[pfad[-1]] = wert
    return manifest


def test_gueltiges_manifest():
    assert pruefe_manifest_v1(copy.deepcopy(GUELTIG), "klasse-05", DATEIEN) == GUELTIG


@pytest.mark.parametrize("pfad, wert, meldung", [
    (("schema",), 2, "Schema 1"),
    (("klasse",), "klasse-06", "anderen Klasse"),
    (("stunden", 0, "datum"), "20261203", "JJJJ-MM-TT"),
    (("stunden", 0, "datum"), "3.12.2026", "isoformat"),        # vorbestehend: Meldung aus date.fromisoformat
    (("stunden", 0, "due"), "bald", "Abgabetermin"),
    (("stunden", 0, "id"), "mit leerzeichen", "Stundenkennung"),
    (("stunden", 0, "id_alt"), ["ok", "nicht ok"], "frühere Stundenkennung"),
    (("stunden", 0, "material", 0, "pdf"), "pdf/fehlt.pdf", "Datei zum Manifestverweis fehlt"),
    (("stunden", 0, "material", 0, "pdf"), "ftp://material.it-teaching.de/ab.pdf", "ungültiger Materialverweis"),
    (("stunden", 0, "material", 0, "titel"), 7, "Materialfeld: titel"),
    (("stunden", 0, "material", 0, "diagnose", 0, "ziel", "seite"), 0, "Selbstdiagnosebogen"),
    (("stunden", 0, "uebungen", 0, "pflicht"), "ja", "Pflichtangabe"),
    (("stunden", 0, "uebungen", 0, "erklaerungen"), [{"id": "a b", "titel": "x"}], "Erklärungsliste"),
    (("stunden", 0, "foerder"), "kein-array", "Stundenliste: foerder"),
])
def test_ungueltige_manifeste(pfad, wert, meldung):
    with pytest.raises(ValueError, match=meldung):
        pruefe_manifest_v1(geaendert(pfad, wert), "klasse-05", DATEIEN)


@pytest.mark.parametrize("href, erwartet", [
    ("pdf/a.pdf", "klasse-05/pdf/a.pdf"),
    ("/klasse-05/pdf/a.pdf", "klasse-05/pdf/a.pdf"),
    ("/klasse-05/pdf/%C3%A4.pdf", "klasse-05/pdf/ä.pdf"),
    ("https://material.it-teaching.de/klasse-05/pdf/a.pdf?x=1", "klasse-05/pdf/a.pdf"),
    ("https://example.org/a.pdf", None),
])
def test_webroot_pfad(href, erwartet):
    assert webroot_pfad(href, "klasse-05") == erwartet


@pytest.mark.parametrize("href", ["ftp://example.org/a", "//material.it-teaching.de/a", "javascript:alert(1)"])
def test_webroot_pfad_lehnt_andere_schemata_ab(href):
    with pytest.raises(ValueError):
        webroot_pfad(href, "klasse-05")


def test_lernapp_und_kurs_pfade():
    assert lernapp_pfad("/klasse-05/apps/m_a.html") == ("m_a", "/klasse-05/apps/m_a.html")
    assert lernapp_pfad("/klasse-katalog/apps/m_a.html") == ("m_a", "/klasse-katalog/apps/m_a.html")
    assert lernapp_pfad("/apps/m_a.html") is None                        # ohne Klasse nicht eindeutig
    assert lernapp_pfad("/apps/m_a.html", "klasse-05") == ("m_a", "/klasse-05/apps/m_a.html")
    assert lernapp_pfad("/klasse-05/apps/M-A.html") is None
    assert lernapp_pfad("/klasse-05/apps/../x.html") is None
    assert kurs_pfad("/klasse-05/kurse/oop-2026/") == ("klasse-05", "oop-2026")
    assert kurs_pfad("/klasse-05/kurse/../") is None


def test_zeitsemantik():
    assert parse_due("2026-12-03T23:59:00") == parse_due("2026-12-03T23:59:00+01:00")
    assert parse_due("bald") is None and parse_due(None) is None


def test_weiterleitungen_liefern_dieselben_objekte():
    for name in ("stunden_id", "stunden_aliasse", "stunden_zuordnen", "einsatz_key", "einsatz_teile",
                 "app_stunde", "mit_app_stunde", "app_manifest"):
        assert getattr(manifest, name) is getattr(schema_v1, name)
    assert stats.parse_due is schema_v1.parse_due and stats.SCHULZEIT is schema_v1.SCHULZEIT


def _nicht_doku_texte(datei: Path):
    baum = ast.parse(datei.read_text(encoding="utf-8"))
    doku = {id(knoten.body[0].value) for knoten in ast.walk(baum)
            if isinstance(knoten, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and knoten.body and isinstance(knoten.body[0], ast.Expr)
            and isinstance(knoten.body[0].value, ast.Constant)}
    return [k.value for k in ast.walk(baum)
            if isinstance(k, ast.Constant) and isinstance(k.value, str) and id(k) not in doku]


def test_wache_schema1_nur_im_katalog():
    """Manifestdateien liest nur der Katalogleser; Webroot-Layout-Muster stehen nur in schema_v1."""
    erlaubt = {"manifest.json": {"catalog/reader.py", "catalog/schema_v1.py"}, "/apps/(": {"catalog/schema_v1.py"},
               "/kurse/(": {"catalog/schema_v1.py"}}
    funde = []
    for datei in sorted(QUELLE.rglob("*.py")):
        relativ = datei.relative_to(QUELLE).as_posix()
        for text in _nicht_doku_texte(datei):
            for muster, orte in erlaubt.items():
                if muster in text and relativ not in orte:
                    funde.append((relativ, muster))
    assert funde == []
