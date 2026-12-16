"""Adapter für bestehende HTML-Lernapps (Mathe- und Informatik-Apps) an den Player-Vertrag v1.

Die bestehenden Apps bleiben unverändert. Dieser Adapter übersetzt ihre beiden
Wire-Formate in classroom.player/1-Ereignisse:

- Mathe-Apps senden am Rundenende eine postMessage `ggs-lernapp-result`
  (core/embed.js): {type, version:1, app, mode, level, correct, total,
  withHelp, errors, durationMs}. Daraus werden `scored` und `completed`.
- Informatik-Apps melden über report.js an POST /api/events: task-Events
  {v:1, id, ts, type:"task", data:{task, answer, ...}} und round-Events
  {v:1, id, ts, type:"round", data:{correct, total, withHelp, ...}}.
  Daraus werden `answered` (nur item_id; Rohantworten werden verworfen) sowie
  `scored` und `completed`.

Legacy-Materialien kennen keine Bestehensgrenze, daher ist `passed` immer None.
"""

import hashlib
import json
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from .player import Capability, Event, Identifier, Launch, Material, MaterialRef

PLAYER_LEGACY = "lernapp"
"""Player-Name für bestehende HTML-Lernapps, die in einem iframe laufen."""

PLAYER_H5P = "h5p"
"""Player-Name für H5P-Kurse (Phase 4): nativ, spricht xAPI und wird in Vertrags-Events übersetzt."""

LEGACY_CAPABILITIES: frozenset[Capability] = frozenset({"answers", "scoring", "completion"})
"""Was bestehende Lernapps liefern: Antwortkennungen, Rundenwertung, Abschluss."""

H5P_CAPABILITIES: frozenset[Capability] = frozenset(
    {"progress", "answers", "scoring", "resume", "completion", "submission"})
"""Was H5P liefern kann: Fortschritt, Antworten, Wertung, Unterbrechung, Abgabe, Abschluss."""

_LEGACY_RESULT_TYPE = "ggs-lernapp-result"
_ID_ADAPTER = TypeAdapter(Identifier)


def legacy_material(
    material_id: str,
    version: str,
    sha256: str,
    title: str,
    capabilities: frozenset[Capability] = LEGACY_CAPABILITIES,
) -> Material:
    """Materialbeschreibung für eine bestehende HTML-Lernapp (Mathe oder Informatik)."""
    return Material(
        protocol="classroom.player/1",
        ref=MaterialRef(material_id=material_id, version=version, sha256=sha256),
        player=PLAYER_LEGACY,
        title=title,
        capabilities=capabilities,
    )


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


class _LegacyBase(BaseModel):
    # extra="ignore": künftige Felder der Apps brechen den Adapter nicht.
    model_config = ConfigDict(extra="ignore", strict=True, allow_inf_nan=False)


class LegacyResult(_LegacyBase):
    """postMessage `ggs-lernapp-result` der Mathe-Apps (core/embed.js)."""

    type: str
    version: int
    app: str
    mode: str | None = None
    level: int | None = None
    correct: int = Field(ge=0)
    total: int = Field(gt=0)
    with_help: int = Field(ge=0, alias="withHelp")
    errors: dict[str, int] = Field(default_factory=dict)
    duration_ms: int = Field(ge=0, alias="durationMs")

    @field_validator("type")
    @classmethod
    def check_type(cls, value: str) -> str:
        if value != _LEGACY_RESULT_TYPE:
            raise ValueError("Kein ggs-lernapp-result")
        return value

    @field_validator("version")
    @classmethod
    def check_version(cls, value: int) -> int:
        if value != 1:
            raise ValueError("Unbekannte Legacy-Version")
        return value

    def model_post_init(self, __context: Any) -> None:
        if self.correct + self.with_help > self.total:
            raise ValueError("correct + withHelp über total")


class LegacyTask(_LegacyBase):
    """data eines report.js-task-Events (Informatik-Apps, engine.js Round._close)."""

    task: Identifier
    ok: bool
    # answer, q, err, tries, hint, ms, c, rep, t, app, mode, level werden bewusst
    # nicht übernommen — Rohantworten verlassen den Adapter nicht.


