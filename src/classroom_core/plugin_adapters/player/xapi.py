"""H5P als nativer Player (Phase 4): xAPI-Statements in Vertrags-Events übersetzen.

H5P-Kurse sind Materialien mit Player `h5p` und den Fähigkeiten `progress`, `answers`,
`scoring`, `resume`, `completion`, `submission`. Verben ohne Entsprechung
(attempted, interacted) werden ignoriert, Unbekanntes abgelehnt. event_id ist die
Statement-ID (Dedup bei erneuter Zustellung).
"""

import hashlib
import json
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from ._shared import _ID_ADAPTER, canonical, content_id, event, legacy_id
from ...player.contract import Capability, Event, Material, MaterialRef

PLAYER_H5P = "h5p"
"""Player-Name für H5P-Kurse: nativ, spricht xAPI und wird in Vertrags-Events übersetzt."""

H5P_CAPABILITIES: frozenset[Capability] = frozenset(
    {"progress", "answers", "scoring", "resume", "completion", "submission"})
"""Was H5P liefern kann: Fortschritt, Antworten, Wertung, Unterbrechung, Abgabe, Abschluss."""

_XAPI_IGNORED = {"attempted", "interacted"}
"""xAPI-Verben ohne Entsprechung im Vertrag: werden nicht übersetzt, aber auch nicht abgelehnt."""


def h5p_material(
    material_id: str,
    version: str,
    sha256: str,
    title: str,
    capabilities: frozenset[Capability] = H5P_CAPABILITIES,
) -> Material:
    """Materialbeschreibung für einen H5P-Kurs."""
    return Material(
        protocol="classroom.player/1",
        ref=MaterialRef(material_id=material_id, version=version, sha256=sha256),
        player=PLAYER_H5P,
        title=title,
        capabilities=capabilities,
    )


def _xapi_verb(statement: dict) -> str:
    verb = statement.get("verb")
    if not isinstance(verb, dict) or not isinstance(verb.get("id"), str):
        raise ValueError("xAPI-Statement ohne Verb-ID")
    return verb["id"].rsplit("/", 1)[-1].split("?", 1)[0].lower()


def _xapi_item_id(statement: dict) -> str:
    obj = statement.get("object")
    object_id = obj.get("id") if isinstance(obj, dict) else None
    if not isinstance(object_id, str) or not object_id:
        raise ValueError("xAPI-Statement ohne Objekt-ID")
    name = urlsplit(object_id).path.rsplit("/", 1)[-1] or object_id
    try:
        return _ID_ADAPTER.validate_python(name)
    except ValidationError:
        return hashlib.sha256(object_id.encode("utf-8")).hexdigest()[:32]


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def translate_xapi(statement: dict, attempt_id: str) -> list[Event]:
    """Übersetzt ein H5P-xAPI-Statement in Vertrags-Events (Player `h5p`).

    Verben: answered, scored, completed, passed, failed, progressed, suspended,
    resumed, submitted.
    """
    if isinstance(statement, (str, bytes)):
        try:
            statement = json.loads(statement)
        except (ValueError, RecursionError) as exc:
            raise ValueError("xAPI-Statement ist kein JSON") from exc
    if not isinstance(statement, dict):
        raise ValueError("xAPI-Statement ist kein JSON-Objekt")
    raw = canonical(json.dumps(statement, sort_keys=True, ensure_ascii=False))
    sid = statement.get("id")
    event_id = legacy_id(sid, raw) if isinstance(sid, str) and sid else content_id(raw)
    verb = _xapi_verb(statement)
    if verb in _XAPI_IGNORED:
        return []
    result = statement.get("result") if isinstance(statement.get("result"), dict) else {}
    score = result.get("score") if isinstance(result.get("score"), dict) else {}
    raw_score, maximum, scaled = _num(score.get("raw")), _num(score.get("max")), _num(score.get("scaled"))
    events: list[Event] = []
    if verb == "answered":
        events.append(event(attempt_id, event_id, {"type": "answered", "item_id": _xapi_item_id(statement)}))
    elif verb == "scored":
        if maximum is None or maximum <= 0:
            raise ValueError("scored ohne gültiges Maximum")
        earned = raw_score if raw_score is not None else (scaled * maximum if scaled is not None else 0.0)
        events.append(event(attempt_id, f"{event_id}-scored",
                            {"type": "scored", "earned": earned, "maximum": maximum}))
    elif verb == "completed":
        if maximum is not None and maximum > 0:
            earned = raw_score if raw_score is not None else (scaled * maximum if scaled is not None else 0.0)
            events.append(event(attempt_id, f"{event_id}-scored",
                                {"type": "scored", "earned": earned, "maximum": maximum}))
        passed = None
        if result.get("success") is True or (scaled is not None and scaled >= 0.999):
            passed = True
        elif result.get("success") is False or scaled is not None:
            passed = False
        events.append(event(attempt_id, f"{event_id}-completed", {"type": "completed", "passed": passed}))
    elif verb == "passed":
        events.append(event(attempt_id, event_id, {"type": "completed", "passed": True}))
    elif verb == "failed":
        events.append(event(attempt_id, event_id, {"type": "completed", "passed": False}))
    elif verb == "progressed":
        extensions = result.get("extensions")
        fraction = scaled if scaled is not None else (
            _num(extensions.get("https://h5p.org/x-api/progress")) if isinstance(extensions, dict) else None)
        if fraction is None or not 0 <= fraction <= 1:
            raise ValueError("progressed ohne gültigen Fortschritt")
        events.append(event(attempt_id, event_id, {"type": "progressed", "fraction": fraction}))
    elif verb == "suspended":
        events.append(event(attempt_id, event_id, {"type": "suspended"}))
    elif verb == "resumed":
        events.append(event(attempt_id, event_id, {"type": "resumed"}))
    elif verb == "submitted":
        events.append(event(attempt_id, event_id, {"type": "submitted"}))
    else:
        raise ValueError(f"Unbekanntes xAPI-Verb {verb!r}")
    return events
