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
- Kompetenztest: `test:<klasse>:<name>` (kompetenztest.py)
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
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .model import Catalog, Collection, ContentItem, ContentVersion, Placement, PlacementRef, Section, thaw
from .schema_v1 import EIGENE_HOSTS, einsatz_key, lernapp_id, lernapp_pfad, stunden_id, test_id, test_pfad, webroot_pfad

SLOTS = ("material", "uebungen", "foerder")
_CATEGORY = {"material": "material", "uebungen": "exercise", "foerder": "support"}

# Inhaltsfelder: Quellfeld -> kanonisches Feld. Nur nichtleere Texte werden kanonisch.
_ITEM_FIELDS = {
    "material": {"titel": "title", "kind": "kind", "rolle": "role", "lizenz": "license",
                 "subject": "subject", "topic_id": "topic", "subtopic": "subtopic"},
    "uebungen": {"subject": "subject", "topic_id": "topic", "subtopic": "subtopic"},
    "foerder": {"titel": "title"},
}
_VERSION_KEYS = {"material": ("pdf", "thumb", "html", "url", "quelle", "renderpaket", "deck", "html_art", "hashes", "artifacts",
                              "sha256", "v"), "uebungen": ("v", "sha256"),
                 "foerder": ("pdf",)}
_FILE_ROLES = ("pdf", "thumb", "html", "url", "quelle", "renderpaket", "deck")
# Dürfen auch woanders hinzeigen (fremde Seite, Betrachter mit Parametern) und bleiben dann Angaben.
_VERWEIS_ROLES = ("url", "quelle", "renderpaket", "deck")
_UEBUNG_INHALT = frozenset({"app", "app_thema", "subject", "topic_id", "subtopic"})
_MATERIAL_EINSATZ = frozenset({"name", "zu"})
_STUNDE = {"titel": "title", "datum": "date", "due": "due", "lerngruppe": "group", "thema": "topic",
           "einheit": "unit", "einheit_titel": "unit_title"}

_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,96}")
_ALIAS_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}")
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SHA256_RE = re.compile(r"[a-f0-9]{64}")


def _text(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 2048


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]


def _schluessel(raw: Any) -> str:
    return raw if isinstance(raw, str) and _NAME_RE.fullmatch(raw) else f"h-{_hash(raw)}"


def datei_pfad(href: str, scope: str) -> str:
    """Verweis auf eine Datei, normalisiert auf den Pfad relativ zum Webroot (schema_v1.webroot_pfad).
    Fremde URLs bleiben ohne Fragment erhalten, ungültige Verweise unverändert."""
    try:
        pfad = webroot_pfad(href, scope)
    except ValueError:
        return href
    return urlunsplit(urlsplit(href)._replace(fragment="")) if pfad is None else pfad


def _paketdatei(value: Any) -> bool:
    """Verweis auf genau eine Datei des eigenen Bestands, ohne Parameter oder Sprungmarke."""
    if not _text(value):
        return False
    try:
        teile = urlsplit(value)
    except ValueError:
        return False
    eigen = not (teile.scheme or teile.netloc) or teile.hostname in EIGENE_HOSTS
    return eigen and not (teile.query or teile.fragment)


def _identitaet(slot: str, entry: dict, scope: str) -> tuple[str, str | None, str | None]:
    """(material_id, player, startdatei) eines Eintrags."""
    if slot == "material":
        pdf = entry.get("pdf")
        if _text(pdf):
            return f"doc:{scope}:h-{_hash(datei_pfad(pdf, scope))}", None, None
        # Ohne PDF trennt die Datei: `name` ist nur innerhalb einer Stunde eindeutig.
        for feld in ("deck", "url"):
            if _paketdatei(entry.get(feld)):
                return f"doc:{scope}:h-{_hash(datei_pfad(entry[feld], scope))}", None, None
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
    app = None if (teile.scheme or teile.netloc) else lernapp_pfad(teile.path, scope)
    if app:
        return lernapp_id(app[0]), "lernapp", app[1]
    test = None if (teile.scheme or teile.netloc) else test_pfad(teile.path, scope)
    if test:
        return test_id(test[0], test[1]), "test", test[2]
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
        elif key in _FILE_ROLES and _text(value) and (key not in _VERWEIS_ROLES or _paketdatei(value)):
            dateien.append({"role": key, "href": value})
        else:
            props[key] = value
    # Die Foliennavigation hat kein eigenes Manifestfeld, gehört aber zum Stand.
    for artefakt in stand.get("artifacts") or ():
        if artefakt.get("role") == "script":
            dateien.append({"role": "script", "href": artefakt["path"]})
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


def exercise_thumbnails(catalog: Catalog) -> set[str]:
    """Lokale Bilder gehören zum Einsatz, da Modus und Stufe je App variieren."""
    paths = set()
    for ref in catalog.placement_refs():
        if ref.section.slug != "uebungen":
            continue
        thumb = ref.placement.attrs.get("thumb")
        if thumb is None or thumb == "":
            continue
        if not isinstance(thumb, str):
            raise ValueError("Ungültiges Übungsvorschaubild.")
        path = webroot_pfad(thumb, catalog.scope)
        if path is not None:
            paths.add(path)
    return paths


