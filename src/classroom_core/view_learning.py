"""Lernzugriff ausschließlich auf ausgewählte Einsätze eines Material-Releases."""

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from .catalog.manifest_v1 import display_item_for_placement, placement_v1
from .catalog.release import ReleaseNotFoundError, ReleaseStateError
from .catalog.schema_v1 import einsatz_key
from .view_releases import _selection, read_artifact, read_jpeg
from .view_rules import apply_rules, entries

_PARAMS = {"modus", "stufe", "profil", "lock", "runde", "seed", "werkzeug", "leise",
           "beispiel", "nichtleser", "klasse", "leicht"}


def _target(catalog, ref):
    placement = ref.placement
    item = display_item_for_placement(catalog, placement)
    version = catalog.version_of(placement)
    if item.category == "exercise" and item.player == "lernapp":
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
    if item.category not in ("material", "support") or item.kind == "loesung":
        return None
    href = version.file("pdf")
    if not href or not href.lower().endswith(".pdf") or not href.startswith(catalog.scope + "/"):
        return None
    flags = placement_v1(catalog, ref.section.slug, placement) if catalog.legacy_v1 and ref.section.slug in (
        "material", "foerder") else item.props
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


def learning_content(root, view, group, token=None, operation=None):
    """Erneut gegen die aktuelle Auswahl prüfen, auch bei direkten Dateiabrufen."""
    _, directory, _, selected, outline, images, envelope = _selection(
        root, view.scope, "material", view.selected_release, True)
    actions, targets = {}, {}
    for ref in envelope.catalog.placement_refs():
        if ref.section.hidden or not group_matches(ref.collection.group, group):
            continue
        item = envelope.catalog.items[ref.placement.material_id]
        if item.visibility != "public" or item.kind == "loesung":
            continue
        target = _target(envelope.catalog, ref)
        if not target:
            continue
        key = hashlib.sha256(ref.placement.placement_id.encode()).hexdigest()
        handle = hashlib.sha256(f"{selected}/{key}".encode()).hexdigest()
        href, query, progress = target
        actions[key] = {"token": handle, "query": query, "progress": progress}
        targets[handle] = href
    filtered = apply_rules(outline, view.rules, actions=actions)
    if token is None:
        return filtered
    for lesson in filtered:
        for entry in entries(lesson):
            action = entry.get("action")
            if not action or action["token"] != token:
                continue
            if operation == "bild" and entry.get("thumbnail") in images:
                return read_jpeg(directory, selected, *images[entry["thumbnail"]])
            if operation == "stand" and action["progress"]:
                return action["progress"]
            if operation != ("app" if action["progress"] else "pdf"):
                break
            href = targets[token]
            data = read_artifact(directory, selected, href, envelope.artifacts[href])
            if operation == "pdf" and not data.startswith(b"%PDF-"):
                raise ReleaseStateError("Ungültiges PDF.")
            return data
    raise ReleaseNotFoundError("Material nicht verfügbar.")
