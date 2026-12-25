"""Klassenmanifest Schema 1 und Webroot-Layout — die einzige Stelle mit diesem Formatwissen.

Schema 1 ist Import- und Kompatibilitätsformat (ADR 0001). Hier liegen:

- Prüfung eines Manifests beim Veröffentlichen (`pruefe_manifest_v1`, Dateien: `pruefe_material_dateien_v1`)
- Stundenkennungen und Einsatzschlüssel (`stunden_id`, `einsatz_key` …)
- Auflösung von Datei- und App-Verweisen im Webroot (`webroot_pfad`, `lernapp_pfad`, `kurs_pfad`)
- Material-IDs für Lernapps, Kompetenztests und H5P-Kurse (`lernapp_id`, `test_id`, `h5p_id`)
- Zeitsemantik von `due` (`parse_due`, Schulzeit)
- App-Versionen und eingebettete App-Manifeste (`app_versionen`, `app_manifest`)

Die Abbildung auf den Katalog steht in `manifest_v1.py`. `classroom_core.manifest` leitet für
bestehende Importe hierher weiter. Dieses Modul hängt nur von der Standardbibliothek ab.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Container
from datetime import date, datetime
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, unquote_plus, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

SCHEMA = 1
KLASSE_RE = re.compile(r"klasse-\d{2}")
STUNDE_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
# Verweise auf diese Hosts sind Dateien des eigenen Webroots.
EIGENE_HOSTS = frozenset({"material.it-teaching.de"})
# Zeitangaben ohne Zone (Manifest-`due`, Anzeige im Dashboard) meinen Schulzeit.
SCHULZEIT = ZoneInfo("Europe/Berlin")

_APP_PFAD_RE = re.compile(r"(?:/(klasse-(?:katalog|\d{2})))?/apps/([a-z0-9_]+)\.html")
_KURS_PFAD_RE = re.compile(r"/(klasse-(?:katalog|\d{2}))/kurse/([a-z0-9][a-z0-9_-]{0,63})/?")
_TEST_PFAD_RE = re.compile(r"(?:/(klasse-(?:katalog|\d{2})))?/tests/([a-z0-9][a-z0-9-]{0,79})\.json")
_MATERIALFELDER = ("name", "titel", "kind", "rolle", "gruppe", "zu", "pdf", "thumb", "url", "quelle", "renderpaket", "deck",
                   "html_art", "app_titel", "app_thema", "subject", "topic_id", "subtopic", "titel_alt", "thema_alt", "art")


# --- Zeit ----------------------------------------------------------------------------------

def parse_due(due: str | None) -> int | None:
    """`due` als Unix-Zeit; ohne Zone gilt Schulzeit („23:59“ im Manifest ist deutsche Zeit)."""
    if not due:
        return None
    try:
        moment = datetime.fromisoformat(due)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=SCHULZEIT)
    try:
        return int(moment.timestamp())
    except (OverflowError, OSError, ValueError):
        return None


# --- Kennungen -----------------------------------------------------------------------------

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


def lernapp_id(datei: str) -> str:
    return f"lernapp:{datei}"


def test_id(klasse: str, name: str) -> str:
    return f"test:{klasse}:{name}"


def h5p_id(slug: str) -> str:
    return f"h5p:{slug}"


# --- Webroot-Layout ------------------------------------------------------------------------

def webroot_pfad(href: str, klasse: str) -> str | None:
    """Verweis eines Manifests als Pfad relativ zum Webroot.

    Absolute Pfade gelten ab Webroot, relative ab dem Klassenverzeichnis, URLs der eigenen
    Hosts wie ihr Pfad. Fremde http(s)-URLs ergeben None; andere Schemata sind ungültig."""
    url = urlsplit(href)
    if url.scheme in ("http", "https") and url.netloc and url.hostname not in EIGENE_HOSTS:
        return None
    if url.scheme or url.netloc:
        if url.scheme not in ("http", "https") or url.hostname not in EIGENE_HOSTS:
            raise ValueError(f"ungültiger Materialverweis: {href!r}")
    pfad = unquote(url.path)
    return pfad[1:] if pfad.startswith("/") else f"{klasse}/{pfad}"


def lernapp_pfad(pfad: str, klasse: str | None = None) -> tuple[str, str] | None:
    """(datei, Webroot-Pfad) einer Lernapp `/klasse-…/apps/<datei>.html`.

    Ohne Klasse muss der Pfad sie enthalten; mit Klasse gilt `/apps/<datei>.html` als deren App."""
    treffer = _APP_PFAD_RE.fullmatch(pfad or "")
    if not treffer or not (treffer.group(1) or klasse):
        return None
    return treffer.group(2), f"/{treffer.group(1) or klasse}/apps/{treffer.group(2)}.html"


def test_pfad(pfad: str, klasse: str | None = None) -> tuple[str, str, str] | None:
    """(klasse, name, Webroot-Pfad) eines Kompetenztests `/klasse-…/tests/<name>.json`."""
    treffer = _TEST_PFAD_RE.fullmatch(pfad or "")
    if not treffer or not (treffer.group(1) or klasse):
        return None
    klasse = treffer.group(1) or klasse
    return klasse, treffer.group(2), f"/{klasse}/tests/{treffer.group(2)}.json"


def test_datei(klasse: str, name: str) -> str | None:
    """Pfad der Testdatei relativ zum Webroot oder None bei ungültigen Angaben."""
    test = test_pfad(f"/{klasse}/tests/{name}.json")
    return test[2].lstrip("/") if test else None


def ist_test_url(url) -> bool:
    try:
        teile = urlsplit(url or "")
    except (ValueError, TypeError, AttributeError):
        return False
    return not teile.netloc and test_pfad(teile.path, "klasse-00") is not None


def kurs_pfad(pfad: str) -> tuple[str, str] | None:
    """(klasse, slug) eines veröffentlichten H5P-Kurses `/klasse-…/kurse/<slug>/`."""
    treffer = _KURS_PFAD_RE.fullmatch(pfad or "")
    return (treffer.group(1), treffer.group(2)) if treffer else None


# --- Prüfung beim Veröffentlichen ----------------------------------------------------------

def _referenz(value: str, klasse: str, dateien: Container[str]) -> None:
    name = webroot_pfad(value, klasse)
    if name is not None and name not in dateien:
        raise ValueError(f"Datei zum Manifestverweis fehlt: {value!r}")


def _pruefe_artefaktplan(item: dict, klasse: str, dateien: Container[str]) -> None:
    plan = item["artifacts"]
    if not isinstance(plan, list):
        raise ValueError("Ungültiger Artefaktplan.")
    rollen = set()
    for artefakt in plan:
        if not isinstance(artefakt, dict):
            raise ValueError("Ungültiges Artefakt.")
        rolle, pfad = artefakt.get("role"), artefakt.get("path")
        if (rolle not in ("pdf", "url", "quelle", "renderpaket", "deck", "script") or rolle in rollen
                or not isinstance(pfad, str) or f"{klasse}/{pfad}" not in dateien
                or (rolle != "script" and item.get(rolle) != pfad)
                or not isinstance(artefakt.get("sha256"), str)
                or not re.fullmatch("[a-f0-9]{64}", artefakt["sha256"])):
            raise ValueError("Ungültige Artefaktdatei oder Prüfsumme.")
        rollen.add(rolle)
    erwartet = {rolle for rolle in ("pdf", "url", "quelle", "renderpaket", "deck") if item.get(rolle)}
    if item.get("deck"):
        erwartet.discard("url")  # Der gemeinsame Betrachter hat eine eigene Prüfsumme.
    if item.get("html_art") == "folien":
        erwartet.add("script")
    if rollen != erwartet:
        raise ValueError("Unvollständiger Artefaktplan.")


def _pruefe_material(item: dict, klasse: str, dateien: Container[str]) -> None:
    """Blätter brauchen ein PDF. Dokumente und Folien dürfen stattdessen eine Seite mitbringen."""
    if item.get("renderpaket"):
        paket, quelle = item["renderpaket"], item.get("quelle", "")
        if (item.get("kind") != "worksheet" or not paket.startswith("lehrkraft/")
                or not paket.endswith(".render.zip") or not quelle.startswith("lehrkraft/")
                or not quelle.endswith(".qmd")):
            raise ValueError("Renderpaket und zugehörige Quelle müssen geschützte Lehrerdateien sein.")
    if not item.get("name"):
        raise ValueError("Material ohne Name.")
    if not isinstance(item.get("hashes", {}), dict):
        raise ValueError("Ungültige Prüfsummen.")
    if "artifacts" in item:
        _pruefe_artefaktplan(item, klasse, dateien)
    if item.get("html_art") == "folien":
        if (item.get("kind") != "presentation" or not item.get("url")
                or f"{klasse}/{item['url']}" not in dateien):
            raise ValueError("Lokaler HTML-Foliensatz fehlt.")
    if item.get("deck") or item.get("html_art") == "excalideck":
        deck = item.get("deck") or ""
        url = urlsplit(item.get("url") or "")
        if (item.get("kind") != "presentation" or not deck.startswith("folien/")
                or not deck.endswith(".excalidraw") or f"{klasse}/{deck}" not in dateien
                or url.scheme or url.netloc or url.fragment
                or url.path != "viewer/excalideck/index.html"
                or parse_qs(url.query, keep_blank_values=True) != {"deck": ["../../" + deck]}):
            raise ValueError("Ungültige Deck-Zuordnung.")
    if item.get("kind") == "qmd":
        if not item.get("url"):
            raise ValueError("QMD ohne URL.")
    elif item.get("kind") == "presentation":
        if not item.get("pdf") and not item.get("url"):
            raise ValueError("Präsentation ohne PDF oder URL.")
    elif not item.get("pdf"):
        raise ValueError("Material ohne Name oder PDF.")


def pruefe_manifest_v1(manifest, klasse: str, dateien: Container[str]) -> dict:
    """Prüft ein Klassenmanifest gegen Schema 1. `dateien`: Webroot-Pfade des Pakets.

    Gibt das Manifest zurück oder löst ValueError mit einer Meldung für die Lehrkraft aus."""
    if (not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or manifest["schema"] != SCHEMA
            or manifest.get("klasse", klasse) != klasse or not isinstance(manifest.get("stunden"), list)):
        raise ValueError("manifest.json hat nicht Schema 1 oder gehört zu einer anderen Klasse.")
    gesehen = {}
    for stunde in manifest["stunden"]:
        if not isinstance(stunde, dict) or not isinstance(stunde.get("datum"), str):
            raise ValueError("Stunde ohne gültiges Datum.")
        if date.fromisoformat(stunde["datum"]).isoformat() != stunde["datum"]:
            raise ValueError("Stundendatum muss JJJJ-MM-TT sein.")
        for key in ("id", "titel", "einheit", "einheit_titel", "thema", "lerngruppe", "due"):
            if stunde.get(key) is not None and not isinstance(stunde[key], str):
                raise ValueError(f"Ungültiges Stundenfeld: {key}.")
        if stunde.get("due") and parse_due(stunde["due"]) is None:
            raise ValueError("Ungültiger Abgabetermin.")
        kennung = stunden_id(stunde)
        identitaet = (stunde["datum"], stunde.get("einheit") or "", stunde.get("titel") or "")
        if not STUNDE_RE.fullmatch(kennung) or gesehen.setdefault(kennung, identitaet) != identitaet:
            raise ValueError("Ungültige oder mehrdeutige Stundenkennung.")
        if (not isinstance(stunde.get("id_alt", []), list)
                or any(not isinstance(alt, str) or not STUNDE_RE.fullmatch(alt) for alt in stunde.get("id_alt", []))):
            raise ValueError("Ungültige frühere Stundenkennung.")
        for key in ("material", "uebungen", "foerder"):
            liste = stunde.get(key, [])
            if not isinstance(liste, list) or not all(isinstance(item, dict) for item in liste):
                raise ValueError(f"Ungültige Stundenliste: {key}.")
            for item in liste:
                for feld in _MATERIALFELDER:
                    if item.get(feld) is not None and not isinstance(item[feld], str):
                        raise ValueError(f"Ungültiges Materialfeld: {feld}.")
                for feld in ("pdf", "thumb", "url", "quelle", "renderpaket", "deck"):
                    # Die Deck-Adresse zeigt auf den Betrachter des Servers. Er gehört zum Paket,
                    # aber nicht zum Release; `_pruefe_material` und die Dateiprüfung sichern ihn ab.
                    if item.get(feld) and not (feld == "url" and key == "material" and item.get("deck")):
                        _referenz(item[feld], klasse, dateien)
                diagnose = item.get("diagnose", [])
                if (not isinstance(diagnose, list) or any(not isinstance(nr, dict)
                        or not re.fullmatch(r"[0-9]{1,3}", str(nr.get("nr")))
                        or not isinstance(nr.get("text"), str) for nr in diagnose)):
                    raise ValueError("Ungültige Nummer oder Beschreibung im Selbstdiagnosebogen.")
                if diagnose and (len(diagnose) > 80 or not 1 <= len(item.get("name") or "") <= 128
                                 or "|" in item["name"] or len({str(nr["nr"]) for nr in diagnose}) != len(diagnose)):
                    raise ValueError("Ungültiger Name, Umfang oder doppelte Nummer im Selbstdiagnosebogen.")
                # Optionale Erklärungslinks zur App (?erklaerung=<id>): [{id, titel}]
                erk = item.get("erklaerungen", [])
                if key == "uebungen" and (not isinstance(erk, list) or len(erk) > 10
                        or any(not isinstance(e, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", str(e.get("id") or ""))
                               or not isinstance(e.get("titel"), str) or not 1 <= len(e["titel"]) <= 128 for e in erk)
                        or len({str(e.get("id")) for e in erk}) != len(erk)):
                    raise ValueError("Ungültige Erklärungsliste in der Übung.")
                if key == "material":
                    _pruefe_material(item, klasse, dateien)
                if key == "uebungen" and (not isinstance(item.get("set"), str) or not 1 <= len(item["set"]) <= 128
                                          or not item.get("url") or type(item.get("pflicht", False)) is not bool):
                    raise ValueError("Übung ohne gültiges Set, URL oder Pflichtangabe.")
        tests = {u["set"] for u in stunde.get("uebungen", []) if ist_test_url(u["url"])}
        blaetter = {blatt["name"] for blatt in stunde.get("material", [])
                    if blatt.get("kind") == "worksheet" and not blatt.get("zu")}
        for bogen in stunde.get("material", []):
            for nummer in bogen.get("diagnose", []):
                if "tipp" in nummer and (not isinstance(nummer["tipp"], str) or not 1 <= len(nummer["tipp"]) <= 500):
                    raise ValueError("Ungültiger Tipp im Selbstdiagnosebogen.")
                if "beispiel" in nummer and (not isinstance(nummer["beispiel"], str)
                                             or not 1 <= len(nummer["beispiel"]) <= 1000):
                    raise ValueError("Ungültige Beispielaufgabe im Selbstdiagnosebogen.")
                kompetenzen = nummer.get("kompetenzen", [])
                if (not isinstance(kompetenzen, list) or len(kompetenzen) > 12
                        or any(not isinstance(k, str) or not 1 <= len(k) <= 300 for k in kompetenzen)):
                    raise ValueError("Ungültige Kompetenzen im Selbstdiagnosebogen.")
                if "test" in nummer and (not isinstance(nummer["test"], str) or nummer["test"] not in tests):
                    raise ValueError("Der Selbstdiagnosebogen verweist auf keinen Kompetenztest dieser Stunde.")
                if "ziel" not in nummer:
                    continue
                ziel = nummer["ziel"]
                if (not isinstance(ziel, dict) or not isinstance(ziel.get("blatt"), str) or ziel["blatt"] not in blaetter
                        or type(ziel.get("seite")) is not int or not 1 <= ziel["seite"] <= 999
                        or not isinstance(ziel.get("aufgabe"), str) or not 1 <= len(ziel["aufgabe"]) <= 128):
                    raise ValueError("Ungültiges Arbeitsblatt, Seite oder Aufgabe im Selbstdiagnosebogen.")
    return manifest


# --- Paketinhalte --------------------------------------------------------------------------

class _Skripte(HTMLParser):
    def __init__(self):
        super().__init__()
        self.quellen = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.quellen.append(dict(attrs).get("src"))


def betrachter_summe(ordner: Path) -> str:
    """Prüfsumme des Folienbetrachters im Klassenordner, wie der Paketbau sie in `hashes.viewer` schreibt."""
    summen = {}
    for pfad in sorted((ordner / "viewer/excalideck").rglob("*")):
        if pfad.is_file():
            with pfad.open("rb") as datei:
                summen[pfad.relative_to(ordner).as_posix()] = hashlib.file_digest(datei, "sha256").hexdigest()
    if "viewer/excalideck/index.html" not in summen or not any(name.endswith(".js") for name in summen):
        raise ValueError("Present-App unvollständig.")
    return hashlib.sha256(json.dumps(summen, sort_keys=True).encode()).hexdigest()


def pruefe_material_dateien_v1(manifest: dict, ordner: Path) -> None:
    """Prüft den entpackten Klassenordner gegen Prüfsummen, Foliennavigation und Betrachter.

    Vorher muss `pruefe_manifest_v1` gelaufen sein."""

    @cache
    def digest(pfad):
        with (ordner / pfad).open("rb") as datei:
            return hashlib.file_digest(datei, "sha256").hexdigest()

    @cache
    def navigation(pfad):
        skripte = _Skripte()
        with (ordner / pfad).open(encoding="utf-8") as datei:
            for zeile in datei:
                skripte.feed(zeile)
        skripte.close()
        if len(skripte.quellen) != 1 or not re.fullmatch(r"folien-[a-f0-9]{16}\.js", skripte.quellen[0] or ""):
            raise ValueError("Ungültige Foliennavigation.")
        skript = Path(pfad).with_name(skripte.quellen[0])
        if not (ordner / skript).is_file() or skript.name != f"folien-{digest(skript.as_posix())[:16]}.js":
            raise ValueError("Foliennavigation fehlt oder ist veraltet.")
        return skript.as_posix()

    betrachter = cache(lambda: betrachter_summe(ordner))

    for stunde in manifest["stunden"]:
        for item in stunde.get("material", []):
            summen = item.get("hashes", {})
            for artefakt in item.get("artifacts", []):
                rolle = artefakt["role"]
                if (digest(artefakt["path"]) != artefakt["sha256"]
                        or summen.get(rolle, artefakt["sha256"]) != artefakt["sha256"]):
                    raise ValueError("Artefakt weicht vom Paketplan ab.")
                if rolle == "script" and navigation(item["url"]) != artefakt["path"]:
                    raise ValueError("Falsche Foliennavigation.")
            if item.get("html_art") == "folien":
                skript = navigation(item["url"])
                if "script" in summen and summen["script"] != digest(skript):
                    raise ValueError("Falsche Prüfsumme der Foliennavigation.")
            if item.get("deck"):
                if summen.get("viewer") != betrachter():
                    raise ValueError("Present-App weicht vom Paketplan ab.")
                if digest(item["deck"]) != summen.get("deck"):
                    raise ValueError("Deck weicht vom Paketplan ab.")


def app_versionen(manifest: dict, hashes: dict[str, str], klasse: str) -> None:
    """Trägt je Online-Übung die Version ihrer App-Datei als `v` ins Manifest ein:
    sha256[:16] der Datei `klasse/apps/<name>.html` aus dem Paket. Fehlt die Datei oder
    verweist die URL nicht auf eine App dieser Klasse, wird `v` entfernt. Die Version
    landet so im veröffentlichten Manifest und damit serverseitig in jedem Event — nach
    einer Überarbeitung der App (neuer Hash) werden die Statistiken unter der neuen
    Version neu gesammelt."""
    prefix = f"/{klasse}/apps/"
    for stunde in manifest.get("stunden", []) or []:
        for u in stunde.get("uebungen") or []:
            path = urlsplit(str(u.get("url") or "")).path
            if test_pfad(path, klasse) and re.fullmatch(r"[a-f0-9]{64}", str(u.get("sha256") or "")):
                u["v"] = u["sha256"][:16]      # Testdateien tragen ihren Hash bereits
                continue
            if path.startswith(prefix) and path.endswith(".html"):
                digest = hashes.get(path[len(prefix):])
                if digest:
                    u["v"] = digest
                    continue
            u.pop("v", None)


def app_manifest(text: str) -> dict:
    """In eine Lernapp-HTML-Datei eingebettetes App-Manifest (Erklärungen, Modi …)."""
    for marker, key in (("var LA_DATA = ", "manifest"), ("globalThis.IA = { data: ", "app")):
        if marker in text:
            daten, _ = json.JSONDecoder().raw_decode(text.split(marker, 1)[1].lstrip())
            if not isinstance(daten, dict) or not isinstance(daten.get(key), dict):
                raise ValueError('Ungültiges App-Manifest.')
            return daten[key]
    return {}