class LegacyRound(_LegacyBase):
    """data eines report.js-round-Events (Informatik-Apps, Round.summary)."""

    correct: int = Field(ge=0)
    total: int = Field(gt=0)
    with_help: int = Field(ge=0, alias="withHelp")
    duration_ms: int = Field(ge=0, alias="durationMs")

    def model_post_init(self, __context: Any) -> None:
        if self.correct + self.with_help > self.total:
            raise ValueError("correct + withHelp über total")


class LegacyReportEvent(_LegacyBase):
    """Ein Event aus report.js: {v, id, ts, type, set?, stunde?, data}."""

    v: int
    id: str = Field(min_length=1, max_length=64)
    ts: int = Field(ge=0)
    type: str
    data: dict[str, Any]

    @field_validator("v")
    @classmethod
    def check_v(cls, value: int) -> int:
        if value != 1:
            raise ValueError("Unbekannte report-Version")
        return value


def _content_id(raw: bytes) -> str:
    """Stabile Event-ID aus dem Inhalt: erneute Zustellung derselben Nachricht bleibt idempotent."""
    return hashlib.sha256(raw).hexdigest()[:32]


def _legacy_id(legacy_id: str, raw: bytes) -> str:
    """Legacy-ID übernehmen, wenn sie Identifier-konform ist (Dedup über die App-ID), sonst Hash."""
    try:
        return _ID_ADAPTER.validate_python(legacy_id)
    except ValidationError:
        return _content_id(raw)


def _event(attempt_id: str, event_id: str, data: dict[str, Any]) -> Event:
    return Event(protocol="classroom.player/1", attempt_id=attempt_id, event_id=event_id, data=data)


def result_events(result: LegacyResult, attempt_id: str, event_id: str) -> list[Event]:
    """ggs-lernapp-result der Mathe-Apps: Rundenwertung und Abschluss."""
    return [
        _event(attempt_id, f"{event_id}-scored", {"type": "scored", "earned": result.correct, "maximum": result.total}),
        _event(attempt_id, f"{event_id}-completed", {"type": "completed", "passed": None}),
    ]


def task_events(task: LegacyTask, attempt_id: str, event_id: str) -> list[Event]:
    """report.js-task: nur die Antwortkennung, nie die Rohantwort."""
    return [_event(attempt_id, event_id, {"type": "answered", "item_id": task.task})]


def round_events(round_: LegacyRound, attempt_id: str, event_id: str) -> list[Event]:
    """report.js-round: Rundenwertung und Abschluss."""
    return [
        _event(attempt_id, f"{event_id}-scored", {"type": "scored", "earned": round_.correct, "maximum": round_.total}),
        _event(attempt_id, f"{event_id}-completed", {"type": "completed", "passed": None}),
    ]


def translate_legacy(raw: str | bytes, attempt_id: str) -> list[Event]:
    """Übersetzt eine Legacy-Nachricht (postMessage oder report.js-Event) in Vertrags-Events.

    Unbekannte oder kaputte Nachrichten lösen ValueError aus; der Host loggt sie.
    """
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    try:
        body = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Legacy-Nachricht ist kein JSON") from exc
    if not isinstance(body, dict):
        raise ValueError("Legacy-Nachricht ist kein JSON-Objekt")
    encoded = text.encode("utf-8")
    if body.get("type") == _LEGACY_RESULT_TYPE:
        result = LegacyResult.model_validate(body)
        canonical = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return result_events(result, attempt_id, _content_id(canonical))
    if "v" in body and "type" in body and "data" in body:
        report = LegacyReportEvent.model_validate(body)
        event_id = _legacy_id(report.id, encoded)
        if report.type == "task":
            return task_events(LegacyTask.model_validate(report.data), attempt_id, event_id)
        if report.type == "round":
            return round_events(LegacyRound.model_validate(report.data), attempt_id, event_id)
        raise ValueError(f"Unbekannter report-Typ {report.type!r}")
    raise ValueError("Unbekanntes Legacy-Format")


