"""Tagesgrenzen für gespeicherte Daten je Zugang, damit ein einzelner Code die Datenbank nicht füllen kann.

Gezählt wird im Arbeitsspeicher. Ein Neustart beginnt neu; die Grenze liegt weit über normaler Nutzung.
"""

from __future__ import annotations

from datetime import date

from fastapi import Request
from fastapi.responses import JSONResponse

EINZELN = 10 * 1024 * 1024      # ein Kind je Tag
KLASSE = 100 * 1024 * 1024      # Klassencode: alle Kinder gemeinsam


def verbuchen(request: Request, zugang: str, anzahl: int, grenze: int = EINZELN) -> JSONResponse | None:
    """Bytes verbuchen; die Ablehnung, wenn die Tagesgrenze überschritten wäre."""
    heute = date.today()
    stand = getattr(request.app.state, "tagesmengen", None)
    if stand is None or stand[0] != heute:
        stand = request.app.state.tagesmengen = (heute, {})
    summe = stand[1].get(zugang, 0) + anzahl
    if summe > grenze:
        return JSONResponse({"detail": "Tagesgrenze für gespeicherte Daten erreicht."}, status_code=429,
                            headers={"Retry-After": "3600", "Cache-Control": "no-store"})
    stand[1][zugang] = summe
    return None


def code(request: Request, who: dict, anzahl: int) -> JSONResponse | None:
    return verbuchen(request, f"code:{who['id']}", anzahl, KLASSE if who.get("kind") == "klasse" else EINZELN)
