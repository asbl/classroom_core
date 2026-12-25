import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit

from .catalog.manifest_v1 import display_item_for_placement, placement_v1, to_manifest_v1
from .catalog.model import thaw
from .catalog.release import ReleaseNotFoundError, ReleaseStateError
from .catalog.schema_v1 import einsatz_key, einsatz_teile
from .diagnose import (boegen as diagnose_boegen, bogen_key, bogen_werte, gueltige_werte,
                       gueltiges_event as diagnose_event_gueltig)
from .feedback import gueltiges_event as feedback_event_gueltig
from .diagnose import GERAET_RE, pruefungen
from .klasse import hervorgehoben, loesungen_gesperrt
from .kompetenztest import TestFehler, anfrage, lade_test
from .kompetenztest_attempts import freigabe_aus_query, start_versuch, wert_versuch
from .userstorage import save_diagnosis, save_view_result, view_diagnose
from .view_releases import read_jpeg, select_release_details
from .view_rules import apply_rules, entries

_PARAMS = {"modus", "stufe", "profil", "lock", "runde", "seed", "werkzeug", "leise",
           "beispiel", "nichtleser", "klasse", "leicht"}


class LearningInputError(ValueError):
    """Die Operation ist sichtbar, aber ihre Eingaben sind ungültig."""


def _flags(catalog, ref):
    if ref.section.slug in ("material", "foerder") and catalog.legacy_v1 is not None:
        return placement_v1(catalog, ref.section.slug, ref.placement)
    item = catalog.items[ref.placement.material_id]
    return {**thaw(item.props), **thaw(ref.placement.attrs)}


def _target(catalog, ref, *, solution=False):
    placement = ref.placement
    item = display_item_for_placement(catalog, placement)
    version = catalog.version_of(placement)
    if not solution and item.category == "exercise" and item.player == "lernapp":
        href = version.entry
        set_id = placement.attrs.get("set")
        url = placement.attrs.get("url", "")
        if not (href and href.startswith(catalog.scope + "/apps/") and href.endswith(".html")
                and isinstance(set_id, str) and set_id and isinstance(url, str)):
            return None
        try:
            params = {k: v for k, v in parse_qsl(urlsplit(url).query) if k in _PARAMS}
        except ValueError:
            return None
        params["embed"] = "1"
        return href, urlencode(params), einsatz_key(ref.collection.collection_id, set_id)
    if not solution and item.category == "exercise" and item.player == "test":
        href, set_id = version.entry, placement.attrs.get("set")
        if not (href and href.startswith(catalog.scope + "/tests/") and isinstance(set_id, str) and set_id):
            return None
        teil = dict(parse_qsl(urlsplit(placement.attrs.get("url") or "").query)).get("kompetenzen")
        return (href, urlencode({"kompetenzen": teil}) if teil else "",
                einsatz_key(ref.collection.collection_id, set_id))
    if (item.category not in ("material", "support")
            or (item.kind == "loesung") != solution):
        return None
    href = version.file("pdf")
    if not href or not href.lower().endswith(".pdf") or not href.startswith(catalog.scope + "/"):
        return None
    flags = _flags(catalog, ref)
    if flags.get("lizenz_gesperrt") or flags.get("online") is False:
        return None
    return href, "", ""


def _group_key(value):
    value = (value or "").strip().casefold()
    match = re.fullmatch(r"0*([0-9]+)(.*)", value)
    return f"{int(match[1])}{match[2]}" if match else value


def group_matches(lesson_group, code_group):
    """Vergleicht Gruppen ohne Großschreibung/Nullen; erlaubt nur Untergruppen des Codes."""
    lesson = _group_key(lesson_group)
    if not lesson:
        return True
    code = _group_key(code_group)
    return code == lesson or code.startswith(lesson + "-")


def _diagnose_items(value):
    items = []
    for item in thaw(value) if isinstance(value, (list, tuple)) else []:
        if not isinstance(item, dict) or not re.fullmatch(r"\d{1,3}", str(item.get("nr") or "")):
            continue
        entry = {"nr": str(item["nr"]), "text": str(item.get("text") or "")}
        if isinstance(item.get("tipp"), str) and item["tipp"]:
            entry["tipp"] = item["tipp"]
        if isinstance(item.get("beispiel"), str) and item["beispiel"]:
            entry["beispiel"] = item["beispiel"]
        if isinstance(item.get("kompetenzen"), list):
            entry["kompetenzen"] = [k for k in item["kompetenzen"] if isinstance(k, str)]
        if isinstance(item.get("test"), str):
            entry["test"] = item["test"]
        items.append(entry)
    return items


