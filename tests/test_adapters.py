import json

import pytest

from classroom_core.player import (
    LEGACY_CAPABILITIES,
    PLAYER_LEGACY,
    LegacyLernappPlayer,
    legacy_material,
    translate_legacy,
)
from classroom_core.player import Launch, start_player

V = "classroom.player/1"
DIGEST = "a" * 64


def launch(capabilities=LEGACY_CAPABILITIES):
    material = legacy_material("mathe:a1_plaettchenfeld", "1", DIGEST, "Plättchenfeld", frozenset(capabilities))
    ref = material.ref.model_dump()
    return Launch.model_validate_json(json.dumps(dict(
        protocol=V, attempt_id="try-1",
        activity=dict(activity_id="lesson-1", material=ref),
        material=dict(protocol=V, ref=ref, player=PLAYER_LEGACY,
                      title="Plättchenfeld", capabilities=sorted(material.capabilities)),
    )))


def ggs_result(**changes):
    body = dict(type="ggs-lernapp-result", version=1, app="a1", mode="blitz", level=4,
                correct=7, total=8, withHelp=1, errors={"RECHENFEHLER": 1}, durationMs=95000)
    return json.dumps(body | changes)


def report_event(type_, data, event_id="eabc123xyz", **changes):
    body = dict(v=1, id=event_id, ts=1700000000, type=type_, data=data)
    return json.dumps(body | changes)


def test_legacy_material():
    material = legacy_material("informatik:i1_sortieren", "3", DIGEST, "Sortierverfahren")
    assert material.player == PLAYER_LEGACY
    assert material.capabilities == LEGACY_CAPABILITIES
    assert type(material.model_validate_json(material.model_dump_json())) is type(material)


def test_ggs_result_mapping():
    events = translate_legacy(ggs_result(), "try-1")
    assert [e.data.type for e in events] == ["scored", "completed"]
    scored, completed = events
    assert (scored.data.earned, scored.data.maximum) == (7, 8)
    assert completed.data.passed is None
    assert scored.event_id.endswith("-scored") and completed.event_id.endswith("-completed")
    assert scored.attempt_id == "try-1"
    # identische Nachricht -> identische Event-IDs (Dedup bei erneuter Zustellung)
    again = translate_legacy(ggs_result(), "try-1")
    assert [e.event_id for e in again] == [e.event_id for e in events]
    other = translate_legacy(ggs_result(correct=6), "try-1")
    assert other[0].event_id != scored.event_id


@pytest.mark.parametrize("changes", [
    dict(total=0), dict(correct=9), dict(correct=7, withHelp=2), dict(version=2),
    dict(type="anderes"), dict(correct="7"), dict(durationMs=-1),
])
def test_ggs_result_invalid(changes):
    with pytest.raises(ValueError):
        translate_legacy(ggs_result(**changes), "try-1")


def test_ggs_result_ignores_extra_fields():
    events = translate_legacy(ggs_result(neu="feld"), "try-1")
    assert events[0].data.type == "scored"


def test_report_task_maps_to_answered_only():
    raw = report_event("task", dict(t=1700000000, app="i1", mode="bubble", level=1, task="bubble-3",
                                     q="…", answer=["falsch", "richtig"], ok=True, tries=2,
                                     hint=0, ms=4000, err=[], c="bubble"))
    events = translate_legacy(raw, "try-1")
    assert len(events) == 1
    event = events[0]
    assert event.data.type == "answered"
    assert event.data.item_id == "bubble-3"
    assert event.event_id == "eabc123xyz"          # Legacy-ID bleibt erhalten
    assert set(event.data.model_dump()) == {"type", "item_id"}   # keine Rohantwort im Event
    assert "falsch" not in event.model_dump_json()                  # Rohantwort verlässt den Adapter nicht


def test_report_round_mapping():
    raw = report_event("round", dict(correct=6, total=8, withHelp=2, durationMs=60000, pct=75, stars=2, repeats=3))
    events = translate_legacy(raw, "try-1")
    assert [e.data.type for e in events] == ["scored", "completed"]
    assert (events[0].data.earned, events[0].data.maximum) == (6, 8)
    assert events[1].data.passed is None
    assert events[0].event_id == "eabc123xyz-scored"


def test_report_bad_legacy_id_falls_back_to_hash():
    raw = report_event("task", dict(task="bubble-3", ok=True), event_id="kein id!")
    event = translate_legacy(raw, "try-1")[0]
    assert len(event.event_id) == 32 and all(c in "0123456789abcdef" for c in event.event_id)


@pytest.mark.parametrize("raw", [
    "kein json", "[1, 2]", "{}",
    json.dumps(dict(v=1, id="e1", ts=1, type="session", data={})),
    json.dumps(dict(v=2, id="e1", ts=1, type="round", data=dict(correct=1, total=1, withHelp=0, durationMs=1))),
    report_event("round", dict(correct=5, total=4, withHelp=0, durationMs=1)),
    report_event("task", dict(ok=True)),            # ohne task-Key
])
def test_translate_rejects(raw):
    with pytest.raises(ValueError):
        translate_legacy(raw, "try-1")


