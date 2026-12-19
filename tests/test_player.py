import json

import pytest

from classroom_core.player import Event, Launch, accept_event, start_player

V = "classroom.player/1"


def launch(player="quiz", capabilities=("scoring", "completion"), version="1", digest="a" * 64):
    ref = dict(material_id="oop", version="1", sha256="a" * 64)
    return Launch.model_validate_json(json.dumps(dict(
        protocol=V, attempt_id="try-1",
        activity=dict(activity_id="lesson-1", material=ref),
        material=dict(protocol=V, ref=dict(ref, version=version, sha256=digest), player=player,
                      title="Objekte", capabilities=capabilities),
    )))


def message(data, **changes):
    body = dict(protocol=V, attempt_id="try-1", event_id="e1", data=data)
    return json.dumps(body | changes).encode()


def test_player_roundtrip():
    class Quiz:
        def start(self, context, emit):
            self.emit = emit
            emit(message(dict(type="scored", earned=2, maximum=3)))

        def stop(self):
            self.emit = None

    context = launch()
    assert Launch.model_validate_json(context.model_dump_json()) == context
    events = []
    player = start_player(context, {"quiz": Quiz}, events.append)
    assert events[0].data.earned == 2
    with pytest.raises(ValueError):
        player.emit(message(dict(type="submitted")))
    assert len(events) == 1
    player.stop()


def test_document_without_score():
    context = launch("document", ["completion"])
    event = accept_event(context, message(dict(type="completed")))
    assert event.data.passed is None
    assert Event.model_validate_json(event.model_dump_json()) == event
    with pytest.raises(ValueError, match="scoring"):
        accept_event(context, message(dict(type="scored", earned=1, maximum=1)))
    with pytest.raises(KeyError):
        start_player(context, {}, lambda event: None)


def test_pinned_version():
    with pytest.raises(ValueError, match="Materialversion"):
        launch(version="2")
    with pytest.raises(ValueError, match="Materialversion"):
        launch(digest="b" * 64)


@pytest.mark.parametrize("changes", [
    {"attempt_id": "try-2"}, {"protocol": "classroom.player/2"},
    {"event_id": ""}, {"learner": "unexpected"},
])
def test_invalid_context(changes):
    with pytest.raises(ValueError):
        accept_event(launch(), message(dict(type="started"), **changes))


@pytest.mark.parametrize("data", [
    dict(type="scored", earned=2, maximum=1), dict(type="scored", earned=0, maximum=0),
    dict(type="scored", earned=True, maximum=1), dict(type="progressed", fraction=1.1),
    dict(type="progressed", fraction=float("nan")), dict(type="completed", passed="yes"),
    dict(type="answered", item_id="x", answer="raw"), dict(type="unknown"),
])
def test_malformed_payload(data):
    with pytest.raises(ValueError):
        Event.model_validate_json(message(data))


@pytest.mark.parametrize("data,capability", [
    (dict(type="progressed", fraction=0.5), "progress"),
    (dict(type="answered", item_id="q1"), "answers"),
    (dict(type="suspended"), "resume"), (dict(type="resumed"), "resume"),
    (dict(type="submitted"), "submission"),
])
def test_capabilities(data, capability):
    assert accept_event(launch(capabilities=[capability]), message(data)).data.type == data["type"]
    with pytest.raises(ValueError, match=capability):
        accept_event(launch(), message(data))