def normalize_paths_for_release(catalog: Catalog) -> Catalog:
    """Normalisiert Dateipfade und bewahrt die Schema-1-Quellpfade in `legacy_v1`.

    Die kanonischen Pfade werden für Release-Artefakte verwendet. `to_manifest_v1`
    setzt über `source_paths` wieder die ursprünglichen Dateiverweise ein, sodass
    die Schema-1-Projektion unverändert bleibt. Mehrfaches Anwenden ist idempotent.
    """
    raw = json.loads(catalog.model_dump_json(by_alias=True))
    legacy = thaw(catalog.legacy_v1) if catalog.legacy_v1 else {}
    previous = legacy.get("source_paths", {})
    if not isinstance(previous, dict):
        raise ValueError("Ungültige Quellpfade in legacy_v1.")
    source_paths: dict[str, Any] = {}
    for material_id, item in raw["items"].items():
        previous_item = previous.get(material_id, {})
        if not isinstance(previous_item, dict):
            raise ValueError("Ungültige Quellpfade in legacy_v1.")
        for version in item["versions"]:
            existing = previous_item.get(version["version"])
            if existing is not None and not isinstance(existing, dict):
                raise ValueError("Ungültige Quellpfade in legacy_v1.")
            normalized_before = bool(existing) and "files" in existing and "entry" in existing
            original = existing.get("files", {}) if normalized_before else {}
            if not isinstance(original, dict):
                raise ValueError("Ungültige Quellpfade in legacy_v1.")
            files: dict[str, str] = {}
            for file in version["files"]:
                role = file["role"]
                files[role] = original.get(role, file["href"])
                if not normalized_before:
                    file["href"] = datei_pfad(file["href"], catalog.scope)
            entry = existing.get("entry") if normalized_before else version["entry"]
            if version["entry"] is not None and not normalized_before:
                version["entry"] = datei_pfad(version["entry"], catalog.scope)
            if normalized_before:
                artifact_hash = existing.get("artifact_hash", "sha256")
                if entry is not None and not isinstance(entry, str):
                    raise ValueError("Ungültiger Einstieg in legacy_v1.source_paths.")
                if not isinstance(artifact_hash, str) or artifact_hash not in {"sha256", "revision-prefix"}:
                    raise ValueError("Ungültige Hash-Semantik in legacy_v1.source_paths.")
            else:
                artifact_hash = ("revision-prefix"
                                 if item.get("player") == "lernapp" and version["entry"] is not None
                                 and version.get("revision") else "sha256")
            source_paths.setdefault(material_id, {})[version["version"]] = {
                "files": files,
                "entry": entry,
                "artifact_hash": artifact_hash,
            }
    # Historische Releases enthalten die Bild-URLs, aber noch keine Bilddateien.
    if exercise_thumbnails(catalog):
        legacy["exercise_thumbnails"] = True
    if source_paths or "source_paths" in legacy:
        legacy["source_paths"] = source_paths
        raw["legacy_v1"] = legacy
    return Catalog.model_validate(raw)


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


def version_fields_v1(version: ContentVersion, *, source_files: dict | None = None) -> dict:
    """Standangaben einer Version im Schema-1-Format."""
    dateien = {datei.role: datei.href for datei in version.files}
    if source_files is not None:
        if (not isinstance(source_files, dict) or set(source_files) != set(dateien)
                or not all(isinstance(role, str) and isinstance(href, str)
                           for role, href in source_files.items())):
            raise ValueError("Quellpfade passen nicht zur Version.")
        dateien = {role: source_files[role] for role in dateien}
    kanonisch = dict(dateien)
    kanonisch.pop("script", None)   # steht im Manifest nur im Artefaktplan
    if version.revision is not None:
        kanonisch["v"] = version.revision
    if version.sha256 is not None:
        kanonisch["sha256"] = version.sha256
    return _zusammen(thaw(version.props), kanonisch)


def display_item_for_placement(catalog: Catalog, placement: Placement) -> ContentItem:
    """Schema-1-Abweichungen nur auf Anzeigefelder dieses Einsatzes anwenden."""
    item = catalog.items[placement.material_id]
    if item.visibility != "public" or item.kind == "loesung" or not isinstance(catalog.legacy_v1, Mapping):
        return item
    overrides = catalog.legacy_v1.get("overrides")
    if not isinstance(overrides, Mapping):
        return item
    override = overrides.get(placement.placement_id)
    if not isinstance(override, Mapping):
        return item
    slot = next((key for key, category in _CATEGORY.items() if category == item.category), None)
    if slot is None:
        return item
    fields = {field: override[key] if _text(override.get(key)) else None
              for key, field in _ITEM_FIELDS[slot].items()}
    # Sichtbarkeit und alle Versionen bleiben am kanonischen Inhalt gebunden.
    return item.model_copy(update=fields)


def placement_v1(catalog: Catalog, slot: str, placement: Placement) -> dict:
    """Ein Einsatz als Schema-1-Eintrag."""
    legacy = _legacy(catalog)
    override = legacy.get("overrides", {}).get(placement.placement_id)
    inhalt = override if override is not None else item_fields_v1(catalog.items[placement.material_id], slot)
    version = catalog.version_of(placement)
    source_paths = legacy.get("source_paths", {})
    if not isinstance(source_paths, dict):
        raise ValueError("Ungültige Quellpfade in legacy_v1.")
    source_item = source_paths.get(placement.material_id, {})
    if not isinstance(source_item, dict):
        raise ValueError("Ungültige Quellpfade in legacy_v1.")
    source = source_item.get(version.version, {})
    if not isinstance(source, dict):
        raise ValueError("Ungültige Quellpfade in legacy_v1.")
    return _zusammen(inhalt, version_fields_v1(version, source_files=source.get("files")),
                     thaw(placement.attrs))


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
            if section.props:
                raise ValueError(f"Abschnittsangaben in {section.slug!r} haben keine Schema-1-Form.")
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
