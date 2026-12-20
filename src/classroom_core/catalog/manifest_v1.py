"""Klassenmanifest Schema 1 <-> Katalog `classroom.catalog/1`.

Schema 1 bleibt Import- und Kompatibilitätsformat (ADR 0001). Die Abbildung ist verlustfrei:
`to_manifest_v1(from_manifest_v1(m, klasse))` ergibt wieder `m` (als JSON-Wert verglichen).
Angaben ohne kanonische Entsprechung bleiben unverändert in `meta` bzw. `attrs`.

Stabile Material-IDs:
- Online-Übung mit Lernapp der Klasse: `lernapp:<datei>` (wie player/catalog.py)
- andere Online-Übung: `extern:h-<hash der URL ohne Query>`
- Material (Arbeitsblatt, Lösung …): `doc:<klasse>:<name>`
- Förderangebot: `foerder:<klasse>:<id>`
Nicht darstellbare Namen werden gehasht (`h-…`), damit die ID gültig und deterministisch bleibt.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from ..manifest import stunden_id
from .model import Catalog, Collection, ContentItem, FileRef, Placement

SLOTS = ("material", "uebungen", "foerder")
_CATEGORY = {"material": "material", "uebungen": "exercise", "foerder": "support"}
_SLOT = {category: slot for slot, category in _CATEGORY.items()}

# Quellfeld -> kanonisches Feld, je Bereich. Nur nichtleere Texte werden übernommen.
_FIELDS = {
    "material": {"titel": "title", "kind": "kind", "lizenz": "license", "subject": "subject",
                 "topic_id": "topic", "subtopic": "subtopic", "v": "version"},
    "uebungen": {"app_titel": "title", "subject": "subject", "topic_id": "topic",
                 "subtopic": "subtopic", "v": "version"},
    "foerder": {"titel": "title"},
}
_FILES = {"material": ("pdf", "thumb", "html"), "uebungen": (), "foerder": ("pdf",)}
# Bei Übungen beschreiben nur diese Felder die App; Set, Titel, URL, Pflicht usw. gehören zum Einsatz.
# Bei Material und Förderung beschreibt jedes Feld den Inhalt selbst.
_UEBUNG_INHALT = frozenset({"app", "app_titel", "app_thema", "subject", "topic_id", "subtopic", "v"})
_STUNDE = {"titel": "title", "datum": "date", "due": "due"}

_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,96}")
_ALIAS_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}")
_APP_RE = re.compile(r"(/klasse-(?:\d{2}|katalog))?/apps/([a-z0-9_]+)\.html")


def _text(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 2048


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]


def _kennung(prefix: str, raw: Any) -> str:
    return f"{prefix}:{raw}" if isinstance(raw, str) and _NAME_RE.fullmatch(raw) else f"{prefix}:h-{_hash(raw)}"


def _identitaet(slot: str, entry: dict, scope: str) -> tuple[str, str | None, str | None]:
    """(material_id, player, entry) eines Einsatzes."""
    if slot == "material":
        return _kennung(f"doc:{scope}", entry.get("name")), None, None
    if slot == "foerder":
        return _kennung(f"foerder:{scope}", entry.get("id")), None, None
    url = entry.get("url")
    if not isinstance(url, str) or not url:
        return _kennung(f"uebung:{scope}", entry.get("set")), None, None
    teile = urlsplit(url)
    treffer = None if (teile.scheme or teile.netloc) else _APP_RE.fullmatch(teile.path)
    if treffer:
        pfad = teile.path if treffer.group(1) else f"/{scope}{teile.path}"
        return f"lernapp:{treffer.group(2)}", "lernapp", pfad
    return f"extern:h-{_hash(urlunsplit(teile._replace(query='', fragment='')))}", None, None


def _inhalt_und_einsatz(slot: str, entry: dict) -> tuple[dict, dict]:
    if slot != "uebungen":
        return dict(entry), {}
    return ({k: v for k, v in entry.items() if k in _UEBUNG_INHALT},
            {k: v for k, v in entry.items() if k not in _UEBUNG_INHALT})


def _item(material_id: str, slot: str, inhalt: dict, player: str | None, start: str | None) -> ContentItem:
    felder, meta, dateien = {}, {}, []
    for key, value in inhalt.items():
        if key in _FIELDS[slot] and _text(value):
            felder[_FIELDS[slot][key]] = value
        elif key in _FILES[slot] and _text(value):
            dateien.append(FileRef(role=key, href=value))
        else:
            meta[key] = value
    return ContentItem(material_id=material_id, category=_CATEGORY[slot], player=player, entry=start,
                       files=tuple(dateien), meta=meta, **felder)


def item_fields_v1(item: ContentItem) -> dict:
    """Inhaltsangaben eines Katalogeintrags im Schema-1-Format."""
    slot = _SLOT[item.category]
    out = dict(item.meta)
    for legacy, canonical in _FIELDS[slot].items():
        value = getattr(item, canonical)
        if value is not None:
            out[legacy] = value
    for datei in item.files:
        out[datei.role] = datei.href
    return out


def _collection(stunde: Any, scope: str, items: dict, inhalte: dict) -> Collection:
    if not isinstance(stunde, dict):
        raise ValueError("Stunde ist kein Objekt.")
    kennung = stunden_id(stunde)
    if not isinstance(kennung, str):
        raise ValueError("Ungültige Stundenkennung.")
    felder, meta, slots, entries, aliases = {}, {}, [], [], ()
    explizit = isinstance(stunde.get("id"), str) and bool(stunde["id"])
    for key, value in stunde.items():
        if key == "id" and explizit:
            continue
        if (key == "id_alt" and isinstance(value, list) and value
                and all(isinstance(a, str) and _ALIAS_RE.fullmatch(a) for a in value)):
            aliases = tuple(value)
        elif key in _STUNDE and _text(value):
            felder[_STUNDE[key]] = value
        elif key in SLOTS and isinstance(value, list) and all(isinstance(e, dict) for e in value):
            slots.append(key)
            for entry in value:
                material_id, player, start = _identitaet(key, entry, scope)
                inhalt, attrs = _inhalt_und_einsatz(key, entry)
                if material_id not in items:
                    items[material_id] = _item(material_id, key, inhalt, player, start)
                    inhalte[material_id] = inhalt
                abweichung = None if inhalte[material_id] == inhalt else inhalt
                entries.append(Placement(material_id=material_id, slot=key, attrs=attrs, overrides=abweichung))
        else:
            meta[key] = value
    return Collection(collection_id=kennung, kind="lesson", derived_id=not explizit, aliases=aliases,
                      slots=tuple(slots), entries=tuple(entries), meta=meta, **felder)


def from_manifest_v1(manifest: Any, scope: str) -> Catalog:
    """Katalog aus einem veröffentlichten Schema-1-Manifest. ValueError bei fremdem Format."""
    if (not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or manifest["schema"] != 1
            or not isinstance(manifest.get("stunden"), list)):
        raise ValueError("Kein Klassenmanifest mit Schema 1.")
    if manifest.get("klasse", scope) != scope:
        raise ValueError("Manifest gehört zu einer anderen Klasse.")
    items: dict[str, ContentItem] = {}
    inhalte: dict[str, dict] = {}
    collections = tuple(_collection(stunde, scope, items, inhalte) for stunde in manifest["stunden"])
    generated = manifest.get("generated")
    meta = {k: v for k, v in manifest.items()
            if k not in ("schema", "stunden") and not (k == "generated" and _text(generated))}
    return Catalog(scope=scope, generated=generated if _text(generated) else None,
                   collections=collections, items=items, meta=meta)


def placement_v1(catalog: Catalog, placement: Placement) -> dict:
    """Ein Einsatz als Schema-1-Eintrag (Inhaltsangaben plus Einsatzangaben)."""
    inhalt = placement.overrides if placement.overrides is not None else item_fields_v1(
        catalog.items[placement.material_id])
    return {**inhalt, **placement.attrs}


def to_manifest_v1(catalog: Catalog) -> dict:
    """Schema-1-Projektion für bestehende Clients. Kurse haben keine Schema-1-Form und fehlen."""
    stunden = []
    for collection in catalog.collections:
        if collection.kind != "lesson":
            continue
        stunde: dict[str, Any] = {} if collection.derived_id else {"id": collection.collection_id}
        for legacy, canonical in _STUNDE.items():
            value = getattr(collection, canonical)
            if value is not None:
                stunde[legacy] = value
        if collection.aliases:
            stunde["id_alt"] = list(collection.aliases)
        stunde.update(collection.meta)
        for slot in collection.slots:
            stunde[slot] = [placement_v1(catalog, e) for e in collection.entries if e.slot == slot]
        stunden.append(stunde)
    out: dict[str, Any] = {"schema": 1}
    if catalog.generated is not None:
        out["generated"] = catalog.generated
    out.update(catalog.meta)
    out["stunden"] = stunden
    return out
