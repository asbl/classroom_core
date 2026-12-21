"""Katalogkern classroom.catalog/1: Modell, verlustfreie Schema-1-Abbildung, IDs, Leser."""

import copy
import json
import os
import random

import pytest
from pydantic import ValidationError

from classroom_core.catalog import (
    Catalog,
    ContentItem,
    WebrootCatalogReader,
    conflicts_v1,
    datei_pfad,
    from_manifest_v1,
    material_id_v1,
    normalize_paths_for_release,
    placement_v1,
    to_manifest_v1,
    webroot_reader,
)
from classroom_core.manifest import stunden_id

# Aufbau wie materialwerkstatt build_manifest + Serveranreicherung (v, sha256, id_alt).
BLATT_EINTRAG = {"name": "ab-mult", "titel": "Malreihen", "kind": "worksheet", "rolle": "unterricht",
                 "fertig": True, "online": True, "pdf": "/klasse-05/pdf/ab-mult.pdf",
                 "thumb": "/klasse-05/thumb/ab-mult.png", "lizenz": "CC BY 4.0", "lizenz_gesperrt": False,
                 "sha256": "ab" * 32,
                 "diagnose": [{"nr": "1", "text": "Ich kann malnehmen.", "tipp": "Übe Set 1",
                               "ziel": {"blatt": "ab-mult", "seite": 1, "aufgabe": "1a"}}]}
MANIFEST = {
    "schema": 1, "generated": "2026-12-04T10:00:00+00:00", "klasse": "klasse-05",
    "stunden": [
        {"id": "std2-aaaaaaaaaaaaaaaaaaaaaaaa", "id_alt": ["std-bbbbbbbbbbbbbbbbbbbbbbbb"],
         "datum": "2026-12-03", "lerngruppe": "5a", "titel": "Multiplikation", "thema": "Arithmetik",
         "einheit": "unterricht/mathematik/klasse-05/x", "due": "2026-12-03T23:59:00",
         "material": [
             BLATT_EINTRAG,
             {"name": "ab-mult-loesung", "titel": "Lösungen: Malreihen", "kind": "loesung", "zu": "ab-mult",
              "fertig": True, "online": True, "pdf": "/klasse-05/pdf/ab-mult-loesung.pdf", "lizenz": "",
              "lizenz_gesperrt": False},
         ],
         "uebungen": [
             {"set": "s1", "titel": "Nr. 1 Malreihen", "url": "/klasse-05/apps/m5_mal.html?set=om%3Astd2%3As1&stunde=std2",
              "pflicht": True, "app": "m5_mal.html", "app_titel": "Malreihen", "subject": "mathe",
              "topic_id": "arithmetik", "gruppe": "Malreihen", "v": "0123456789abcdef", "sha256": "cd" * 32,
              "thumb": "apps/vorschau/m5_mal--standard.jpg",
              "erklaerungen": [{"id": "e1", "titel": "So geht's"}]},
             {"set": "s2", "titel": "Nr. 2 Malreihen", "url": "/klasse-05/apps/m5_mal.html?modus=schnell",
              "pflicht": False, "app": "m5_mal.html", "app_titel": "Malreihen · Schnell", "subject": "mathe",
              "topic_id": "arithmetik", "v": "0123456789abcdef", "sha256": "cd" * 32},
             {"set": "ext", "titel": "Extern", "url": "https://example.org/tool?x=1", "pflicht": False},
         ],
         "foerder": [{"id": "f-mal", "titel": "Malreihen fördern", "pdf": "/klasse-05/pdf/f-mal.pdf"},
                     {"id": "fehlt", "titel": "fehlt", "pdf": None}]},
        # Altbestand: keine explizite Kennung, kein foerder-Schlüssel, Arbeitsblatt erneut eingesetzt,
        # App ohne Metadaten und Versionsangabe.
        {"datum": "2026-12-04", "titel": "Wiederholung", "einheit": "x",
         "material": [copy.deepcopy(BLATT_EINTRAG)],
         "uebungen": [{"set": "s1", "titel": "Set 1", "url": "/apps/m5_mal.html?set=s1", "pflicht": True}]},
    ],
}

