"""Kursraum-Export -> classroom.catalog/1, einschließlich Grenzfällen."""

import copy
import json

import pytest

from classroom_core.catalog import Catalog, from_course_preview, to_manifest_v1

HASH = "a" * 64
REVISION = "c" * 64
FINGERPRINT = "d" * 64
EXTERNAL = "lernapp:a1_plaettchenfeld"


def _activity(identifier, *, player="h5p", ref="", title=None, position=0, kind=None):
    return {
        "position": position,
        "identifier": identifier,
        "title": title or identifier,
        "kind": kind or player,
        "player": player,
        "ref": ref,
        "package": ({"href": f"h5p/kap1/{identifier}.h5p", "sha256": HASH, "bytes": 123}
                    if player == "h5p" else None),
    }


def _chapter(position, slug, activities, **extra):
    return {
        "position": position,
        "slug": slug,
        "title": f"Kapitel {slug}",
        "due_date": "",
        "optional": False,
        "hidden": False,
        "synced": True,
        "source": f"chapters/{slug}/content.mdx",
        "source_missing": False,
        "activities": activities,
        **extra,
    }


def _payload():
    # Absichtlich nicht in Positionsreihenfolge: der Katalog sortiert kanonisch.
    return {
        "schema": "h5p-courses.preview/1",
        "producer": "h5p-courses",
        "course": {
            "slug": "oop-2026",
            "title": "OOP 2026",
            "revision": REVISION,
            "source_fingerprint": FINGERPRINT,
            "chapters": [
                _chapter(1, "kap2", [
                    _activity("app2", player="lernapp", ref=EXTERNAL, title="App", kind="lernapp"),
                ], due_date="2027-02-01", optional=True, hidden=True, synced=False),
                _chapter(0, "kap1", [
                    _activity("a1", title="Erste Aufgabe", kind="python"),
                    _activity("app1", player="lernapp", ref=EXTERNAL, title="App", kind="lernapp", position=1),
                ], due_date="2027-01-01"),
            ],
        },
    }


def _find_activity(payload, identifier):
    return next(activity for chapter in payload["course"]["chapters"]
                for activity in chapter["activities"] if activity["identifier"] == identifier)


def test_kursraum_export_wird_katalog():
    catalog = from_course_preview(_payload())
    course = catalog.collections[0]
    assert catalog.scope == "kurse"
    assert course.kind == "course" and course.collection_id == "oop-2026"
    assert [section.slug for section in course.sections] == ["kap1", "kap2"]
    assert course.sections[0].due == "2027-01-01"
    assert course.sections[1].optional is True and course.sections[1].hidden is True
    assert course.sections[1].props["h5p-courses"]["synced"] is False
    assert course.props["h5p-courses"]["revision"] == REVISION

    h5p = catalog.items["h5p:oop-2026:a1"]
    assert h5p.player == "h5p" and h5p.kind == "python"
    assert h5p.current.version == HASH and h5p.current.sha256 == HASH
    assert h5p.current.revision is None       # Paketversion bleibt bei neuer Kursrevision unverändert
    assert h5p.current.file("h5p") == "h5p/kap1/a1.h5p"
    assert h5p.current.entry == "h5p/kap1/a1.h5p"
    placement = course.sections[0].entries[0]
    assert placement.placement_id == "oop-2026:kap1:a1"
    assert placement.version == HASH
    assert catalog.find_placements("a1")[0].placement == placement

    external = catalog.items[EXTERNAL]
    assert external.player == "lernapp" and external.current.sha256 is None
    assert external.current.props["h5p-courses"]["unresolved"] is True
    assert len(catalog.placements(EXTERNAL)) == 2
    assert all(ref.placement.version is None for ref in catalog.placements(EXTERNAL))
    assert to_manifest_v1(catalog) == {"schema": 1, "stunden": []}


def test_katalog_json_roundtrip_und_keine_serverpfade():
    catalog = from_course_preview(_payload())
    serialized = catalog.model_dump_json(by_alias=True)
    assert Catalog.model_validate_json(serialized) == catalog
    assert "/home/" not in serialized and "course_dir" not in serialized
    assert json.loads(serialized)["collections"][0]["sections"][0]["props"]["h5p-courses"]["source"] == (
        "chapters/kap1/content.mdx"
    )
    with pytest.raises(TypeError):
        catalog.collections[0].sections[0].props["neu"] = True


