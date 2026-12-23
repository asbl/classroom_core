import json

from classroom_core.catalog import Catalog
from classroom_core.catalog.outline import public_outline


def _item(material_id, title, *, kind="worksheet", visibility="public"):
    return {
        "material_id": material_id,
        "category": "material",
        "kind": kind,
        "title": title,
        "subject": "mathe",
        "topic": "Addition",
        "visibility": visibility,
        "versions": [{"version": "v1"}],
        "props": {"geheim": "GEHEIM_PROP"},
    }


def test_outline_ist_allowlist_und_filtert_sensible_inhalte():
    catalog = Catalog.model_validate({
        "schema": "classroom.catalog/1",
        "scope": "klasse-05",
        "items": {
            "doc:public": _item("doc:public", "Arbeitsblatt"),
            "doc:teacher": _item("doc:teacher", "INTERN_TITEL", visibility="teacher"),
            "doc:solution": _item("doc:solution", "LOESUNG_TITEL", kind="loesung"),
        },
        "collections": [
            {
                "collection_id": "lesson-1",
                "kind": "lesson",
                "title": "Öffentliche Stunde",
                "date": "2026-12-21",
                "topic": "Rechnen",
                "sections": [
                    {
                        "slug": "material",
                        "title": "Material",
                        "entries": [
                            {"placement_id": "p-public", "material_id": "doc:public",
                             "attrs": {"titel": "Variante", "url": "GEHEIM_URL.pdf"}},
                            {"placement_id": "p-teacher", "material_id": "doc:teacher"},
                            {"placement_id": "p-solution", "material_id": "doc:solution"},
                        ],
                    },
                    {
                        "slug": "hidden",
                        "title": "HIDDEN_TITEL",
                        "hidden": True,
                        "entries": [{"placement_id": "p-hidden", "material_id": "doc:public"}],
                    },
                    {
                        "slug": "GEHEIM_SLUG",
                        "entries": [{"placement_id": "p-ohne-titel", "material_id": "doc:public"}],
                    },
                ],
            },
            {
                "collection_id": "lesson-intern",
                "kind": "lesson",
                "title": "INTERN_STUNDE",
                "sections": [{"slug": "material", "entries": [
                    {"placement_id": "p-intern", "material_id": "doc:teacher"},
                ]}],
            },
            {
                "collection_id": "lesson-hidden",
                "kind": "lesson",
                "title": "HIDDEN_COLLECTION",
                "sections": [{"slug": "hidden", "hidden": True, "entries": [
                    {"placement_id": "p-hidden-collection", "material_id": "doc:public"},
                ]}],
            },
            {
                "collection_id": "lesson-empty",
                "kind": "lesson",
                "title": "EMPTY_COLLECTION",
                "sections": [],
            },
            {
                "collection_id": "course-1",
                "kind": "course",
                "title": "Öffentlicher Kurs",
                "sections": [{"slug": "kapitel", "title": "Kapitel", "entries": [
                    {"placement_id": "p-course", "material_id": "doc:public"},
                ]}],
            },
        ],
    })

    outline = public_outline(catalog)
    assert [collection["title"] for collection in outline] == ["Öffentliche Stunde", "Öffentlicher Kurs"]
    assert outline[0]["sections"][1]["title"] == "Abschnitt"
    entry = outline[0]["sections"][0]["entries"][0]
    assert entry == {
        "title": "Variante",
        "kind": "worksheet",
        "subject": "mathe",
        "topic": "Addition",
    }
    serialized = json.dumps(outline, ensure_ascii=False)
    for marker in ("GEHEIM", "INTERN", "LOESUNG", "HIDDEN", "EMPTY", "doc:", "p-public", ".pdf"):
        assert marker not in serialized

    verboten = {"material_id", "placement_id", "href", "files", "props", "attrs", "legacy_v1",
                "sha256", "entry", "url", "pdf", "quelle", "group", "unit"}
    def pruefe(wert):
        if isinstance(wert, dict):
            assert not verboten.intersection(wert)
            for kind in wert.values():
                pruefe(kind)
        elif isinstance(wert, list):
            for kind in wert:
                pruefe(kind)
    pruefe(outline)


def test_outline_leere_nach_filter():
    catalog = Catalog.model_validate({
        "scope": "klasse-05",
        "items": {"doc:teacher": _item("doc:teacher", "Intern", visibility="teacher")},
        "collections": [{
            "collection_id": "lesson-1",
            "kind": "lesson",
            "title": "Intern",
            "sections": [{"slug": "material", "entries": [
                {"placement_id": "p1", "material_id": "doc:teacher"},
            ]}],
        }],
    })
    assert public_outline(catalog) == []


def test_wiederverwendete_pdf_pro_einsatz_anzeigen():
    from classroom_core.catalog import from_manifest_v1, to_manifest_v1

    uses = [("Blatt", "worksheet", "unterricht"), ("Hilfe", "worksheet", "foerder"),
            ("Intern", "loesung", "unterricht"), ("Folien", "presentation", "unterricht")]
    manifest = {"schema": 1, "stunden": [
        {"datum": f"2026-03-0{i}", "id": f"s{i}", "material": [
            {"name": "doc", "titel": title, "kind": kind, "rolle": role, "pdf": "docs/doc.pdf"}]}
        for i, (title, kind, role) in enumerate(uses, 1)
    ]}
    catalog = from_manifest_v1(manifest, "klasse-05")
    outline = public_outline(catalog)
    entries = [lesson["sections"][0]["entries"][0] for lesson in outline]
    assert [(e["title"], e.get("display")) for e in entries] == [
        ("Blatt", None), ("Hilfe", "support"), ("Folien", "slides")]
    assert to_manifest_v1(catalog) == manifest


def test_einsatzabweichungen_koennen_loesungen_nicht_freigeben():
    catalog = Catalog.model_validate({
        "scope": "klasse-05",
        "items": {"doc": _item("doc", "Intern", kind="loesung")},
        "collections": [{"collection_id": "s1", "kind": "lesson", "sections": [
            {"slug": "material", "entries": [{"placement_id": "p1", "material_id": "doc"}]}
        ]}],
        "legacy_v1": {"overrides": {"p1": {"titel": "Kein Blatt", "kind": "worksheet"}}},
    })
    assert public_outline(catalog) == []