def test_player_roundtrip():
    events = []
    player = start_player(launch(), {PLAYER_LEGACY: LegacyLernappPlayer}, events.append)
    assert [e.data.type for e in events] == ["started"]
    player.receive_legacy(ggs_result())
    player.receive_legacy(report_event("task", dict(task="a1-2", ok=True)))
    player.receive_legacy(report_event("round", dict(correct=8, total=8, withHelp=0, durationMs=1)))
    assert [e.data.type for e in events] == ["started", "scored", "completed", "answered", "scored", "completed"]
    assert all(e.attempt_id == "try-1" for e in events)
    player.stop()
    with pytest.raises(RuntimeError):
        player.receive_legacy(ggs_result())


def test_player_rejects_foreign_material():
    material = legacy_material("x", "1", DIGEST, "X")
    ref = material.ref.model_dump()
    context = Launch.model_validate_json(json.dumps(dict(
        protocol=V, attempt_id="try-1",
        activity=dict(activity_id="a", material=ref),
        material=dict(protocol=V, ref=ref, player="quiz", title="X", capabilities=["scoring"]),
    )))
    with pytest.raises(ValueError, match="Player passt nicht"):
        LegacyLernappPlayer().start(context, lambda raw: None)


@pytest.mark.parametrize("capability,raw", [
    ("answers", report_event("task", dict(task="a1-2", ok=True))),
    ("scoring", ggs_result()),
    ("completion", ggs_result()),
])
def test_capability_enforced(capability, raw):
    caps = LEGACY_CAPABILITIES - {capability}
    events = []
    player = start_player(launch(caps), {PLAYER_LEGACY: LegacyLernappPlayer}, events.append)
    with pytest.raises(ValueError, match=capability):
        player.receive_legacy(raw)
    player.stop()


def xapi(verb, object_id="https://h5p.test/content/aufgabe-3", result=None, sid="550e8400-e29b-41d4-a716-446655440000", **extra):
    body = dict(id=sid, verb={"id": f"http://adlnet.gov/expapi/verbs/{verb}"},
                object={"id": object_id}, **({"result": result} if result is not None else {}))
    return body | extra


def test_xapi_verb_mapping():
    from classroom_core.player import translate_xapi
    ev = translate_xapi(xapi("answered"), "try-1")
    assert ev[0].data.type == "answered" and ev[0].data.item_id == "aufgabe-3"
    assert ev[0].event_id == "550e8400-e29b-41d4-a716-446655440000"
    ev = translate_xapi(xapi("scored", result={"score": {"raw": 2, "max": 3, "scaled": 0.66}}), "try-1")
    assert ev[0].data.type == "scored" and (ev[0].data.earned, ev[0].data.maximum) == (2.0, 3.0)
    ev = translate_xapi(xapi("completed", result={"success": True, "score": {"raw": 3, "max": 3}}), "try-1")
    assert [e.data.type for e in ev] == ["scored", "completed"] and ev[1].data.passed is True
    assert translate_xapi(xapi("passed"), "try-1")[0].data.passed is True
    assert translate_xapi(xapi("failed"), "try-1")[0].data.passed is False
    ev = translate_xapi(xapi("progressed", result={"score": {"scaled": 0.5}}), "try-1")
    assert ev[0].data.type == "progressed" and ev[0].data.fraction == 0.5
    assert translate_xapi(xapi("suspended"), "try-1")[0].data.type == "suspended"
    assert translate_xapi(xapi("resumed"), "try-1")[0].data.type == "resumed"
    assert translate_xapi(xapi("submitted"), "try-1")[0].data.type == "submitted"


def test_xapi_ignored_and_rejected():
    from classroom_core.player import translate_xapi
    assert translate_xapi(xapi("attempted"), "try-1") == []
    assert translate_xapi(xapi("interacted"), "try-1") == []
    with pytest.raises(ValueError):
        translate_xapi(xapi("scored", result={"score": {"raw": 1}}), "try-1")   # kein Maximum
    with pytest.raises(ValueError):
        translate_xapi(xapi("progressed"), "try-1")                            # kein Fortschritt
    with pytest.raises(ValueError):
        translate_xapi(xapi("wat"), "try-1")
    with pytest.raises(ValueError):
        translate_xapi({"verb": {"id": "http://adlnet.gov/expapi/verbs/answered"}}, "try-1")  # ohne Objekt
    # Statement-ID nicht Identifier-konform -> Hash als event_id
    ev = translate_xapi(xapi("submitted", sid="kein id!"), "try-1")
    assert len(ev[0].event_id) == 32


def test_h5p_material_capabilities():
    from classroom_core.player import H5P_CAPABILITIES, PLAYER_H5P, h5p_material
    m = h5p_material("h5p:oop-2026", "1", "b" * 64, "OOP 2026")
    assert m.player == PLAYER_H5P
    assert {"progress", "resume", "submission"} <= m.capabilities
    assert m.capabilities == H5P_CAPABILITIES


def test_xapi_extensions_falscher_typ_crashfrei():
    from classroom_core.player import translate_xapi
    # extensions als Liste darf nicht crashen, sondern ablehnen
    with pytest.raises(ValueError):
        translate_xapi(dict(id="s1", verb={"id": "http://adlnet.gov/expapi/verbs/progressed"},
                            object={"id": "https://x/y"}, result={"extensions": ["kaputt"]}), "try-1")
