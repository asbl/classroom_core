"""Datensparsamer Statistikvertrag ``classroom.statistics/1``.

Der JSON-Body entspricht dem bisherigen Export. Die Version wird über den Header
``X-Classroom-Statistics-Schema`` angekündigt. Diese Datei verwendet nur die
Standardbibliothek; om-statistik spiegelt sie als ``contract.py`` für seinen
installationsfreien Workflow. Bei Vertragsänderungen müssen beide Seiten gemeinsam
aktualisiert werden.
"""

from __future__ import annotations

from typing import Any

SCHEMA = "classroom.statistics/1"
HEADER = "X-Classroom-Statistics-Schema"

_ALLOWED = {"instance", "exported", "klassen", "nutzung", "pro_set", "hotspots", "versionen", "feedback"}
_REQUIRED = {"instance", "exported", "klassen", "nutzung", "pro_set"}
_FORBIDDEN = {
    "code_id", "pseudonym", "pseudonyme", "pseudonym_id", "sub", "email", "e_mail",
    "name", "vorname", "nachname", "kommentar", "kommentare", "text", "rohantwort",
    "rohantworten", "events",
}


def _check_nested(value: Any, path: str = "", depth: int = 0) -> None:
    if depth > 16:
        raise ValueError(f"{path or 'Export'}: zu verschachtelt")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path or 'Export'}: Objektschlüssel müssen Texte sein")
            if key in _FORBIDDEN or (not path and key == "codes"):
                raise ValueError(f"{path}.{key}: personenbezogene oder rohe Daten sind nicht erlaubt")
            _check_nested(item, f"{path}.{key}" if path else key, depth + 1)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_nested(item, f"{path}[{index}]", depth + 1)


def validate_export(payload: Any, *, legacy: bool = False) -> Any:
    """Prüft das Aggregat; Legacy erlaubt Zusatzfelder, niemals Personendaten."""
    if not isinstance(payload, dict):
        raise ValueError("Statistikexport muss ein JSON-Objekt sein")
    if not legacy:
        unknown = set(payload) - _ALLOWED
        if unknown:
            raise ValueError(f"Unbekannte Felder im Statistikexport: {sorted(unknown)}")
        missing = _REQUIRED - set(payload)
        if missing:
            raise ValueError(f"Fehlende Felder im Statistikexport: {sorted(missing)}")
        if not isinstance(payload["instance"], dict) or not isinstance(payload["exported"], str):
            raise ValueError("instance und exported haben ungültige Typen")
        if not isinstance(payload["klassen"], list) or not isinstance(payload["pro_set"], list):
            raise ValueError("klassen und pro_set müssen Listen sein")
        if not isinstance(payload["nutzung"], dict):
            raise ValueError("nutzung muss ein Objekt sein")
    _check_nested(payload)
    return payload


__all__ = ["HEADER", "SCHEMA", "validate_export"]
