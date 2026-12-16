"""Formatunabhängiger Player-Vertrag v1. Keine Sitzungs- oder Datenbankzugriffe."""

from collections.abc import Callable, Mapping
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$")]
Capability = Literal["progress", "answers", "scoring", "resume", "completion", "submission", "feedback"]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class Contract(Payload):
    protocol: Literal["classroom.player/1"]


class MaterialRef(Payload):
    material_id: Identifier
    version: Identifier
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Material(Contract):
    ref: MaterialRef
    player: Identifier
    title: str = Field(min_length=1, max_length=240, pattern=r"\S")
    capabilities: frozenset[Capability]


class Activity(Payload):
    activity_id: Identifier
    material: MaterialRef


class Launch(Contract):
    activity: Activity
    attempt_id: Identifier
    material: Material

    @model_validator(mode="after")
    def check_version(self) -> Self:
        if self.activity.material != self.material.ref:
            raise ValueError("Materialversion passt nicht zur Aktivität")
        return self


class Lifecycle(Payload):
    type: Literal["started", "suspended", "resumed", "submitted"]


class Progress(Payload):
    type: Literal["progressed"]
    fraction: float = Field(ge=0, le=1)


class Answer(Payload):
    type: Literal["answered"]
    item_id: Identifier


class Score(Payload):
    type: Literal["scored"]
    earned: float = Field(ge=0)
    maximum: float = Field(gt=0)

    @model_validator(mode="after")
    def check_score(self) -> Self:
        if self.earned > self.maximum:
            raise ValueError("Punkte über Maximum")
        return self


class Completion(Payload):
    type: Literal["completed"]
    passed: bool | None = None


class Event(Contract):
    event_id: Identifier
    attempt_id: Identifier
    data: Lifecycle | Progress | Answer | Score | Completion = Field(discriminator="type")


_REQUIRED = {
    "progressed": "progress", "answered": "answers", "scored": "scoring",
    "suspended": "resume", "resumed": "resume", "completed": "completion",
    "submitted": "submission",
}


def accept_event(launch: Launch, raw: str | bytes) -> Event:
    """Der Host liefert den autorisierten Startkontext aus seiner eigenen Sitzung."""
    event = Event.model_validate_json(raw)
    if event.attempt_id != launch.attempt_id:
        raise ValueError("Fremder Versuch")
    required = _REQUIRED.get(event.data.type)
    if required and required not in launch.material.capabilities:
        raise ValueError(f"Material unterstützt {required} nicht")
    return event


class Player(Protocol):
    """Vertrauenswürdiger Adapter für ein Materialformat."""

    def start(self, launch: Launch, emit: Callable[[bytes], None]) -> None: ...
    def stop(self) -> None: ...


def start_player(
    launch: Launch, players: Mapping[str, Callable[[], Player]], receive: Callable[[Event], None]
) -> Player:
    """Nur lokal registrierte Player starten. Unbekannte Typen führen zu KeyError."""
    player = players[launch.material.player]()
    player.start(launch, lambda raw: receive(accept_event(launch, raw)))
    return player
