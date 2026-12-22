"""Dungeonmaster-Status und -Übersicht als austauschbarer Plugin-Adapter.

Die fachspezifischen Kartenfelder und ihre Validierung gehören nicht zum
allgemeinen Marketplace. Die Funktion nimmt bereits geladene JSON-Daten entgegen,
damit HTTP, SSRF-Schutz und Tokenverwaltung im Core bleiben.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..plugins import Status as CoreStatus


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class KartenZaehlung(Payload):
    """Live-Zählung des Dungeonmaster-Status, nicht des allgemeinen Marketplace."""

    total: int = Field(ge=0)
    started: int = Field(ge=0)
    finished: int = Field(ge=0)


class Status(CoreStatus):
    """Bisheriger Dungeonmaster-Status mit typisierter Karten-Zählung."""

    cards: KartenZaehlung | None = None


def validate_status(roh: dict) -> Status:
    """Validiert den Status wie vor der Adaptertrennung."""
    return Status.model_validate(roh)


class Kartenstand(Payload):
    """Nur die für die Lehrkraft sichtbaren Dungeonmaster-Felder."""

    model_config = ConfigDict(extra="ignore")

    nummer: int | None = Field(default=None, ge=1)
    gruppe: Literal["A", "B"]
    stand: str = Field(pattern=r"^(noch nicht gestartet|Station [1-5]|Endkampf · [0-4]/4|fertig)$")
    hp: int = Field(ge=0)
    hp_max: int = Field(gt=0)
    fertig: bool


class Kartenuebersicht(Payload):
    protocol: Literal["classroom.plugin/1"]
    cards: list[Kartenstand]


def validate_overview(roh: dict) -> Kartenuebersicht:
    """Validiert und reduziert eine Dungeonmaster-Antwort auf bekannte Felder."""
    try:
        daten = Kartenuebersicht.model_validate(roh)
    except ValueError:
        raise ValueError("Ungültige Kartenübersicht.") from None
    if any(k.hp > k.hp_max or k.fertig != (k.stand == "fertig")
           or k.nummer not in (None, nr) for nr, k in enumerate(daten.cards, 1)):
        raise ValueError("Widersprüchlicher Kartenstand.")
    return daten