BLATT = material_id_v1("material", {"pdf": "/klasse-05/pdf/ab-mult.pdf"}, "klasse-05")
LOESUNG = material_id_v1("material", {"pdf": "/klasse-05/pdf/ab-mult-loesung.pdf"}, "klasse-05")
ERSTE = "std2-aaaaaaaaaaaaaaaaaaaaaaaa"


def roundtrip(manifest, scope="klasse-05"):
    katalog = from_manifest_v1(copy.deepcopy(manifest), scope)
    # Über JSON, damit auch die Serialisierung des Katalogs verlustfrei ist.
    wieder = Catalog.model_validate_json(katalog.model_dump_json(by_alias=True))
    assert wieder == katalog
    return katalog, to_manifest_v1(wieder)


def gleich(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


# --- verlustfreie Abbildung ---------------------------------------------------------------

def test_schema1_verlustfrei():
    _, projektion = roundtrip(MANIFEST)
    assert gleich(projektion, MANIFEST)


def test_release_pfadnormalisierung_ist_umkehrbar_und_idempotent():
    original = copy.deepcopy(MANIFEST)
    katalog = from_manifest_v1(original, "klasse-05")
    normalisiert = normalize_paths_for_release(katalog)
    assert normalisiert != katalog
    assert to_manifest_v1(normalisiert) == original
    assert normalize_paths_for_release(normalisiert) == normalisiert
    for item in normalisiert.items.values():
        for version in item.versions:
            for datei in version.files:
                assert not datei.href.startswith("/") and "://" not in datei.href
            if version.entry is not None:
                assert not version.entry.startswith("/") and "://" not in version.entry


def test_stundenkennungen_bleiben_gleich():
    katalog, projektion = roundtrip(MANIFEST)
    assert [c.collection_id for c in katalog.collections] == [stunden_id(s) for s in MANIFEST["stunden"]]
    assert "id" not in projektion["stunden"][1]           # abgeleitete Kennung wird nicht neu geschrieben
    assert [s.slug for s in katalog.collections[1].sections] == ["material", "uebungen"]


def _zufall(rng, tiefe=0):
    werte = [None, True, False, 0, 1.5, "", "x", "/klasse-05/apps/a_b.html", "https://e.org/p?q=1",
             "2026-12-03", "Ä Ü ß", "ab" * 32, "0123456789abcdef"]
    if tiefe < 2:
        werte += [[_zufall(rng, tiefe + 1)], {"k": _zufall(rng, tiefe + 1)}]
    return copy.deepcopy(rng.choice(werte))


def _zufallsmanifest(rng):
    felder = ["name", "titel", "kind", "rolle", "pdf", "thumb", "html", "lizenz", "v", "sha256", "set", "url",
              "app", "app_titel", "subject", "topic_id", "subtopic", "id", "pflicht", "zu", "gruppe", "diagnose", "neu"]
    stunden = []
    for _ in range(rng.randint(0, 5)):
        stunde = {k: _zufall(rng) for k in rng.sample(
            ["datum", "titel", "due", "einheit", "einheit_titel", "thema", "lerngruppe", "neu"], rng.randint(0, 8))}
        if rng.random() < 0.5:
            stunde["id"] = f"s{len(stunden)}"
        if rng.random() < 0.3:
            stunde["id_alt"] = rng.choice([[], ["alt-1"], ["ungültig!"], "kein-array"])
        for slot in rng.sample(["material", "uebungen", "foerder"], rng.randint(0, 3)):
            stunde[slot] = rng.choice([
                [{k: rng.choice(["x", "y", "/klasse-05/apps/a_b.html?s=1", "/klasse-katalog/apps/a_b.html",
                                 _zufall(rng)])
                  for k in rng.sample(felder, rng.randint(0, 9))} for _ in range(rng.randint(0, 4))],
                "kein-array",
            ])
        stunden.append(stunde)
    manifest = {"schema": 1, "stunden": stunden}
    if rng.random() < 0.5:
        manifest["generated"] = _zufall(rng)
    if rng.random() < 0.5:
        manifest["klasse"] = "klasse-05"
    return manifest


def test_zufallsmanifeste_verlustfrei():
    rng = random.Random(20261220)
    geprueft = 0
    for _ in range(400):
        manifest = _zufallsmanifest(rng)
        try:
            from_manifest_v1(copy.deepcopy(manifest), "klasse-05")
        except ValueError:
            continue    # z. B. doppelte Stundenkennung: gleiche Ablehnung wie beim Veröffentlichen
        _, projektion = roundtrip(manifest)
        assert gleich(projektion, manifest)
        geprueft += 1
    assert geprueft > 300


@pytest.mark.parametrize("manifest, scope", [
    ({"schema": 2, "stunden": []}, "klasse-05"),
    ({"schema": True, "stunden": []}, "klasse-05"),
    ({"schema": 1, "stunden": {}}, "klasse-05"),
    ({"schema": 1, "klasse": "klasse-06", "stunden": []}, "klasse-05"),
    ({"schema": 1, "stunden": ["kein Objekt"]}, "klasse-05"),
    ({"schema": 1, "stunden": [{"id": 7}]}, "klasse-05"),
    ({"schema": 1, "stunden": [{"id": "a"}, {"id": "a"}]}, "klasse-05"),
    ([], "klasse-05"),
])
def test_fremdes_format_abgelehnt(manifest, scope):
    with pytest.raises(ValueError):
        from_manifest_v1(manifest, scope)


# --- Inhalte, Versionen, kanonische Felder ---------------------------------------------------

def test_inhalte_einmal_im_katalog():
    katalog, _ = roundtrip(MANIFEST)
    extern = [key for key in katalog.items if key.startswith("extern:h-")]
    assert len(extern) == 1
    assert sorted(set(katalog.items) - set(extern)) == sorted([
        BLATT, LOESUNG, "foerder:klasse-05:f-mal", "foerder:klasse-05:fehlt", "lernapp:m5_mal"])
    assert len(katalog.placements("lernapp:m5_mal")) == 3
    assert len(katalog.placements(BLATT)) == 2
    assert BLATT.startswith("doc:klasse-05:h-")


def test_kanonische_felder():
    katalog, _ = roundtrip(MANIFEST)
    blatt = katalog.items[BLATT]
    assert (blatt.category, blatt.kind, blatt.role, blatt.title, blatt.license, blatt.visibility) == (
        "material", "worksheet", "unterricht", "Malreihen", "CC BY 4.0", "public")
    assert blatt.current.file("pdf") == "/klasse-05/pdf/ab-mult.pdf" and blatt.current.file("html") is None
    assert blatt.current.sha256 == "ab" * 32 and blatt.current.version == ("ab" * 32)[:16]
    assert blatt.props["diagnose"][0]["nr"] == "1"
    app = katalog.items["lernapp:m5_mal"]
    assert (app.category, app.player, app.subject, app.topic, app.title) == (
        "exercise", "lernapp", "mathe", "arithmetik", None)
    assert dict(app.props) == {"app": "m5_mal.html"}
    erste = app.versions[0]
    assert (erste.version, erste.revision, erste.sha256, erste.entry) == (
        "0123456789abcdef", "0123456789abcdef", "cd" * 32, "/klasse-05/apps/m5_mal.html")
    # Titel und Vorschau beschreiben die Variante (Modus/Stufe) und bleiben beim Einsatz
    uebungen = katalog.collection(ERSTE).section("uebungen").entries
    assert [e.attrs.get("app_titel") for e in uebungen[:2]] == ["Malreihen", "Malreihen · Schnell"]
    # Name und Bezug auf das Arbeitsblatt gelten nur innerhalb der Stunde
    loesung = katalog.collection(ERSTE).section("material").entries[1]
    assert dict(loesung.attrs) == {"name": "ab-mult-loesung", "zu": "ab-mult"}
    # leere Lizenz und fehlendes Förder-PDF bleiben Quellangaben, keine kanonischen Werte
    assert katalog.items[LOESUNG].license is None
    assert katalog.items["foerder:klasse-05:fehlt"].current.props["pdf"] is None
    stunde = katalog.collection(ERSTE)
    assert (stunde.group, stunde.topic, stunde.unit) == ("5a", "Arithmetik", "unterricht/mathematik/klasse-05/x")


def test_abweichender_stand_wird_version_abweichende_metadaten_konflikt():
    katalog, projektion = roundtrip(MANIFEST)
    app = katalog.items["lernapp:m5_mal"]
    # Zweite Stunde: dieselbe App ohne `v`/`sha256` -> eigene Version, Einsatz darauf gepinnt
    assert len(app.versions) == 2 and app.versions[1].version.startswith("h-")
    wiederholung = katalog.collections[1].section("uebungen").entries[0]
    assert wiederholung.version == app.versions[1].version
    # ... und ohne App-Metadaten -> Konflikt im Altbestand, verlustfrei festgehalten
    assert [r.placement.placement_id for r in conflicts_v1(katalog)] == [wiederholung.placement_id]
    assert projektion["stunden"][1]["uebungen"][0] == MANIFEST["stunden"][1]["uebungen"][0]


def test_kopie_in_anderem_verzeichnis_ist_version():
    manifest = {"schema": 1, "stunden": [{"id": "s", "uebungen": [
        {"set": "a", "url": "/klasse-05/apps/m_a.html", "v": "1111111111111111"},
        {"set": "b", "url": "/klasse-katalog/apps/m_a.html", "v": "2222222222222222"},
        {"set": "c", "url": "/klasse-katalog/apps/m_a.html", "v": "1111111111111111"},
    ]}]}
    katalog, projektion = roundtrip(manifest)
    versionen = katalog.items["lernapp:m_a"].versions
    assert [(v.version[:16], v.entry) for v in versionen] == [
        ("1111111111111111", "/klasse-05/apps/m_a.html"), ("2222222222222222", "/klasse-katalog/apps/m_a.html"),
        ("1111111111111111", "/klasse-katalog/apps/m_a.html")]
    assert len({v.version for v in versionen}) == 3 and conflicts_v1(katalog) == []
    assert projektion == manifest


def test_material_identitaet_ist_die_datei():
    """Wie im veröffentlichten Bestand: gleiche Namen in mehreren Stunden, ein Lösungs-PDF für zwei Blätter."""
    stunde = lambda datum, material: {"id": f"s-{datum}", "datum": datum, "material": material}  # noqa: E731
    manifest = {"schema": 1, "stunden": [
        stunde("2026-01-01", [{"name": "slide.qmd", "titel": "Slides A", "pdf": "a/slide.pdf"},
                              {"name": "ab_l", "titel": "Lösungen", "zu": "ab_1", "pdf": "x/ab_loesungen.pdf"}]),
        stunde("2026-01-02", [{"name": "slide.qmd", "titel": "Slides B", "pdf": "b/slide.pdf"},
                              {"name": "ab_l", "titel": "Lösungen", "zu": "ab_2", "pdf": "x/ab_loesungen.pdf"}]),
    ]}
    katalog, projektion = roundtrip(manifest)
    assert projektion == manifest
    assert len(katalog.items) == 3 and conflicts_v1(katalog) == []


@pytest.mark.parametrize("href", ["pdf/a.pdf", "/klasse-05/pdf/a.pdf",
                                  "https://material.it-teaching.de/klasse-05/pdf/a.pdf",
                                  "/klasse-05/pdf/%61.pdf"])
def test_dateipfad_normalisiert(href):
    assert datei_pfad(href, "klasse-05") == "klasse-05/pdf/a.pdf"
    assert material_id_v1("material", {"pdf": href}, "klasse-05") == material_id_v1(
        "material", {"pdf": "pdf/a.pdf"}, "klasse-05")


def test_fremde_url_bleibt_eigener_inhalt():
    assert datei_pfad("https://example.org/a.pdf#x", "klasse-05") == "https://example.org/a.pdf"
    assert material_id_v1("material", {"pdf": "https://example.org/a.pdf"}, "klasse-05") != material_id_v1(
        "material", {"pdf": "pdf/a.pdf"}, "klasse-05")


def test_ungueltige_namen_ergeben_stabile_hash_id():
    manifest = {"schema": 1, "stunden": [{"datum": "2026-01-01", "material": [{"name": "Blatt mit Leerzeichen/ä"}],
                                           "foerder": [{"id": None}]}]}
    eins, _ = roundtrip(manifest)
    zwei, _ = roundtrip(manifest)
    assert list(eins.items) == list(zwei.items)
    assert all(":h-" in key for key in eins.items)


def test_ungueltiger_hash_bleibt_quellangabe():
    manifest = {"schema": 1, "stunden": [{"id": "s", "material": [{"name": "a", "pdf": "a.pdf", "sha256": "kurz"}]}]}
    katalog, projektion = roundtrip(manifest)
    version = next(iter(katalog.items.values())).current
    assert version.sha256 is None and version.props["sha256"] == "kurz" and projektion == manifest


def test_lernapp_id_wie_player_katalog(tmp_path):
    from classroom_core.player.catalog import material_fuer_href
    apps = tmp_path / "klasse-05" / "apps"
    apps.mkdir(parents=True)
    (apps / "m5_mal.html").write_text("<html></html>")
    katalog, _ = roundtrip(MANIFEST)
    material = material_fuer_href(str(tmp_path), katalog.items["lernapp:m5_mal"].current.entry)
    assert material is not None and material.ref.material_id == "lernapp:m5_mal"


# --- Einsätze und frühere Schlüssel ----------------------------------------------------------

def test_einsatzkennung_und_altschluessel():
    katalog, _ = roundtrip(MANIFEST)
    s1 = katalog.collection(ERSTE).section("uebungen").entries[0]
    assert s1.placement_id == f"{ERSTE}:uebungen:s1"
    # Events/Statistik sprechen Einsätze über om:<stunde>:<set> an, mit Kennung, früherer Kennung oder Datum
    for stunde in (ERSTE, "std-bbbbbbbbbbbbbbbbbbbbbbbb", "2026-12-03"):
        assert [r.placement for r in katalog.find_placements(f"om:{stunde}:s1")] == [s1]
    # Ein Set ohne Stundenangabe ist mehrdeutig: beide Stunden haben s1
    assert len(katalog.find_placements("s1")) == 2
    # Lösungsfreigaben verwenden <datum>|<name>
    treffer = katalog.find_placements("2026-12-03|ab-mult-loesung")
    assert [r.placement.material_id for r in treffer] == [LOESUNG]
    assert katalog.find_placements("") == []


def test_doppelte_schluessel_in_einem_bereich():
    manifest = {"schema": 1, "stunden": [{"id": "s", "uebungen": [
        {"set": "a", "url": "/apps/x.html"}, {"set": "a", "url": "/apps/y.html"}, {"set": "a b", "url": "/apps/z.html"}]}]}
    katalog, projektion = roundtrip(manifest)
    kennungen = [r.placement.placement_id for r in katalog.placement_refs()]
    assert kennungen[:2] == ["s:uebungen:a", "s:uebungen:a:2"] and kennungen[2].startswith("s:uebungen:h-")
    assert projektion == manifest


def test_stunde_finden():
    katalog, _ = roundtrip(MANIFEST)
    erste = katalog.collections[0]
    assert katalog.find_collections(ERSTE) == [erste]
    assert katalog.find_collections("std-bbbbbbbbbbbbbbbbbbbbbbbb") == [erste]
    assert katalog.find_collections("2026-12-04") == [katalog.collections[1]]
    assert katalog.find_collections("2026-12-03|unterricht/mathematik/klasse-05/x") == [erste]   # Hervorhebung
    assert katalog.find_collections("") == []


# --- Modell: Struktur und Unveränderlichkeit ------------------------------------------------

def _item(mid="doc:x", **extra):
    return {"material_id": mid, "category": "material", "versions": [{"version": "1"}], **extra}


def test_katalog_ist_tief_unveraenderlich():
    katalog, _ = roundtrip(MANIFEST)
    with pytest.raises(TypeError):
        del katalog.items[BLATT]
    assert not hasattr(katalog.items, "clear")
    with pytest.raises(TypeError):
        katalog.items[BLATT].props["neu"] = 1
    with pytest.raises(TypeError):
        katalog.collection(ERSTE).section("material").entries[1].attrs["name"] = "x"
    assert isinstance(katalog.items[BLATT].props["diagnose"], tuple)
    with pytest.raises(ValidationError):
        katalog.items[BLATT].title = "neu"


def test_kurs_mit_kapiteln():
    """Kurse ordnen Einsätze Kapiteln zu; Schema 1 kennt keine Kurse."""
    kurs = Catalog(scope="kurse", items={"h5p:oop": _item("h5p:oop", category="activity", player="h5p")},
                   collections=[{"collection_id": "oop-2026", "kind": "course", "title": "OOP", "sections": [
                       {"slug": "kap1", "title": "Klassen", "due": "2026-12-01", "entries": [
                           {"placement_id": "oop-2026:kap1:a1", "material_id": "h5p:oop"}]},
                       {"slug": "kap2", "title": "Objekte", "optional": True, "hidden": True}]}])
    assert kurs.find_placements("oop-2026:kap1:a1")[0].section.title == "Klassen"
    assert kurs.version_of(kurs.placement_refs()[0].placement).version == "1"
    assert to_manifest_v1(kurs)["stunden"] == []


@pytest.mark.parametrize("katalog", [
    # Einsatz auf unbekannten Inhalt
    dict(collections=[{"collection_id": "s", "kind": "lesson", "sections": [
        {"slug": "material", "entries": [{"placement_id": "p", "material_id": "fehlt"}]}]}]),
    # Einsatz auf unbekannte Version
    dict(items={"doc:x": _item()}, collections=[{"collection_id": "s", "kind": "lesson", "sections": [
        {"slug": "material", "entries": [{"placement_id": "p", "material_id": "doc:x", "version": "9"}]}]}]),
    # doppelte Einsatzkennung
    dict(items={"doc:x": _item()}, collections=[{"collection_id": "s", "kind": "lesson", "sections": [
        {"slug": "material", "entries": [{"placement_id": "p", "material_id": "doc:x"}]},
        {"slug": "foerder", "entries": [{"placement_id": "p", "material_id": "doc:x"}]}]}]),
    # doppelter Abschnitt
    dict(collections=[{"collection_id": "s", "kind": "lesson", "sections": [{"slug": "a"}, {"slug": "a"}]}]),
    # mehrdeutiger Alias
    dict(items={"doc:x": _item(), "doc:y": _item("doc:y", aliases=["doc:x"])}),
    # Schlüssel passt nicht zur ID
    dict(items={"doc:y": _item()}),
])
def test_modell_prueft_verweise(katalog):
    with pytest.raises(ValidationError):
        Catalog(scope="klasse-05", **katalog)


@pytest.mark.parametrize("item", [
    _item("../x"),
    _item(versions=[]),
    _item(versions=[{"version": "1"}, {"version": "1"}]),
    _item(versions=[{"version": "1", "files": [{"role": "pdf", "href": "a"}, {"role": "pdf", "href": "b"}]}]),
    _item(props={"x": float("nan")}),
])
def test_modell_prueft_inhalte(item):
    with pytest.raises(ValidationError):
        ContentItem(**item)


def test_ueberschneidende_angaben_werden_nicht_still_ueberschrieben():
    katalog = Catalog(scope="klasse-05", items={"doc:x": _item(title="Inhalt")},
                      collections=[{"collection_id": "s", "kind": "lesson", "sections": [
                          {"slug": "material", "entries": [
                              {"placement_id": "p", "material_id": "doc:x", "attrs": {"titel": "Einsatz"}}]}]}])
    with pytest.raises(ValueError, match="überschneiden"):
        placement_v1(katalog, "material", katalog.placement_refs()[0].placement)


def test_unbekannter_abschnitt_hat_keine_schema1_form():
    katalog = Catalog(scope="klasse-05", collections=[{"collection_id": "s", "kind": "lesson",
                                                       "sections": [{"slug": "kapitel"}]}])
    with pytest.raises(ValueError, match="Schema-1"):
        to_manifest_v1(katalog)


# --- Leser ---------------------------------------------------------------------------------

def _schreiben(root, scope, daten):
    (root / scope).mkdir(exist_ok=True)
    datei = root / scope / "manifest.json"
    datei.write_text(json.dumps(daten) if not isinstance(daten, str) else daten, encoding="utf-8")
    return datei


def test_webroot_leser(tmp_path, caplog):
    leser = WebrootCatalogReader(tmp_path)
    (tmp_path / "klasse-katalog").mkdir()
    datei = _schreiben(tmp_path, "klasse-05", MANIFEST)
    _schreiben(tmp_path, "klasse-06", '{"schema": 1, "stunden": [{"id": 7}]}')
    assert leser.scopes() == ["klasse-05", "klasse-06"]
    katalog = leser.catalog("klasse-05")
    assert katalog is not None and len(katalog.collections) == 2
    assert leser.catalog("klasse-05") is katalog                     # Cache
    assert leser.catalog("klasse-06") is None and "klasse-06" in caplog.text
    for scope in ("../klasse-05", "klasse-katalog", "", "klasse-07"):
        assert leser.catalog(scope) is None

    neu = copy.deepcopy(MANIFEST)
    neu["stunden"] = neu["stunden"][:1]
    datei.write_text(json.dumps(neu), encoding="utf-8")
    stat = datei.stat()
    os.utime(datei, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert len(leser.catalog("klasse-05").collections) == 1          # neuer Stand nach Veröffentlichung


def test_webroot_leser_folgt_keinem_symlink_nach_aussen(tmp_path):
    aussen = tmp_path / "aussen"
    aussen.mkdir()
    (aussen / "manifest.json").write_text(json.dumps(MANIFEST))
    root = tmp_path / "webroot"
    root.mkdir()
    (root / "klasse-05").symlink_to(aussen, target_is_directory=True)
    leser = WebrootCatalogReader(root)
    assert leser.scopes() == []
    assert leser.catalog("klasse-05") is None


def test_manifest_v1_liefert_eigene_kopien(tmp_path):
    from classroom_core.stats import load_manifest
    _schreiben(tmp_path, "klasse-05", MANIFEST)
    eins = load_manifest(tmp_path, "klasse-05")
    assert eins == MANIFEST
    eins["stunden"][0]["material"][0]["diagnose"].clear()
    eins["stunden"].clear()
    assert load_manifest(tmp_path, "klasse-05") == MANIFEST
    assert webroot_reader(tmp_path) is webroot_reader(str(tmp_path) + "/")


@pytest.mark.parametrize("inhalt, katalog_da", [
    (MANIFEST, True),
    ({"schema": 1, "stunden": [{"id": "a"}, {"id": "a"}]}, False),          # doppelte Kennung
    ({"schema": 1, "klasse": "klasse-06", "stunden": []}, False),           # fremde Klasse
    ({"schema": 1, "stunden": [{"id": "mit leerzeichen"}]}, False),         # nicht darstellbare Kennung
])
def test_load_manifest_unveraendert_auch_ohne_katalog(tmp_path, caplog, inhalt, katalog_da):
    """Golden Master: load_manifest liefert genau den Dateiinhalt wie vor der Umstellung."""
    from classroom_core.stats import load_manifest
    _schreiben(tmp_path, "klasse-05", inhalt)
    assert load_manifest(tmp_path, "klasse-05") == inhalt
    assert (WebrootCatalogReader(tmp_path).catalog("klasse-05") is not None) == katalog_da
    assert katalog_da or "klasse-05" in caplog.text


@pytest.mark.parametrize("inhalt", ['{"schema": 2, "stunden": []}', "[]", "kein json", '{"stunden": []}'])
def test_load_manifest_lehnt_fremde_dateien_ab(tmp_path, inhalt):
    from classroom_core.stats import load_manifest
    _schreiben(tmp_path, "klasse-05", inhalt)
    assert load_manifest(tmp_path, "klasse-05") is None
    assert WebrootCatalogReader(tmp_path).catalog("klasse-05") is None


def test_abweichende_projektion_faellt_auf_datei_zurueck(tmp_path, caplog, monkeypatch):
    import classroom_core.catalog.reader as reader
    monkeypatch.setattr(reader, "to_manifest_v1", lambda katalog: {"schema": 1, "stunden": []})
    _schreiben(tmp_path, "klasse-05", MANIFEST)
    leser = WebrootCatalogReader(tmp_path)
    assert leser.catalog("klasse-05") is None
    assert leser.manifest_v1("klasse-05") == MANIFEST
    assert "weicht" in caplog.text
