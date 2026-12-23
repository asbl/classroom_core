"""Adapter für bestehende HTML-Lernapps (Mathe- und Informatik-Apps) an den Vertrag v1.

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

import json
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ._shared import canonical, content_id, event, legacy_id
from ...player.contract import Capability, Identifier, Launch, Material, MaterialRef

PLAYER_LEGACY = "lernapp"
"""Player-Name für bestehende HTML-Lernapps, die in einem iframe laufen."""

LEGACY_CAPABILITIES: frozenset[Capability] = frozenset({"answers", "scoring", "completion"})
"""Was bestehende Lernapps liefern: Antwortkennungen, Rundenwertung, Abschluss."""

_LEGACY_RESULT_TYPE = "ggs-lernapp-result"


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


def result_events(result: LegacyResult, attempt_id: str, event_id: str) -> list:
    """ggs-lernapp-result der Mathe-Apps: Rundenwertung und Abschluss."""
    return [
        event(attempt_id, f"{event_id}-scored",
              {"type": "scored", "earned": result.correct, "maximum": result.total}),
        event(attempt_id, f"{event_id}-completed", {"type": "completed", "passed": None}),
    ]


def task_events(task: LegacyTask, attempt_id: str, event_id: str) -> list:
    """report.js-task: nur die Antwortkennung, nie die Rohantwort."""
    return [event(attempt_id, event_id, {"type": "answered", "item_id": task.task})]


def round_events(round_: LegacyRound, attempt_id: str, event_id: str) -> list:
    """report.js-round: Rundenwertung und Abschluss."""
    return [
        event(attempt_id, f"{event_id}-scored",
              {"type": "scored", "earned": round_.correct, "maximum": round_.total}),
        event(attempt_id, f"{event_id}-completed", {"type": "completed", "passed": None}),
    ]


def translate_legacy(raw: str | bytes, attempt_id: str) -> list:
    """Übersetzt eine Legacy-Nachricht (postMessage oder report.js-Event) in Vertrags-Events.

    Unbekannte oder kaputte Nachrichten lösen ValueError aus; der Host zählt sie als rejected.
    """
    if isinstance(raw, dict):
        text = json.dumps(raw, ensure_ascii=False, sort_keys=True)
    elif isinstance(raw, bytes):
        text = raw.decode("utf-8")
    else:
        text = raw
    try:
        body = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Legacy-Nachricht ist kein JSON") from exc
    if not isinstance(body, dict):
        raise ValueError("Legacy-Nachricht ist kein JSON-Objekt")
    encoded = canonical(text)
    if body.get("type") == _LEGACY_RESULT_TYPE:
        result = LegacyResult.model_validate(body)
        digest = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return result_events(result, attempt_id, content_id(digest))
    if "v" in body and "type" in body and "data" in body:
        report = LegacyReportEvent.model_validate(body)
        event_id = legacy_id(report.id, encoded)
        if report.type == "task":
            return task_events(LegacyTask.model_validate(report.data), attempt_id, event_id)
        if report.type == "round":
            return round_events(LegacyRound.model_validate(report.data), attempt_id, event_id)
        raise ValueError(f"Unbekannter report-Typ {report.type!r}")
    raise ValueError("Unbekanntes Legacy-Format")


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
        started = event(launch.attempt_id, "started", {"type": "started"})
        emit(started.model_dump_json().encode("utf-8"))

    def receive_legacy(self, raw: str | bytes) -> None:
        """Nimmt eine Legacy-Nachricht der App entgegen und emittet die Vertrags-Events."""
        if self._launch is None or self._emit is None:
            raise RuntimeError("Player nicht gestartet")
        for ev in translate_legacy(raw, self._launch.attempt_id):
            self._emit(ev.model_dump_json().encode("utf-8"))

    def stop(self) -> None:
        self._launch = None
        self._emit = None
