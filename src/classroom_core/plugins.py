"""Plugin-Marketplace: entfernte Plugin-Instanzen (Protokoll classroom.plugin/1).

Ein Plugin ist ein eigenständig betriebener Dienst — zum Beispiel eine
Dungeonmaster-Instanz —, mit dem dieser Classroom-Server über HTTPS kommuniziert.
Da Classroom als Open-Source-Software auf beliebigen Servern laufen kann, ist das
Plugin immer ein entfernter Host; nichts setzt Loopback oder eine gemeinsame
Maschine voraus.

Ablauf:
- Das Plugin veröffentlicht öffentlich ein Manifest unter
  `/.well-known/classroom-plugin.json` (Protokoll, Name, API-Basis, Beitritts-URL).
- Eine Admin-Person installiert das Plugin im Marketplace (`/classroom/plugins`):
  Der Server lädt das Manifest, prüft Protokoll und Herkunft und speichert die
  Instanz samt API-Token (Fernet-verschlüsselt mit dem Seal-Key) in der DB.
- Eingeloggte Lehrkräfte sehen die installierten Plugins mit Live-Status; der
  Server ruft diesen mit dem gespeicherten Bearer-Token beim Plugin ab.

Sicherheit (Server-zu-Server über öffentliche Netze):
- nur HTTPS (HTTP nur mit `allow_private` für Loopback in Entwicklung/Tests),
- SSRF-Schutz: Die Adresse wird immer aufgelöst; private, Link-Local- und
  reservierte Bereiche werden abgelehnt, Loopback nur mit `allow_private`,
- Manifest, api_base und join_url müssen dieselbe Herkunft (Scheme + Host + Port)
  haben — ein Manifest kann so nicht auf fremde interne Ziele zeigen,
- keine Redirects, Timeouts und Größenlimits, Token nie in HTML oder Logs.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
from datetime import datetime, timezone
from functools import lru_cache
from importlib.metadata import entry_points
from typing import Any, Literal
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .codes import open_code, seal_code

PROTOCOL = "classroom.plugin/1"
ADAPTER_GRUPPE = "classroom.plugin_adapters"
MAX_ANTWORT_BYTES = 64 * 1024
STANDARD_TIMEOUT = 5.0


class PluginFehler(Exception):
    """Ein Plugin ist nicht erreichbar oder antwortet ungültig."""


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class Manifest(Payload):
    """Öffentliches Manifest eines Plugins unter /.well-known/classroom-plugin.json."""

    protocol: Literal["classroom.plugin/1"]
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    name: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=500)
    api_base: str = Field(min_length=1, max_length=300)
    join_url: str = Field(min_length=1, max_length=300)
    # strict=False: JSON liefert Listen, das Modell soll sie als frozenset annehmen.
    capabilities: frozenset[Literal["status", "overview", "launch"]] = Field(
        default=frozenset({"status"}), strict=False)
    # Nur zur Anzeige: Der Classroom ruft diese Adresse nie selbst auf.
    repository: str = Field(default="", max_length=300)

    @field_validator("repository")
    @classmethod
    def _nur_https(cls, wert: str) -> str:
        teil = urlsplit(wert)
        if wert and (teil.scheme != "https" or not teil.hostname or teil.username or teil.password
                     or any(c.isspace() or not c.isprintable() for c in wert)):
            raise ValueError("repository muss eine https-Adresse ohne Zugangsdaten sein.")
        return wert


class Status(Payload):
    """Antwort von GET <api_base>/status (Bearer-Token).

    Weitere Felder sind plugin-eigen. Ihre fachliche Prüfung liegt im Adapter des
    jeweiligen Plugins, nicht im allgemeinen Marketplace.
    """

    model_config = ConfigDict(extra="allow", frozen=True, strict=True, allow_inf_nan=False)

    protocol: Literal["classroom.plugin/1"]
    ok: Literal[True]
    name: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=40)


class Overview(Payload):
    """Plugin-neutrale Übersicht; die Fachvalidierung liegt im jeweiligen Adapter."""

    protocol: Literal["classroom.plugin/1"]
    cards: list[dict[str, Any]] = Field(default_factory=list, max_length=1000)


class Launch(Payload):
    """Antwort von POST <api_base>/launch (Bearer-Token).

    Das Plugin minted einen kurzlebigen, idealerweise einmal einlösbaren Ticket-Link;
    der Classroom validiert die Herkunft und leitet die Lehrkraft dorthin um.
    """

    protocol: Literal["classroom.plugin/1"]
    launch_url: str = Field(min_length=1, max_length=500)
    expires_in: int = Field(ge=1, le=3600, default=300)


# ---------------------------------------------------------------- URL-Prüfung (SSRF)

def _ist_oeffentlich(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return not (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def pruefe_url(url: str, allow_private: bool = False, resolver=None) -> str:
    """Normalisiert eine Plugin-URL oder wirft ValueError.

    HTTPS ist Pflicht; HTTP nur mit allow_private und Loopback-Host (Entwicklung).
    Der Hostname wird immer aufgelöst: Ohne allow_private müssen alle Adressen
    öffentlich sein, mit allow_private kommt Loopback hinzu — andere private
    Bereiche (10/8, 172.16/12, 192.168/16 u. a.) bleiben immer gesperrt.
    `resolver` ist für Tests injizierbar (Standard: socket.getaddrinfo).
    """
    if not isinstance(url, str) or len(url) > 500:
        raise ValueError("URL fehlt oder ist zu lang.")
    teil = urlsplit(url.strip())
    if teil.scheme not in ("https", "http") or not teil.hostname:
        raise ValueError("Nur https-URLs mit Hostname sind erlaubt.")
    if teil.username or teil.password or teil.fragment:
        raise ValueError("URL ohne Zugangsdaten und Fragment erwartet.")
    host = teil.hostname
    if not host.isascii() or not all(c.isalnum() or c in ".-" for c in host):
        raise ValueError("Ungültiger Hostname.")
    loopback_name = host.lower() in ("localhost",) or host.endswith(".localhost")
    try:
        loopback_ip = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback_ip = False
    if teil.scheme == "http" and not (allow_private and (loopback_name or loopback_ip)):
        raise ValueError("HTTP ist nur für Loopback in Entwicklung erlaubt.")
    try:
        port = teil.port
    except ValueError:
        raise ValueError("Ungültiger Port.") from None
    aufloesen = resolver or socket.getaddrinfo
    try:
        eintraege = aufloesen(host, port or (443 if teil.scheme == "https" else 80),
                              type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError("Hostname löst nicht auf.") from None
    if not eintraege:
        raise ValueError("Hostname löst nicht auf.")
    for eintrag in eintraege:
        try:
            ip = ipaddress.ip_address(eintrag[4][0])
        except ValueError:
            raise ValueError("Ungültige Adresse.") from None
        if ip.is_loopback:
            if not allow_private:
                raise ValueError("Loopback-Adressen sind nur mit allow_private erlaubt.")
        elif not _ist_oeffentlich(ip):
            raise ValueError("Private oder interne Adressen sind nicht erlaubt.")
    netloc = host + (f":{port}" if port else "")
    pfad = teil.path.rstrip("/")
    return f"{teil.scheme}://{netloc}{pfad}"


def gleiche_herkunft(*urls: str) -> bool:
    """True, wenn alle URLs dasselbe Scheme, denselben Host und Port haben."""
    herkuenfte = set()
    for url in urls:
        teil = urlsplit(url)
        herkuenfte.add((teil.scheme, (teil.hostname or "").lower(), teil.port))
    return len(herkuenfte) == 1


# ---------------------------------------------------------------- HTTP-Client

def _http_transport(method: str, url: str, headers: dict, body: bytes | None,
                    timeout: float, max_bytes: int) -> tuple[int, bytes]:
    """Request ohne Redirects (http.client folgt keinen), mit Timeout und Größenlimit."""
    teil = urlsplit(url)
    verbindung = None
    try:
        if teil.scheme == "https":
            verbindung = http.client.HTTPSConnection(
                teil.hostname, teil.port or 443, timeout=timeout,
                context=ssl.create_default_context())
        else:
            verbindung = http.client.HTTPConnection(teil.hostname, teil.port or 80, timeout=timeout)
        pfad = (teil.path or "/") + (("?" + teil.query) if teil.query else "")
        verbindung.request(method, pfad, body=body, headers=headers)
        antwort = verbindung.getresponse()
        roh = antwort.read(max_bytes + 1)
        return antwort.status, roh
    except (OSError, http.client.HTTPException) as exc:
        raise PluginFehler(f"Plugin nicht erreichbar: {exc.__class__.__name__}") from None
    finally:
        if verbindung is not None:
            verbindung.close()


def hole_json(url: str, *, token: str = "", allow_private: bool = False,
              timeout: float = STANDARD_TIMEOUT, max_bytes: int = MAX_ANTWORT_BYTES,
              transport=None, resolver=None, method: str = "GET",
              body: dict | None = None) -> dict:
    """Lädt ein JSON-Objekt von einer geprüften Plugin-URL; wirft PluginFehler/ValueError.

    `method`/`body` für POST-Anfragen (z. B. launch); der Body wird als JSON gesendet.
    """
    if method not in ("GET", "POST"):
        raise ValueError("Nur GET und POST sind erlaubt.")
    geprueft = pruefe_url(url, allow_private=allow_private, resolver=resolver)
    headers = {"Accept": "application/json"}
    roh_body = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        roh_body = json.dumps(body).encode("utf-8")
        if len(roh_body) > max_bytes:
            raise ValueError("Anfrage zu groß.")
    if token:
        headers["Authorization"] = "Bearer " + token
    transport = transport or _http_transport
    status, roh = transport(method, geprueft, headers, roh_body, timeout, max_bytes)
    if status != 200:
        raise PluginFehler(f"HTTP {status}")
    if len(roh) > max_bytes:
        raise PluginFehler("Antwort zu groß.")
    try:
        daten = json.loads(roh.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise PluginFehler("Antwort ist kein JSON.") from None
    if not isinstance(daten, dict):
        raise PluginFehler("JSON-Objekt erwartet.")
    return daten


def manifest_laden(manifest_url: str, *, allow_private: bool = False, transport=None,
                   resolver=None) -> Manifest:
    """Lädt und validiert das öffentliche Manifest eines Plugins."""
    roh = hole_json(manifest_url, allow_private=allow_private, transport=transport,
                    resolver=resolver)
    try:
        return Manifest.model_validate(roh)
    except ValueError:
        raise PluginFehler("Manifest entspricht nicht dem Protokoll " + PROTOCOL) from None


@lru_cache(maxsize=64)
def adapter(plugin_id: str):
    """Lädt nur den fachlichen Entry Point zur angefragten Plugin-ID, ohne harten Import."""
    if not plugin_id:
        return None
    for eintrag in entry_points(group=ADAPTER_GRUPPE):
        if eintrag.name == plugin_id:
            return eintrag.load()
    return None


def status_laden(api_base: str, token: str, *, plugin_id: str = "", allow_private: bool = False,
                 transport=None, resolver=None) -> Status:
    """Lädt und validiert den Live-Status einer installierten Plugin-Instanz.

    Fachfelder prüft nur der Adapter, der zur Kennung des Plugins gehört.
    """
    roh = hole_json(api_base.rstrip("/") + "/status", token=token,
                    allow_private=allow_private, transport=transport, resolver=resolver)
    pruefen = getattr(adapter(plugin_id), "validate_status", Status.model_validate)
    try:
        return pruefen(roh)
    except ValueError:
        raise PluginFehler("Status entspricht nicht dem Protokoll " + PROTOCOL) from None


def rohe_uebersicht_laden(api_base: str, token: str, *, allow_private: bool = False,
                          transport=None, resolver=None) -> Overview:
    """Lädt eine Übersicht ohne fachspezifische Feldvalidierung."""
    roh = hole_json(api_base.rstrip("/") + "/overview", token=token,
                    allow_private=allow_private, transport=transport, resolver=resolver)
    try:
        return Overview.model_validate(roh)
    except ValueError:
        raise PluginFehler("Ungültige Übersicht.") from None


def uebersicht_laden(api_base: str, token: str, *, plugin_id: str = "dungeonmaster",
                     allow_private: bool = False, transport=None, resolver=None) -> Overview:
    """Lädt eine Übersicht und lässt sie nur vom Adapter der Plugin-ID fachlich prüfen.

    Der Default erhält den früheren Dungeonmaster-Kompatibilitätswrapper; neue Aufrufer
    sollen die Kennung ihrer Instanz ausdrücklich übergeben.
    """
    daten = rohe_uebersicht_laden(api_base, token, allow_private=allow_private,
                                  transport=transport, resolver=resolver)
    pruefen = getattr(adapter(plugin_id), "validate_overview", None)
    if pruefen is None:
        return daten
    try:
        return pruefen(daten.model_dump())
    except ValueError as exc:
        raise PluginFehler(str(exc)) from None


def launch_anfordern(api_base: str, token: str, user: str, *, optionen: dict | None = None,
                     allow_private: bool = False, transport=None, resolver=None) -> Launch:
    """Fordert einen Lehrer-Launch an (POST <api_base>/launch) und validiert die Antwort.

    Der Launch-Link muss dieselbe Herkunft wie die API haben — das Plugin kann so
    nicht auf einen fremden Host umleiten. `user` ist der Classroom-Benutzername
    der Lehrkraft; `optionen` sind plugin-defined Zusatzwerte.
    """
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", user or ""):
        raise ValueError("Ungültiger Benutzername für den Launch.")
    body = {"user": user}
    if optionen:
        body["optionen"] = optionen
    roh = hole_json(api_base.rstrip("/") + "/launch", token=token, method="POST", body=body,
                    allow_private=allow_private, transport=transport, resolver=resolver)
    try:
        launch = Launch.model_validate(roh)
    except ValueError:
        raise PluginFehler("Launch-Antwort entspricht nicht dem Protokoll " + PROTOCOL) from None
    if not gleiche_herkunft(api_base, launch.launch_url):
        raise PluginFehler("Launch-Link hat eine fremde Herkunft.")
    pruefe_url(launch.launch_url, allow_private=allow_private, resolver=resolver)
    return launch


# ---------------------------------------------------------------- Speicher (DB)

def _jetzt() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def installieren(db, settings, manifest: Manifest, manifest_url: str, token: str,
                 lehrer_id: int | None) -> None:
    """Speichert eine Plugin-Instanz; das Token liegt nur Fernet-verschlüsselt in der DB."""
    if not token:
        raise ValueError("API-Token fehlt.")
    capabilities = json.dumps(sorted(manifest.capabilities))
    with db:
        db.execute(
            "INSERT INTO classroom_plugins"
            " (plugin_id, name, version, manifest_url, api_base, join_url, capabilities,"
            " token_enc, lehrer_id, created, repository)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(plugin_id) DO UPDATE SET name=excluded.name, version=excluded.version,"
            " manifest_url=excluded.manifest_url, api_base=excluded.api_base,"
            " join_url=excluded.join_url, capabilities=excluded.capabilities,"
            " token_enc=excluded.token_enc, lehrer_id=excluded.lehrer_id,"
            " repository=excluded.repository",
            (manifest.id, manifest.name, manifest.version, manifest_url,
             manifest.api_base.rstrip("/"), manifest.join_url, capabilities,
             seal_code(token, settings.seal_key), lehrer_id, _jetzt(), manifest.repository))


def manifest_aktualisieren(db, manifest: Manifest) -> bool:
    """Übernimmt ein neu gelesenes Manifest; Token und Installationsdaten bleiben."""
    with db:
        cursor = db.execute(
            "UPDATE classroom_plugins SET name=?, version=?, api_base=?, join_url=?,"
            " capabilities=?, repository=? WHERE plugin_id=?",
            (manifest.name, manifest.version, manifest.api_base.rstrip("/"), manifest.join_url,
             json.dumps(sorted(manifest.capabilities)), manifest.repository, manifest.id))
    return cursor.rowcount > 0


def _lesen(row) -> dict:
    return {"id": row[0], "name": row[1], "version": row[2], "manifest_url": row[3],
            "api_base": row[4], "join_url": row[5],
            "capabilities": frozenset(json.loads(row[6] or "[]")), "created": row[7],
            "repository": row[8]}


_SPALTEN = ("plugin_id, name, version, manifest_url, api_base, join_url, capabilities, created,"
            " repository")


def laden(db) -> list[dict]:
    """Alle installierten Plugins (ohne Token)."""
    return [_lesen(r) for r in db.execute(
        f"SELECT {_SPALTEN} FROM classroom_plugins ORDER BY name")]


def eintrag(db, plugin_id: str) -> dict | None:
    """Eine installierte Instanz (ohne Token) oder None."""
    row = db.execute(f"SELECT {_SPALTEN} FROM classroom_plugins WHERE plugin_id = ?",
                     (plugin_id,)).fetchone()
    return _lesen(row) if row else None


def entfernen(db, plugin_id: str) -> bool:
    with db:
        cursor = db.execute("DELETE FROM classroom_plugins WHERE plugin_id = ?", (plugin_id,))
    return cursor.rowcount > 0


def token_fuer(db, settings, plugin_id: str) -> str:
    """Entschlüsselt das API-Token einer installierten Instanz (nie nach außen geben)."""
    row = db.execute("SELECT token_enc FROM classroom_plugins WHERE plugin_id = ?",
                     (plugin_id,)).fetchone()
    if not row:
        raise PluginFehler("Plugin nicht installiert.")
    try:
        return open_code(row[0], settings.seal_key)
    except InvalidToken:
        raise PluginFehler("Plugin-Zugangsdaten nicht lesbar.") from None