def _highlight(lesson, highlights):
    refs = set(lesson.get("refs", ()))
    for highlight in highlights:
        datum = highlight["stunde"]
        if datum not in refs:
            continue
        einheit = highlight["einheit"]
        if einheit and f"{datum}|{einheit}" not in refs and f"{datum}|" not in refs:
            continue
        return highlight
    return None


def _test_befehl(who, payload, data, action, db):
    """Fassung ausgeben oder einen serverseitigen Versuch werten; nur Punkte speichern."""
    try:
        test = lade_test(data)
        kennungen, attempt, antworten = anfrage(payload)
        erlaubt = freigabe_aus_query(test, action.get("query"))
        owner = f"code:{who['id']}:{action['token']}"
        if antworten is None:
            if attempt is not None:
                raise TestFehler("Ungültiger Testversuch.")
            return {"antwort": start_versuch(db, test, data, kennungen, owner, erlaubt), "event": None}
        if attempt is None:
            raise TestFehler("Testversuch fehlt.")
        ergebnis, attempt = wert_versuch(db, test, data, kennungen, attempt, antworten, owner, erlaubt)
    except TestFehler as error:
        raise LearningInputError(str(error)) from error
    stunde, set_id = einsatz_teile(action["progress"])
    event = {"kompetenzen": {k["id"]: [k["richtig"], k["gesamt"]] for k in ergebnis["kompetenzen"]}}
    geraet = payload.get("geraet")
    if who["kind"] == "klasse" and geraet is not None:
        if not isinstance(geraet, str) or not GERAET_RE.fullmatch(geraet):
            raise LearningInputError("Ungültige Gerätekennung.")
        event["geraet"] = geraet
    return {"antwort": ergebnis, "event": {"event_id": attempt, "stunde": stunde, "set_id": set_id,
                                           "version": action.get("version", ""), "data": event}}


def _seite(catalog, ref, flags):
    """HTML-Lesefassung, Folien oder Deck eines freigegebenen Materials; fremde Adressen nicht."""
    item = catalog.items[ref.placement.material_id]
    if (item.category not in ("material", "support") or item.kind not in ("presentation", "qmd")
            or flags.get("lizenz_gesperrt") or flags.get("online") is False):
        return None
    version = catalog.version_of(ref.placement)
    dateien = {datei.role: datei.href for datei in version.files}
    url = flags.get("url")
    if not isinstance(url, str) or not ("url" in dateien or "deck" in dateien):
        return None
    betrachter = (version.props.get("hashes") or {}).get("viewer") if "deck" in dateien else None
    return {"seite": url, "betrachter": betrachter,
            "aktion": "Präsentieren" if item.kind == "presentation" else "Lesen"}


