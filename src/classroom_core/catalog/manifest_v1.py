"""Klassenmanifest Schema 1 <-> Katalog `classroom.catalog/1`.

Schema 1 bleibt Import- und Kompatibilitätsformat (ADR 0001). Die Abbildung ist verlustfrei:
`to_manifest_v1(from_manifest_v1(m, klasse))` ergibt wieder `m` (als JSON-Wert verglichen).

Jeder Eintrag einer Stunde wird in drei Teile zerlegt:
- Inhaltsangaben  -> ContentItem (kanonische Felder, sonst `props`)
- Standangaben    -> ContentVersion (Dateien, `v`, `sha256`); abweichende Stände werden Versionen
- Einsatzangaben  -> Placement.attrs (Set, Variante, URL, stundenlokale Namen …)
Was einen Inhalt beschreibt und was zum Einsatz gehört, folgt dem veröffentlichten Bestand
(klasse-05/-10/-12, Dezember 2026): Je App variieren `app_titel`, `thumb`, `titel`, `url`, `set`
und `gruppe` mit Modus und Stufe; `app`, `app_thema`, Fachangaben, `v` und `sha256` nie.
Material-`name` und `zu` gelten nur innerhalb einer Stunde.

Stabile Material-IDs:
- Online-Übung mit Lernapp: `lernapp:<datei>` (wie player/catalog.py); Kopien in anderen
  Verzeichnissen sind Versionen desselben Inhalts
- andere Online-Übung: `extern:h-<hash der URL ohne Query>`
- Material: `doc:<klasse>:h-<hash des normalisierten PDF-Pfads>` (Pfad relativ zum Webroot,
  gleich ob als relativer, absoluter Pfad oder als URL der Materialdomain angegeben)
- Förderangebot: `foerder:<klasse>:<id>`

Einsatzkennung: `<stunde>:<bereich>:<schlüssel>` (Set, Name oder Förder-ID). Frühere Schlüssel
gespeicherter Daten stehen in `Placement.aliases`: `om:<stunde>:<set>` und `<set>` (Events,
Statistik, Aufträge) sowie `<datum>|<name>` (Lösungsfreigaben).

Abweichende Inhaltsangaben desselben Inhalts (doppelt gepflegte Metadaten im Altbestand) und
abgeleitete Stundenkennungen hält `Catalog.legacy_v1` fest; `conflicts_v1` meldet sie.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

from ..manifest import einsatz_key, stunden_id
from .model import Catalog, Collection, ContentItem, ContentVersion, Placement, PlacementRef, Section, thaw

SLOTS = ("material", "uebungen", "foerder")
_CATEGORY = {"material": "material", "uebungen": "exercise", "foerder": "support"}

# Inhaltsfelder: Quellfeld -> kanonisches Feld. Nur nichtleere Texte werden kanonisch.
_ITEM_FIELDS = {
    "material": {"titel": "title", "kind": "kind", "rolle": "role", "lizenz": "license",
                 "subject": "subject", "topic_id": "topic", "subtopic": "subtopic"},
    "uebungen": {"subject": "subject", "topic_id": "topic", "subtopic": "subtopic"},
    "foerder": {"titel": "title"},
}
_VERSION_KEYS = {"material": ("pdf", "thumb", "html", "sha256", "v"), "uebungen": ("v", "sha256"),
                 "foerder": ("pdf",)}
_FILE_ROLES = ("pdf", "thumb", "html")
_UEBUNG_INHALT = frozenset({"app", "app_thema", "subject", "topic_id", "subtopic"})
_MATERIAL_EINSATZ = frozenset({"name", "zu"})
_STUNDE = {"titel": "title", "datum": "date", "due": "due", "lerngruppe": "group", "thema": "topic",
           "einheit": "unit", "einheit_titel": "unit_title"}
# Verweise auf diese Hosts sind Dateien des eigenen Webroots (wie publish._referenz).
_EIGENE_HOSTS = frozenset({"material.it-teaching.de"})

_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,96}")
_ALIAS_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}")
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SHA256_RE = re.compile(r"[a-f0-9]{64}")
_APP_RE = re.compile(r"(/klasse-(?:\d{2}|katalog))?/apps/([a-z0-9_]+)\.html")


def _text(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 2048


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]


def _schluessel(raw: Any) -> str:
    return raw if isinstance(raw, str) and _NAME_RE.fullmatch(raw) else f"h-{_hash(raw)}"


def datei_pfad(href: str, scope: str) -> str:
    """Verweis auf eine Datei, normalisiert auf den Pfad relativ zum Webroot. Fremde URLs bleiben."""
    try:
        teile = urlsplit(href)
    except ValueError:
        return href
    if teile.scheme in ("http", "https") and teile.hostname in _EIGENE_HOSTS:
        teile = teile._replace(scheme="", netloc="")
    if teile.scheme or teile.netloc:
        return urlunsplit(teile._replace(fragment=""))
    pfad = unquote(teile.path)
    return pfad[1:] if pfad.startswith("/") else f"{scope}/{pfad}"


def _identitaet(slot: str, entry: dict, scope: str) -> tuple[str, str | None, str | None]:
    """(material_id, player, startdatei) eines Eintrags."""
    if slot == "material":
        pdf = entry.get("pdf")
        if _text(pdf):
            return f"doc:{scope}:h-{_hash(datei_pfad(pdf, scope))}", None, None
        return f"doc:{scope}:{_schluessel(entry.get('name'))}", None, None
    if slot == "foerder":
        return f"foerder:{scope}:{_schluessel(entry.get('id'))}", None, None
    url = entry.get("url")
    if not isinstance(url, str) or not url:
        return f"uebung:{scope}:{_schluessel(entry.get('set'))}", None, None
    try:
        teile = urlsplit(url)
    except ValueError:
        return f"extern:h-{_hash(url)}", None, None
    treffer = None if (teile.scheme or teile.netloc) else _APP_RE.fullmatch(teile.path)
    if treffer:
        pfad = teile.path if treffer.group(1) else f"/{scope}{teile.path}"
        return f"lernapp:{treffer.group(2)}", "lernapp", pfad
    return f"extern:h-{_hash(urlunsplit(teile._replace(query='', fragment='')))}", None, None


def material_id_v1(slot: str, entry: dict, scope: str) -> str:
    """Stabile Material-ID eines Schema-1-Eintrags (material, uebungen oder foerder)."""
    return _identitaet(slot, entry, scope)[0]


def _teile(slot: str, entry: dict) -> tuple[dict, dict, dict]:
    """Eintrag -> (Inhaltsangaben, Standangaben, Einsatzangaben)."""
    stand = {k: v for k, v in entry.items() if k in _VERSION_KEYS[slot]}
    rest = {k: v for k, v in entry.items() if k not in _VERSION_KEYS[slot]}
    if slot == "uebungen":
        return ({k: v for k, v in rest.items() if k in _UEBUNG_INHALT}, stand,
                {k: v for k, v in rest.items() if k not in _UEBUNG_INHALT})
    if slot == "material":
        return ({k: v for k, v in rest.items() if k not in _MATERIAL_EINSATZ}, stand,
                {k: v for k, v in rest.items() if k in _MATERIAL_EINSATZ})
    return rest, stand, {}


def _item_felder(slot: str, inhalt: dict) -> dict:
    felder, props = {}, {}
    for key, value in inhalt.items():
        if key in _ITEM_FIELDS[slot] and _text(value):
            felder[_ITEM_FIELDS[slot][key]] = value
        else:
            props[key] = value
    return {**felder, "props": props}


def _version(stand: dict, start: str | None, kennung: str) -> ContentVersion:
    felder, dateien, props = {}, [], {}
    for key, value in stand.items():
        if key == "v" and _text(value):
            felder["revision"] = value
        elif key == "sha256" and isinstance(value, str) and _SHA256_RE.fullmatch(value):
            felder["sha256"] = value
        elif key in _FILE_ROLES and _text(value):
            dateien.append({"role": key, "href": value})
        else:
            props[key] = value
    return ContentVersion(version=kennung, entry=start, files=dateien, props=props, **felder)


def _versionskennung(stand: dict, start: str | None, vergeben: set[str]) -> str:
    v, sha = stand.get("v"), stand.get("sha256")
    if isinstance(v, str) and _VERSION_RE.fullmatch(v):
        basis = v
    elif isinstance(sha, str) and _SHA256_RE.fullmatch(sha):
        basis = sha[:16]
    else:
        basis = f"h-{_hash([stand, start])[:16]}"
    if basis in vergeben:   # gleiche Kennung, anderer Stand (z. B. Kopie in einem anderen Verzeichnis)
        basis = f"{basis[:55]}-{_hash([stand, start])[:8]}"
    return basis


class _Aufbau:
    """Sammelt Inhalte, Versionen und Altbestandsangaben beim Einlesen eines Manifests."""

    def __init__(self, scope: str):
        self.scope = scope
        self.items: dict[str, dict] = {}
        self.overrides: dict[str, dict] = {}
        self.derived: list[str] = []

    def einsatz(self, slot: str, entry: dict, placement_id: str, aliases: list[str]) -> Placement:
        material_id, player, start = _identitaet(slot, entry, self.scope)
        inhalt, stand, attrs = _teile(slot, entry)
        eintrag = self.items.get(material_id)
        if eintrag is None:
            eintrag = self.items[material_id] = {"slot": slot, "player": player, "inhalt": inhalt, "versionen": []}
        elif eintrag["inhalt"] != inhalt:
            self.overrides[placement_id] = inhalt
        versionen = eintrag["versionen"]
        kennung = next((k for k, s, e in versionen if s == stand and e == start), None)
        if kennung is None:
            kennung = _versionskennung(stand, start, {k for k, _, _ in versionen})
            versionen.append((kennung, stand, start))
        return Placement(placement_id=placement_id, material_id=material_id, version=kennung,
                         aliases=aliases, attrs=attrs)

    def inhalte(self) -> dict[str, ContentItem]:
        return {mid: ContentItem(material_id=mid, category=_CATEGORY[e["slot"]], player=e["player"],
                                 versions=[_version(s, start, k) for k, s, start in e["versionen"]],
                                 **_item_felder(e["slot"], e["inhalt"]))
                for mid, e in self.items.items()}


def _aliases(slot: str, entry: dict, refs: list[str], datum: Any) -> list[str]:
    if slot == "uebungen" and _text(entry.get("set")):
        return list(dict.fromkeys([*(einsatz_key(ref, entry["set"]) for ref in refs), entry["set"]]))
    if slot == "material" and _text(entry.get("name")) and _text(datum):
        return [f"{datum}|{entry['name']}"]
    return []


def _collection(stunde: Any, aufbau: _Aufbau) -> Collection:
    if not isinstance(stunde, dict):
        raise ValueError("Stunde ist kein Objekt.")
    kennung = stunden_id(stunde)
    if not isinstance(kennung, str):
        raise ValueError("Ungültige Stundenkennung.")
    explizit = isinstance(stunde.get("id"), str) and bool(stunde["id"])
    if not explizit:
        aufbau.derived.append(kennung)
    felder, props, aliases, bereiche = {}, {}, (), []
    for key, value in stunde.items():
        if key == "id" and explizit:
            continue
        if (key == "id_alt" and isinstance(value, list) and value
                and all(isinstance(a, str) and _ALIAS_RE.fullmatch(a) for a in value)):
            aliases = tuple(value)
        elif key in _STUNDE and _text(value):
            felder[_STUNDE[key]] = value
        elif key in SLOTS and isinstance(value, list) and all(isinstance(e, dict) for e in value):
            bereiche.append((key, value))
        else:
            props[key] = value
    refs = list(dict.fromkeys(x for x in (kennung, *aliases, felder.get("date")) if x))
    sections = []
    for slot, eintraege in bereiche:
        gesehen: dict[str, int] = {}
        entries = []
        for entry in eintraege:
            schluessel = _schluessel(entry.get({"material": "name", "uebungen": "set", "foerder": "id"}[slot]))
            gesehen[schluessel] = gesehen.get(schluessel, 0) + 1
            if gesehen[schluessel] > 1:
                schluessel = f"{schluessel}:{gesehen[schluessel]}"
            entries.append(aufbau.einsatz(slot, entry, f"{kennung}:{slot}:{schluessel}",
                                          _aliases(slot, entry, refs, felder.get("date"))))
        sections.append(Section(slug=slot, entries=entries))
    return Collection(collection_id=kennung, kind="lesson", aliases=aliases, sections=sections,
                      props=props, **felder)


def from_manifest_v1(manifest: Any, scope: str) -> Catalog:
    """Katalog aus einem veröffentlichten Schema-1-Manifest. ValueError bei fremdem Format."""
    if (not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or manifest["schema"] != 1
            or not isinstance(manifest.get("stunden"), list)):
        raise ValueError("Kein Klassenmanifest mit Schema 1.")
    if manifest.get("klasse", scope) != scope:
        raise ValueError("Manifest gehört zu einer anderen Klasse.")
    aufbau = _Aufbau(scope)
    collections = [_collection(stunde, aufbau) for stunde in manifest["stunden"]]
    generated = manifest.get("generated")
    props = {k: v for k, v in manifest.items()
             if k not in ("schema", "stunden") and not (k == "generated" and _text(generated))}
    return Catalog(scope=scope, generated=generated if _text(generated) else None, collections=collections,
                   items=aufbau.inhalte(), props=props,
                   legacy_v1={"derived_ids": aufbau.derived, "overrides": aufbau.overrides})


# --- Rückübersetzung ---------------------------------------------------------------------

def _legacy(catalog: Catalog) -> dict:
    return thaw(catalog.legacy_v1) if catalog.legacy_v1 else {}


def _zusammen(*teile: dict) -> dict:
    """Teilangaben vereinigen; gleiche Schlüssel aus zwei Teilen wären ein stiller Verlust."""
    out: dict = {}
    for teil in teile:
        doppelt = out.keys() & teil.keys()
        if doppelt:
            raise ValueError(f"Angaben überschneiden sich: {sorted(doppelt)}")
        out.update(teil)
    return out


def item_fields_v1(item: ContentItem, slot: str) -> dict:
    """Inhaltsangaben eines Katalogeintrags im Schema-1-Format des Bereichs."""
    kanonisch = {legacy: getattr(item, feld) for legacy, feld in _ITEM_FIELDS[slot].items()
                 if getattr(item, feld) is not None}
    return _zusammen(thaw(item.props), kanonisch)


def version_fields_v1(version: ContentVersion) -> dict:
    """Standangaben einer Version im Schema-1-Format."""
    kanonisch = {datei.role: datei.href for datei in version.files}
    if version.revision is not None:
        kanonisch["v"] = version.revision
    if version.sha256 is not None:
        kanonisch["sha256"] = version.sha256
    return _zusammen(thaw(version.props), kanonisch)


def placement_v1(catalog: Catalog, slot: str, placement: Placement) -> dict:
    """Ein Einsatz als Schema-1-Eintrag."""
    override = _legacy(catalog).get("overrides", {}).get(placement.placement_id)
    inhalt = override if override is not None else item_fields_v1(catalog.items[placement.material_id], slot)
    return _zusammen(inhalt, version_fields_v1(catalog.version_of(placement)), thaw(placement.attrs))


def to_manifest_v1(catalog: Catalog) -> dict:
    """Schema-1-Projektion für bestehende Clients. Kurse haben keine Schema-1-Form und fehlen."""
    abgeleitet = set(_legacy(catalog).get("derived_ids", []))
    stunden = []
    for collection in catalog.collections:
        if collection.kind != "lesson":
            continue
        stunde: dict[str, Any] = {} if collection.collection_id in abgeleitet else {"id": collection.collection_id}
        for legacy, feld in _STUNDE.items():
            if getattr(collection, feld) is not None:
                stunde[legacy] = getattr(collection, feld)
        if collection.aliases:
            stunde["id_alt"] = list(collection.aliases)
        stunde = _zusammen(stunde, thaw(collection.props))
        for section in collection.sections:
            if section.slug not in SLOTS:
                raise ValueError(f"Abschnitt {section.slug!r} hat keine Schema-1-Form.")
            stunde[section.slug] = [placement_v1(catalog, section.slug, p) for p in section.entries]
        stunden.append(stunde)
    out: dict[str, Any] = {"schema": 1}
    if catalog.generated is not None:
        out["generated"] = catalog.generated
    return {**_zusammen(out, thaw(catalog.props)), "stunden": stunden}


def conflicts_v1(catalog: Catalog) -> list[PlacementRef]:
    """Einsätze, deren Inhaltsangaben vom Katalogeintrag abweichen (doppelt gepflegte Metadaten)."""
    overrides = _legacy(catalog).get("overrides", {})
    return [ref for ref in catalog.placement_refs() if ref.placement.placement_id in overrides]