def test_externe_varianten_bleiben_am_einsatz():
    payload = _payload()
    _find_activity(payload, "app2")["title"] = "App in anderer Variante"
    catalog = from_course_preview(payload)
    external = catalog.items[EXTERNAL]
    assert external.title is None                 # kein stiller Überschreib-Konflikt
    assert len(catalog.placements(EXTERNAL)) == 2
    titles = {ref.placement.attrs["h5p-courses"]["title"] for ref in catalog.placements(EXTERNAL)}
    assert titles == {"App", "App in anderer Variante"}


def test_materialreferenzen_werden_nicht_normalisiert():
    payload = _payload()
    for chapter in payload["course"]["chapters"]:
        for activity in chapter["activities"]:
            if activity["player"] != "h5p":
                activity["ref"] = "mathe:a1_plaettchenfeld"
    catalog = from_course_preview(payload)
    assert "mathe:a1_plaettchenfeld" in catalog.items
    assert EXTERNAL not in catalog.items
    assert len(catalog.placements("mathe:a1_plaettchenfeld")) == 2


def test_fehlende_kapitel_und_pakete_werden_abgelehnt():
    payload = _payload()
    _find_activity(payload, "a1")["package"] = None
    with pytest.raises(ValueError, match="H5P-Aktivität ohne Paket"):
        from_course_preview(payload)

    payload = _payload()
    payload["course"]["chapters"][0]["source_missing"] = True
    with pytest.raises(ValueError, match="Kapitelquelle fehlt"):
        from_course_preview(payload)


def test_pfade_und_unbekannte_felder_werden_abgelehnt():
    payload = _payload()
    _find_activity(payload, "a1")["package"]["href"] = "/tmp/a1.h5p"
    with pytest.raises(ValueError, match="relativer Pfad"):
        from_course_preview(payload)

    payload = _payload()
    _find_activity(payload, "a1")["package"]["href"] = "h5p/%2e%2e/a1.h5p"
    with pytest.raises(ValueError, match="relativer Pfad"):
        from_course_preview(payload)

    payload = _payload()
    payload["course"]["chapters"][0]["source"] = "../geheim.mdx"
    with pytest.raises(ValueError, match="relativer Pfad"):
        from_course_preview(payload)

    payload = _payload()
    payload["course"]["intern"] = "nicht übernehmen"
    with pytest.raises(ValueError, match="Unbekannte Felder"):
        from_course_preview(payload)


def test_doppelte_ids_und_widersprüchliche_referenzen_werden_abgelehnt():
    payload = _payload()
    duplicate = copy.deepcopy(_find_activity(payload, "app1"))
    duplicate["position"] = 4
    payload["course"]["chapters"][0]["activities"].append(duplicate)
    with pytest.raises(ValueError, match="mehrfach verwendet"):
        from_course_preview(payload)

    payload = _payload()
    _find_activity(payload, "app2")["player"] = "anderer-player"
    with pytest.raises(ValueError, match="widersprüchliche Player"):
        from_course_preview(payload)


def test_schema1_projektion_verlässt_keine_section_angaben():
    catalog = Catalog(scope="klasse-05", collections=[{
        "collection_id": "std-1", "kind": "lesson",
        "sections": [{"slug": "material", "props": {"intern": True}}],
    }])
    with pytest.raises(ValueError, match="Abschnittsangaben"):
        to_manifest_v1(catalog)


def test_outline_zeigt_einsatzbezogene_titel():
    from classroom_core.catalog.outline import public_outline
    payload = _payload()
    _find_activity(payload, "app1")["title"] = "Brüche"
    _find_activity(payload, "app2")["title"] = "Verborgen"
    outline = public_outline(from_course_preview(payload))
    assert outline[0]["sections"][0]["entries"][1]["title"] == "Brüche"
    assert "Verborgen" not in str(outline)
