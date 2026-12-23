"""Datensparsamer Statistikvertrag ``classroom.statistics/1``.

Die Kopien unter ``classroom_core/plugin_adapters/statistics/classroom.py`` und
``om-statistik/contract.py`` sind bytegleich, damit installationsfreier Aggregator
und Produzenten denselben Vertrag nutzen.
Bei Vertragsänderungen werden beide Seiten gemeinsam aktualisiert und getestet.
"""

from __future__ import annotations

from math import isfinite
from typing import Any

SCHEMA = "classroom.statistics/1"
HEADER = "X-Classroom-Statistics-Schema"

_ALLOWED = {"instance", "exported", "klassen", "nutzung", "pro_set", "hotspots", "versionen", "feedback", "material"}
_REQUIRED = {"instance", "exported", "klassen", "nutzung", "pro_set"}
_MATERIAL_FELDER = {"klassen", "nutzung", "pro_set", "hotspots", "versionen", "feedback"}
_FORBIDDEN = {
    "code_id", "pseudonym", "pseudonyme", "pseudonym_id", "sub", "email", "e_mail",
    "name", "vorname", "nachname", "kommentar", "kommentare", "text", "rohantwort",
    "rohantworten", "events",
}
_INSTANCE_FIELDS = {"base_url", "product", "version", "commit"}
_NUTZUNG_FELDER = {
    "codes", "aktive_7d", "logins", "logins_7d", "sessions", "runden", "aufgaben", "ok0",
    "code_art", "aktivitaet", "aufgaben_art", "pro_tag",
}
_GROUP_TEXT = {
    "set_id", "titel", "klasse", "stunde", "datum", "stundentitel", "version", "zeitbasis",
    "einsatz", "event_art", "aufgaben_art",
}
_GROUP_COUNTS = {
    "codes", "n", "ok0", "okHint", "wrong", "ms", "zeit_n", "erledigt", "runden",
    "wiederholungen", "vergleich_n",
}
_GROUP_QUOTES = {"median_ms", "ok0_quote", "okHint_quote", "wrong_quote", "entwicklung_pp"}
_GROUP_FELDER = (_GROUP_TEXT | _GROUP_COUNTS | _GROUP_QUOTES | {
    "pflicht", "fehler", "quartile_ms", "feedback", "pro_tag",
})
_FEEDBACK_FELDER = {
    "klasse", "stunde", "set_id", "einsatz", "version", "material",
    "hilfreich", "nicht_hilfreich", "gesamt", "negativquote",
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
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _check_nested(item, f"{path}[{index}]", depth + 1)
    elif value is not None and not isinstance(value, (str, int, float, bool)):
        raise ValueError(f"{path}: ungültiger JSON-Wert")
    if isinstance(value, float) and not isfinite(value):
        raise ValueError(f"{path}: endliche Zahl erwartet")


def _object(value: Any, allowed: set[str], required: set[str], path: str, legacy: bool) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{path} muss ein Objekt sein")
    if not legacy:
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"Unbekannte Felder in {path}: {sorted(unknown)}")
    missing = required - set(value)
    if missing:
        raise ValueError(f"Fehlende Felder in {path}: {sorted(missing)}")
    return value


def _list(value: Any, path: str) -> list | tuple:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{path} muss eine Liste sein")
    return value


def _text(value: Any, path: str, *, nullable: bool = False) -> None:
    if value is None and nullable:
        return
    if not isinstance(value, str):
        raise ValueError(f"{path} muss ein Text sein")


def _count(value: Any, path: str, *, nullable: bool = False) -> None:
    if value is None and nullable:
        return
    if type(value) is not int or value < 0:
        raise ValueError(f"{path} muss eine nichtnegative Ganzzahl sein")


def _number(value: Any, path: str, *, nullable: bool = False, signed: bool = False) -> None:
    if value is None and nullable:
        return
    if type(value) not in (int, float) or not isfinite(value) or (not signed and value < 0):
        raise ValueError(f"{path} muss eine endliche {'Zahl' if signed else 'nichtnegative Zahl'} sein")


def _pairs(value: Any, path: str) -> None:
    for index, pair in enumerate(_list(value, path)):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"{path}[{index}] muss ein Paar sein")
        _text(pair[0], f"{path}[{index}][0]")
        _count(pair[1], f"{path}[{index}][1]")


def _feedback(value: Any, path: str, legacy: bool) -> None:
    required = {"hilfreich", "nicht_hilfreich", "gesamt"}
    _object(value, _FEEDBACK_FELDER, required, path, legacy)
    for field in ("klasse", "stunde", "set_id", "einsatz", "version", "material"):
        if field in value:
            _text(value[field], f"{path}.{field}")
    for field in required:
        if field in value:
            _count(value[field], f"{path}.{field}")
    if "negativquote" in value:
        _number(value["negativquote"], f"{path}.negativquote", nullable=True)