def learning_content(root, view, group, token=None, operation=None, *, db, who=None, payload=None):
    """Erneut gegen die aktuelle Auswahl prüfen, auch bei direkten Dateiabrufen."""
    if token is not None and who is None:
        raise ReleaseNotFoundError("Material nicht verfügbar.")
    selection = select_release_details(
        root, view.scope, "material", view.selected_release, preview=True, learning=True)
    directory, selected = selection.directory, selection.release_id
    outline, images = selection.outline, selection.images
    catalog = selection.catalog
    try:
        manifest = to_manifest_v1(catalog)
    except ValueError:
        manifest = None
    locks = loesungen_gesperrt(db, None, view.scope, manifest=manifest) if manifest is not None else {}
    boegen = diagnose_boegen(manifest) if manifest is not None else []
    gespeichert = view_diagnose(db, who["id"]) if who and who["kind"] == "einzeln" else {}
    actions, targets, extras = {}, {}, {}
    parents, operation_meta, tests = {}, {}, {}
    seiten = {}
    diagnose_seen = set()
    for ref in catalog.placement_refs():
        if ref.section.hidden or not group_matches(ref.collection.group, group):
            continue
        item = catalog.items[ref.placement.material_id]
        if item.visibility != "public":
            continue
        key = hashlib.sha256(ref.placement.placement_id.encode()).hexdigest()
        handle = hashlib.sha256(f"{selected}/{key}".encode()).hexdigest()
        flags = _flags(catalog, ref)
        name = flags.get("name")
        if item.kind == "loesung":
            parent = parents.get((ref.collection.collection_id, flags.get("zu")))
            if not parent:
                continue
            target = _target(catalog, ref, solution=True)
            lock = locks.get(f"{ref.collection.date}|{name}") if ref.collection.date and name else None
            record = {}
            if target and not lock:
                href, query, progress = target
                record["action"] = {"token": handle, "query": query, "progress": progress}
                record["action"]["type"] = "pdf"
                targets[handle] = href
            if lock:
                record["lock"] = lock
            if record:
                extras.setdefault(parent, {}).setdefault("solutions", []).append(record)
            continue
        seite = _seite(catalog, ref, flags)
        if seite:
            kennung = hashlib.sha256(f"{selected}/{key}/seite".encode()).hexdigest()
            extras.setdefault(key, {})["seite"] = {"token": kennung, "aktion": seite["aktion"]}
            seiten[kennung] = {"release": selected, "einsatz": key, "seite": seite["seite"],
                               "betrachter": seite["betrachter"]}
        target = _target(catalog, ref)
        if target:
            href, query, progress = target
            version = catalog.version_of(ref.placement)
            actions[key] = {"token": handle, "query": query, "progress": progress,
                            "version": version.revision or version.version,
                            "type": ("test" if item.player == "test" else "app" if progress else "pdf")}
            targets[handle] = href
            if item.player == "test":
                tests[ref.collection.collection_id, ref.placement.attrs["set"]] = handle
        if item.category not in ("material", "support") or not isinstance(name, str) or not name:
            continue
        parents[(ref.collection.collection_id, name)] = key
        extra = extras.setdefault(key, {})
        extra["name"] = name
        if target:
            extra["feedback"] = {"token": handle}
        items = _diagnose_items(flags.get("diagnose"))
        if not items or ref.collection.collection_id in diagnose_seen:
            continue
        bogen = next((b for b in boegen if b["stunden_id"] == ref.collection.collection_id
                      and b["name"] == name), None)
        if not bogen:
            continue
        diagnose_seen.add(ref.collection.collection_id)
        value, erst = (bogen_werte(gespeichert, view.scope, bogen)
                       if who and who["kind"] == "einzeln" else (None, None))
        current = bogen_key(view.scope, bogen)
        aliases = [f"{view.scope}|{sid}|{name}" for sid in bogen["stunden_aliasse"]]
        if bogen["alt_eindeutig"]:
            aliases.append(f"{view.scope}|{bogen['datum']}|{name}")
        extra["diagnose"] = {"token": handle, "items": items, "collection": ref.collection.collection_id,
                             "geprueft": (pruefungen(db, bogen, who["id"]).get((who["id"], ""), {})
                                          if who and who["kind"] == "einzeln" else {}), "key": current,
                             "aliases": list(dict.fromkeys(a for a in aliases if a != current)),
                             "value": value or {}, "erst": erst}
        operation_meta[handle] = bogen
    filtered = apply_rules(outline, view.rules, actions=actions, extras=extras)
    # Einen Test nur anbieten, wenn er in dieser Ansicht auch freigegeben ist.
    sichtbar = {entry["action"]["token"] for lesson in filtered for entry in entries(lesson) if entry.get("action")}
    for lesson in filtered:
        for entry in entries(lesson):
            if entry.get("diagnose"):
                collection = entry["diagnose"].pop("collection")
                for item in entry["diagnose"]["items"]:
                    handle = tests.get((collection, item.pop("test", None)))
                    if handle in sichtbar:
                        item["test"] = handle
    highlights = hervorgehoben(db, view.scope)
    for lesson in filtered:
        highlight = _highlight(lesson, highlights)
        if highlight:
            lesson["highlight"] = highlight
    if token is None:
        return filtered
    if operation in ("feedback", "diagnose"):
        for lesson in filtered:
            for entry in entries(lesson):
                candidate = entry.get(operation)
                action = entry.get("action")
                uebung = operation == "feedback" and not candidate and action and action.get("progress")
                if uebung:
                    candidate = action
                if not candidate or candidate["token"] != token:
                    continue
                if not isinstance(payload, dict):
                    raise LearningInputError("JSON-Objekt erwartet.")
                if operation == "feedback":
                    text = payload.get("text")
                    if text is not None and not isinstance(text, str):
                        raise LearningInputError("Ungültiger Feedback-Text.")
                    stunde, set_id = einsatz_teile(action["progress"]) if uebung else (lesson["event"], None)
                    data = {"material": (set_id or entry["name"])[:128], "titel": entry["title"][:200],
                            "wert": payload.get("wert")}
                    if payload.get("grund") is not None:
                        data["grund"] = payload["grund"]
                    if text and text.strip():
                        data["text"] = text.strip()[:280]
                    if who["kind"] == "klasse" and payload.get("geraet") is not None:
                        data["geraet"] = payload["geraet"]
                    if not feedback_event_gueltig(data):
                        raise LearningInputError("Ungültiges Feedback.")
                    return {"stunde": stunde, "set_id": set_id, "data": data,
                            "version": action.get("version", "") if uebung else ""}
                werte, vorher = payload.get("werte"), payload.get("vorher", {})
                if not gueltige_werte(werte) or not gueltige_werte(vorher):
                    raise LearningInputError("Ungültige Einschätzung.")
                bogen = operation_meta.get(token)
                if not bogen or werte.keys() - {item["nr"] for item in bogen["items"]}:
                    raise LearningInputError("Der Bogen wurde geändert. Bitte neu laden.")
                if who["kind"] == "einzeln":
                    return {"storage": True, "bogen": bogen, "vorher": vorher, "werte": werte}
                data = {"bogen": entry["name"], "werte": werte}
                if payload.get("geraet") is not None:
                    data["geraet"] = payload["geraet"]
                if not diagnose_event_gueltig(data):
                    raise LearningInputError("Ungültige Einschätzung.")
                return {"storage": False, "stunde": lesson["event"], "data": data, "werte": werte}
        raise ReleaseNotFoundError("Material nicht verfügbar.")
    if operation == "seite":
        sichtbare = {entry["seite"]["token"] for lesson in filtered for entry in entries(lesson) if "seite" in entry}
        if token not in sichtbare:
            raise ReleaseNotFoundError("Material nicht verfügbar.")
        return seiten[token]
    for lesson in filtered:
        for entry in entries(lesson):
            candidates = [entry]
            if operation == "pdf":
                candidates.extend(entry.get("solutions", ()))
            for candidate in candidates:
                action = candidate.get("action")
                if not action or action["token"] != token:
                    continue
                if operation == "bild" and candidate.get("thumbnail") in images:
                    return read_jpeg(directory, selected, *images[candidate["thumbnail"]])
                if operation == "stand" and action["type"] == "app":
                    stunde, set_id = einsatz_teile(action["progress"])
                    return {"key": action["progress"], "stunde": stunde, "set_id": set_id,
                            "version": action.get("version", "")}
                if operation != action["type"]:
                    raise ReleaseNotFoundError("Material nicht verfügbar.")
                href = targets[token]
                data = selection.read_artifact(href)
                if operation == "test":
                    return _test_befehl(who, payload, data, action, db)
                if operation == "pdf" and not data.startswith(b"%PDF-"):
                    raise ReleaseStateError("Ungültiges PDF.")
                return data
    raise ReleaseNotFoundError("Material nicht verfügbar.")


