"""Stundenkennungen für veröffentlichte und bereits vorhandene Manifeste."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from urllib.parse import parse_qs, unquote_plus, urlencode, urlsplit, urlunsplit


def app_manifest(text: str) -> dict:
    for marker, key in (("var LA_DATA = ", "manifest"), ("globalThis.IA = { data: ", "app")):
        if marker in text:
            daten, _ = json.JSONDecoder().raw_decode(text.split(marker, 1)[1].lstrip())
            if not isinstance(daten, dict) or not isinstance(daten.get(key), dict):
                raise ValueError('Ungültiges App-Manifest.')
            return daten[key]
    return {}


def stunden_id(stunde: dict) -> str:
    """Explizite Kennung übernehmen, ältere Pakete über ihre bestehende Stundenidentität abbilden."""
    if stunde.get("id"):
        return stunde["id"]
    identitaet = [stunde.get(k) or "" for k in ("datum", "einheit", "titel")]
    digest = hashlib.sha256(json.dumps(identitaet, ensure_ascii=False).encode()).hexdigest()
    return f"std-{digest[:24]}"


def stunden_aliasse(stunde: dict) -> list[str]:
    return list(dict.fromkeys([stunden_id(stunde), *(stunde.get("id_alt") or [])]))


def stunden_zuordnen(manifest: dict, bisher: dict | None, *, rollback: bool = False) -> None:
    """Übernimmt frühere Kennungen, wenn Datum und Einheit die Stunde eindeutig bestimmen."""
    def slot_fuer(stunde):
        einheit = stunde.get("einheit") or ""
        return (stunde.get("datum"), einheit, "" if einheit else stunde.get("titel") or "")

    alt, neu = defaultdict(dict), defaultdict(set)
    for stunde in (bisher or {}).get("stunden", []):
        alt[slot_fuer(stunde)][stunden_id(stunde)] = stunde
    for stunde in manifest["stunden"]:
        neu[slot_fuer(stunde)].add(stunden_id(stunde))
    for stunde in manifest["stunden"]:
        slot = slot_fuer(stunde)
        sid = stunden_id(stunde)
        altstunde = alt[slot].get(sid)
        if not altstunde and len(alt[slot]) == len(neu[slot]) == 1:
            altstunde = next(iter(alt[slot].values()))
        aliasse = stunden_aliasse(stunde)
        if altstunde:
            aliasse.extend(stunden_aliasse(altstunde))
            if rollback or not stunde.get("id"):
                sid = stunden_id(altstunde)
        stunde["id"] = sid
        alt_ids = list(dict.fromkeys(key for key in aliasse if key != sid))
        if alt_ids:
            stunde["id_alt"] = alt_ids
        else:
            stunde.pop("id_alt", None)


def einsatz_key(stunde: str, set_id: str) -> str:
    return f"om:{stunde}:{set_id}" if stunde else set_id


def einsatz_teile(key: str) -> tuple[str, str]:
    teile = key.split(":", 2)
    return (teile[1], teile[2]) if len(teile) == 3 and teile[0] == "om" and teile[1] and teile[2] else ("", key)


def app_stunde(url: str) -> str:
    try:
        return parse_qs(urlsplit(url).query).get("stunde", [""])[0]
    except ValueError:
        return ""


def mit_app_stunde(url: str, kennung: str, set_id: str) -> str:
    teile = urlsplit(url)
    query = [p for p in teile.query.split("&") if p and unquote_plus(p.split("=", 1)[0]) not in ("stunde", "set")]
    query.append(urlencode({"set": einsatz_key(kennung, set_id), "stunde": kennung}))
    return urlunsplit(teile._replace(query="&".join(query)))