_XAPI_IGNORED = {"attempted", "interacted"}
"""xAPI-Verben ohne Entsprechung im Vertrag: werden nicht übersetzt, aber auch nicht abgelehnt."""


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
    """Übersetzt ein H5P-xAPI-Statement in Vertrags-Events (Phase 4, Player `h5p`).

    Verben: answered, scored, completed, passed, failed, progressed, suspended,
    resumed, submitted. attempted/interacted werden ignoriert, Unbekanntes abgelehnt.
    event_id ist die Statement-ID (Dedup bei erneuter Zustellung).
    """
    if not isinstance(statement, dict):
        raise ValueError("xAPI-Statement ist kein JSON-Objekt")
    canonical = json.dumps(statement, sort_keys=True, ensure_ascii=False).encode("utf-8")
    sid = statement.get("id")
    event_id = _legacy_id(sid, canonical) if isinstance(sid, str) and sid else _content_id(canonical)
    verb = _xapi_verb(statement)
    if verb in _XAPI_IGNORED:
        return []
    result = statement.get("result") if isinstance(statement.get("result"), dict) else {}
    score = result.get("score") if isinstance(result.get("score"), dict) else {}
    raw, maximum, scaled = _num(score.get("raw")), _num(score.get("max")), _num(score.get("scaled"))
    events: list[Event] = []
    if verb == "answered":
        events.append(_event(attempt_id, event_id, {"type": "answered", "item_id": _xapi_item_id(statement)}))
    elif verb == "scored":
        if maximum is None or maximum <= 0:
            raise ValueError("scored ohne gültiges Maximum")
        earned = raw if raw is not None else (scaled * maximum if scaled is not None else 0.0)
        events.append(_event(attempt_id, f"{event_id}-scored",
                             {"type": "scored", "earned": earned, "maximum": maximum}))
    elif verb == "completed":
        if maximum is not None and maximum > 0:
            earned = raw if raw is not None else (scaled * maximum if scaled is not None else 0.0)
            events.append(_event(attempt_id, f"{event_id}-scored",
                                  {"type": "scored", "earned": earned, "maximum": maximum}))
        passed = None
        if result.get("success") is True or (scaled is not None and scaled >= 0.999):
            passed = True
        elif result.get("success") is False or scaled is not None:
            passed = False
        events.append(_event(attempt_id, f"{event_id}-completed", {"type": "completed", "passed": passed}))
    elif verb == "passed":
        events.append(_event(attempt_id, event_id, {"type": "completed", "passed": True}))
    elif verb == "failed":
        events.append(_event(attempt_id, event_id, {"type": "completed", "passed": False}))
    elif verb == "progressed":
        fraction = scaled if scaled is not None else _num(
            (result.get("extensions") or {}).get("https://h5p.org/x-api/progress"))
        if fraction is None or not 0 <= fraction <= 1:
            raise ValueError("progressed ohne gültigen Fortschritt")
        events.append(_event(attempt_id, event_id, {"type": "progressed", "fraction": fraction}))
    elif verb == "suspended":
        events.append(_event(attempt_id, event_id, {"type": "suspended"}))
    elif verb == "resumed":
        events.append(_event(attempt_id, event_id, {"type": "resumed"}))
    elif verb == "submitted":
        events.append(_event(attempt_id, event_id, {"type": "submitted"}))
    else:
        raise ValueError(f"Unbekanntes xAPI-Verb {verb!r}")
    return events


class LegacyLernappPlayer:
    """Referenz-Player für bestehende HTML-Lernapps.

    Im Browser lauscht der Host-Adapter auf postMessage des iframe und ruft
    receive_legacy; die Apps selbst bleiben unverändert. stop() beendet den Versuch.
    """

    def __init__(self) -> None:
        self._launch: Launch | None = None
        self._emit: Callable[[bytes], None] | None = None

    def start(self, launch: Launch, emit: Callable[[bytes], None]) -> None:
        if launch.material.player != PLAYER_LEGACY:
            raise ValueError("Player passt nicht zum Material")
        self._launch = launch
        self._emit = emit
        started = _event(launch.attempt_id, "started", {"type": "started"})
        emit(started.model_dump_json().encode("utf-8"))

    def receive_legacy(self, raw: str | bytes) -> None:
        """Nimmt eine Legacy-Nachricht der App entgegen und emittet die Vertrags-Events."""
        if self._launch is None or self._emit is None:
            raise RuntimeError("Player nicht gestartet")
        for event in translate_legacy(raw, self._launch.attempt_id):
            self._emit(event.model_dump_json().encode("utf-8"))

    def stop(self) -> None:
        self._launch = None
        self._emit = None