def _insert_event(db, code_id, event):
    db.execute(
        "INSERT OR IGNORE INTO events(event_id, code_id, ts, received, type, set_id, stunde, version, data)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (event["id"], code_id, event["ts"], event["received"], event["type"], event["set_id"],
         event["stunde"], event["version"], json.dumps(event["data"], ensure_ascii=False)))


def _event(who, event_type, *, event_id=None, set_id=None, stunde=None, version="", data=None):
    now = datetime.now(timezone.utc)
    return {"id": event_id or uuid.uuid4().hex, "ts": int(now.timestamp()),
            "received": now.isoformat(timespec="seconds"), "type": event_type,
            "set_id": set_id, "stunde": stunde or None, "version": version,
            "data": data or {}}


def complete_session(db, who):
    """Eine autorisiert geöffnete Lernübersicht als Sitzung zählen."""
    with db:
        _insert_event(db, who["id"], _event(who, "session", data={"kind": "start"}))


def complete_round(db, who, command, result, event_id=None):
    """Runde und optional den Einzelcode-Lernstand atomar speichern."""
    event = _event(who, "round", event_id=event_id, set_id=command["set_id"],
                   stunde=command["stunde"], version=command["version"],
                   # ansicht: Die Runde kommt ohne einzelne Aufgaben-Events und zählt deshalb selbst.
                   data={"ansicht": 1} | {key: result[key] for key in
                         ("stars", "correct", "total", "withHelp", "durationMs", "errors") if key in result})
    result.pop("errors", None)      # Fehlertypen gehören nicht in den Lernstand
    result["ts"] = event["ts"]

    def write():
        _insert_event(db, who["id"], event)

    if who["kind"] == "einzeln":
        return save_view_result(db, who["id"], command["key"], result, write=write)
    with db:
        write()
    return result


def complete_test(db, who, command):
    """Punkte je Kompetenz festhalten. Antworten und Aufgabentexte werden nicht gespeichert."""
    if command["event"]:
        with db:
            _insert_event(db, who["id"], _event(who, "test", **command["event"]))
    return command["antwort"]


def complete_learning_action(db, who, operation, command):
    """Nach der erneuten View-/Code-Prüfung genau eine autorisierte Lernaktion speichern."""
    if operation == "diagnose" and command["storage"]:
        return {"ok": True, **save_diagnosis(db, who, command["bogen"], command["vorher"], command["werte"])}
    with db:
        _insert_event(db, who["id"], _event(
            who, operation, stunde=command["stunde"], set_id=command.get("set_id"),
            version=command.get("version", ""), data=command["data"]))
    result = {"ok": True}
    if operation == "diagnose":
        result["value"] = command["werte"]
    return result