def _group_days(value: Any, path: str, legacy: bool) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{path} muss ein Objekt sein")
    for day, counts in value.items():
        _object(counts, {"ok0", "okHint", "wrong"}, {"ok0", "okHint", "wrong"},
                f"{path}.{day}", legacy)
        for field in ("ok0", "okHint", "wrong"):
            if field in counts:
                _count(counts[field], f"{path}.{day}.{field}")


def _group(value: Any, path: str, legacy: bool, *, pro_set: bool) -> None:
    required = {"set_id", "n", "ms", "ok0", "okHint", "wrong"}
    if pro_set:
        required.add("erledigt")
    _object(value, _GROUP_FELDER, required, path, legacy)
    for field in _GROUP_TEXT:
        if field in value:
            _text(value[field], f"{path}.{field}")
    for field in _GROUP_COUNTS:
        if field in value:
            _count(value[field], f"{path}.{field}")
    for field in _GROUP_QUOTES:
        if field in value:
            _number(value[field], f"{path}.{field}", nullable=True, signed=field == "entwicklung_pp")
    if "pflicht" in value and type(value["pflicht"]) is not bool:
        raise ValueError(f"{path}.pflicht muss ein boolescher Wert sein")
    if "fehler" in value:
        _pairs(value["fehler"], f"{path}.fehler")
    if "quartile_ms" in value and value["quartile_ms"] is not None:
        for index, number in enumerate(_list(value["quartile_ms"], f"{path}.quartile_ms")):
            _number(number, f"{path}.quartile_ms[{index}]")
    if "feedback" in value:
        _feedback(value["feedback"], f"{path}.feedback", legacy)
    if "pro_tag" in value:
        _group_days(value["pro_tag"], f"{path}.pro_tag", legacy)


def _nutzung(value: Any, path: str, legacy: bool) -> None:
    required = {"codes", "aktive_7d", "logins", "aufgaben", "ok0"}
    _object(value, _NUTZUNG_FELDER, required, path, legacy)
    for field in required | {"logins_7d", "sessions", "runden"}:
        if field in value:
            _count(value[field], f"{path}.{field}", nullable=field in ("logins", "sessions"))
    for field in ("code_art", "aktivitaet", "aufgaben_art"):
        if field in value:
            _text(value[field], f"{path}.{field}")
    if "pro_tag" in value:
        for index, day in enumerate(_list(value["pro_tag"], f"{path}.pro_tag")):
            day_path = f"{path}.pro_tag[{index}]"
            _object(day, {"datum", "logins", "aufgaben", "runden"},
                    {"datum", "logins", "aufgaben"}, day_path, legacy)
            if "datum" in day:
                _text(day["datum"], day_path + ".datum")
            if "logins" in day:
                _count(day["logins"], day_path + ".logins", nullable=True)
            if "aufgaben" in day:
                _count(day["aufgaben"], day_path + ".aufgaben")
            if "runden" in day:
                _count(day["runden"], day_path + ".runden")


def validate_export(payload: Any, *, legacy: bool = False) -> Any:
    """Prüft Typen und Datenminimierung; Legacy erlaubt unbekannte Zusatzfelder."""
    if not isinstance(payload, dict):
        raise ValueError("Statistikexport muss ein JSON-Objekt sein")
    _check_nested(payload)
    _object(payload, _ALLOWED, set() if legacy else _REQUIRED, "Export", legacy)
    if "instance" in payload:
        instance = _object(payload["instance"], _INSTANCE_FIELDS,
                           set() if legacy else {"product"}, "instance", legacy)
        for field in _INSTANCE_FIELDS:
            if field in instance:
                _text(instance[field], f"instance.{field}", nullable=field == "commit")
    if "exported" in payload:
        _text(payload["exported"], "exported")
    if "klassen" in payload:
        for index, name in enumerate(_list(payload["klassen"], "klassen")):
            _text(name, f"klassen[{index}]")
    if "nutzung" in payload:
        _nutzung(payload["nutzung"], "nutzung", legacy)
    for field in ("pro_set", "versionen"):
        if field in payload:
            for index, group in enumerate(_list(payload[field], field)):
                _group(group, f"{field}[{index}]", legacy, pro_set=field == "pro_set")
    if "feedback" in payload:
        for index, group in enumerate(_list(payload["feedback"], "feedback")):
            _feedback(group, f"feedback[{index}]", legacy)
    if "hotspots" in payload:
        _pairs(payload["hotspots"], "hotspots")
    if "material" in payload:
        material = payload["material"]
        if not isinstance(material, dict):
            raise ValueError("material muss ein Objekt sein")
        reserved = {"instance", "exported", "material"} & set(material)
        if reserved:
            raise ValueError(f"Reservierte Felder in material: {sorted(reserved)}")
        _object(material, _MATERIAL_FELDER, set(), "material", legacy)
        validate_export({"instance": {"product": "material"},
                         "exported": payload.get("exported", ""), **material}, legacy=legacy)
    return payload


__all__ = ["HEADER", "SCHEMA", "validate_export"]
