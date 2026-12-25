"""Einstellungen des Dienstes: alles aus der Umgebung, `NAME_FILE`-Varianten lesen Docker-Secrets.

Es werden bewusst keine personenbezogenen Daten konfiguriert — der Dienst kennt weder Namen
noch E-Mails, nur gehashte Codes und LTI-Pseudonyme.
"""

from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_BASE_URL = "http://localhost:8000"
SALT_PREFIX = "LTI_SALT_"
PEER_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def parse_peer_apis(raw: str) -> dict[str, str]:
    """OM_PEER_APIS: kommagetrennte Paare `name=base_url` — API-Adressen der anderen Dienste
    (Instanzen/Clones, siehe docs/instanzen.md und docs/statistik-instanzen-plan.md).
    Token je Peer kommt aus PEER_API_TOKEN_<NAME>. Nur https (localhost/127.0.0.1 erlaubt)."""
    out: dict[str, str] = {}
    for teil in (raw or "").split(","):
        teil = teil.strip()
        if not teil:
            continue
        name, _, url = teil.partition("=")
        name = name.strip().lower()
        url = url.strip().rstrip("/")
        if not PEER_NAME_RE.fullmatch(name) or not url:
            raise RuntimeError(f"Ungültiger OM_PEER_APIS-Eintrag: {teil!r}")
        try:
            ziel = urlsplit(url)
            ziel.port
        except ValueError:
            raise RuntimeError(f"Peer-URL ist ungültig: {url!r}") from None
        if (ziel.scheme not in ("http", "https") or not ziel.hostname
                or ziel.username or ziel.password or ziel.query or ziel.fragment
                or (ziel.scheme == "http" and ziel.hostname not in LOOPBACK_HOSTS)):
            raise RuntimeError(
                f"Peer-URL benötigt https oder http auf exaktem Loopback, ohne Zugangsdaten/Query/Fragment: {url!r}")
        if name in out:
            raise RuntimeError(f"Doppelter Peer-Name in OM_PEER_APIS: {name!r}")
        out[name] = url
    return out


@dataclass(frozen=True)
class Platform:
    """Eine registrierte LTI-Plattform (Moodle). Nur Adressen und Kennungen, nichts über Menschen."""

    issuer: str
    client_id: str
    auth_login_url: str
    jwks_url: str
    deployment_ids: frozenset
    token_url: str | None = None          # OAuth2-Token-Endpunkt (für NRPS-Teilnehmerliste)
    client_secret: str | None = None      # Tool-Secret für client_credentials (nie in Logs/DB)
    nrps_scope: str | None = None         # Default: contextmembership.readonly


NRPS_DEFAULT_SCOPE = "https://purl.imsglobal.org/spec/lti-nrps/scope/contextmembership.readonly"


def parse_platforms(raw: str) -> dict:
    """JSON je iss: {client_id, auth_login_url, jwks_url, deployment_ids: [...],
    token_url?, client_secret?, nrps_scope?}."""
    data = json.loads(raw)
    out = {}
    for issuer, entry in data.items():
        out[issuer] = Platform(
            issuer=issuer,
            client_id=entry["client_id"],
            auth_login_url=entry["auth_login_url"],
            jwks_url=entry["jwks_url"],
            deployment_ids=frozenset(str(d) for d in (entry.get("deployment_ids") or [])),
            token_url=(str(entry["token_url"]) if entry.get("token_url") else None),
            client_secret=(str(entry["client_secret"]) if entry.get("client_secret") else None),
            nrps_scope=(str(entry["nrps_scope"]) if entry.get("nrps_scope") else None),
        )
    return out


def school_year(now: datetime | None = None) -> int:
    """Schuljahr ab 31.07. — 2026 bedeutet „Schuljahr ab 31.07.2026“."""
    now = now or datetime.now()
    return now.year if (now.month, now.day) >= (7, 31) else now.year - 1


def _env(name: str) -> str:
    """Wert aus der Umgebung; `NAME_FILE` gewinnt, wenn gesetzt (Docker Secret als Datei)."""
    file_name = os.environ.get(name + "_FILE")
    if file_name:
        return Path(file_name).read_text(encoding="utf-8").strip()
    return os.environ.get(name, "")


def configured_product() -> str:
    product = _env('OM_PRODUCT') or 'legacy'
    if product not in ('legacy', 'material', 'classroom', 'courses'):
        raise RuntimeError('Unbekanntes OM_PRODUCT')
    return product


@dataclass(frozen=True)
class Settings:
    base_url: str
    data_dir: Path
    webroot: str                  # read-only Mount des nginx-Webroots (Manifeste), OM_WEBROOT
    code_pepper: str
    teacher_password_hash: str
    publish_key: str
    # Phase 2 (LTI 1.3); leer bedeutet: LTI-Routen antworten 503 "nicht konfiguriert".
    lti_state_key: bytes
    lti_tool_key_pem: str
    lti_tool_kid: str
    lti_salt_current: str
    lti_salts: dict = field(default_factory=dict)          # LTI_SALT_<schuljahr> -> Salz
    lti_platforms: dict = field(default_factory=dict)       # iss -> Platform
    # Maschinen-Token für Agenten/CI (nur lesender Zugriff auf den Lehrkraftbereich,
    # siehe docs/zugang-lehrkraft-token.md). Leer = deaktiviert.
    teacher_api_token: str = ""
    # Eigenes Token für den externen Aggregator: öffnet nur die anonyme Statistik. Leer = deaktiviert.
    statistik_token: str = ""
    # Weitere eigene Domains derselben Instanz (z. B. classroom.example.org), kommagetrennt in
    # OM_EXTRA_BASE_URLS — LTI-target_link_uri und Redirects duerfen auf jede davon zeigen.
    extra_base_urls: tuple = ()
    # API-Basisadressen der Peer-Dienste (andere Instanzen/Clones), OM_PEER_APIS="name=url,…".
    peer_apis: dict = field(default_factory=dict)
    product: str = 'legacy'
    # Plugin-Marketplace (classroom.plugin/1): optionale Verzeichnis-URL mit verfügbaren
    # Plugins (JSON-Liste) und Entwicklerschalter für private Adressen/HTTP (nur Tests).
    plugin_directory_url: str = ""
    plugin_allow_private: bool = False
    catalog_release_classes: tuple[str, ...] = ()
    # Interner Renderdienst; leer bedeutet: Online-Vorschau/PDF nicht konfiguriert.
    renderer_url: str = ""
    renderer_token: str = ""
    renderer_timeout: int = 300
    renderer_allow_private: bool = False

    @property
    def database(self) -> Path:
        from .db import DB_NAME
        return self.data_dir / (DB_NAME if self.product == 'legacy' else f'{self.product}.sqlite3')

    @property
    def release_root(self) -> Path:
        return self.data_dir / "releases"

    @property
    def lti_configured(self) -> bool:
        return bool(self.lti_state_key and self.lti_tool_key_pem
                    and (self.lti_salt_current or self.lti_salts) and self.lti_platforms)

    @property
    def seal_key(self) -> bytes:
        """Schlüsselmaterial, mit dem Klartext-Codes für die spätere Anzeige verschlüsselt liegen."""
        return self.lti_state_key or self.code_pepper.encode()

    def lti_salt(self, year: int) -> str:
        """Salz des Schuljahres (LTI_SALT_2026 …); Fallback LTI_SALT_CURRENT."""
        return self.lti_salts.get(year) or self.lti_salt_current or ""

    def platform(self, issuer: str):
        return self.lti_platforms.get(issuer)

    @property
    def base_urls(self) -> tuple[str, ...]:
        """Alle oeffentlichen Adressen dieser Instanz (LTI-target_link_uri, Redirects)."""
        return (self.base_url, *self.extra_base_urls)

    def peer_token(self, name: str) -> str:
        """Bearer-Token für einen Peer aus PEER_API_TOKEN_<NAME> (bzw. …_FILE als Docker-Secret)."""
        schluessel = re.sub(r"[^A-Z0-9]", "_", str(name).upper())
        return _env("PEER_API_TOKEN_" + schluessel)

    @classmethod
    def from_env(cls) -> "Settings":
        missing = [name for name in ("CODE_PEPPER", "TEACHER_PASSWORD_HASH", "PUBLISH_KEY") if not _env(name)]
        if missing:
            raise RuntimeError("Fehlende Secrets: " + ", ".join(missing) + " (Umgebungsvariable oder *_FILE setzen)")
        lti_state_key = base64.b64decode(_env("LTI_STATE_KEY")) if _env("LTI_STATE_KEY") else b""
        lti_platforms = parse_platforms(_env("LTI_PLATFORMS")) if _env("LTI_PLATFORMS") else {}
        lti_salts = {int(k[len(SALT_PREFIX):]): v.strip()
                     for k, v in os.environ.items()
                     if k.startswith(SALT_PREFIX) and k[len(SALT_PREFIX):].isdigit() and v.strip()}
        product = configured_product()
        if product != 'legacy' and _env('OM_EXTRA_BASE_URLS'):
            raise RuntimeError('Getrennte Instanzen erlauben keine zusätzlichen Domains')
        selection = _env("OM_CATALOG_RELEASE_CLASSES").strip()
        classes = tuple(part.strip() for part in selection.split(",")) if selection else ()
        if classes and (product != "classroom" or len(set(classes)) != len(classes)
                        or any(not re.fullmatch(r"klasse-[0-9]{2}", name) for name in classes)):
            raise RuntimeError("OM_CATALOG_RELEASE_CLASSES benötigt eindeutige Klassen auf Classroom")
        default_url = DEFAULT_BASE_URL
        plugin_directory_url = _env("OM_PLUGIN_DIRECTORY_URL").rstrip("/")
        if plugin_directory_url:
            ziel = urlsplit(plugin_directory_url)
            if (ziel.scheme not in ('http', 'https') or not ziel.hostname or ziel.query or ziel.fragment
                    or ziel.username or ziel.password):
                raise RuntimeError('OM_PLUGIN_DIRECTORY_URL ist ungültig')
            if ziel.scheme == 'http' and ziel.hostname not in ('127.0.0.1', 'localhost', '::1'):
                raise RuntimeError('HTTP für OM_PLUGIN_DIRECTORY_URL ist nur auf Loopback erlaubt')
        renderer_url = _env('OM_RENDERER_URL').rstrip('/')
        renderer_token = _env('OM_RENDERER_TOKEN')
        renderer_allow_private = _env('OM_RENDERER_ALLOW_PRIVATE') == '1'
        renderer_timeout = int(_env('OM_RENDERER_TIMEOUT') or '300')
        if not 1 <= renderer_timeout <= 300:
            raise RuntimeError('OM_RENDERER_TIMEOUT muss zwischen 1 und 300 Sekunden liegen')
        if renderer_url:
            try:
                ziel = urlsplit(renderer_url)
                ziel.port
            except ValueError:
                raise RuntimeError('OM_RENDERER_URL ist ungültig') from None
            if (ziel.scheme not in ('http', 'https') or not ziel.hostname or ziel.query or ziel.fragment
                    or ziel.username or ziel.password):
                raise RuntimeError('OM_RENDERER_URL ist ungültig')
            if (ziel.scheme == 'http' and ziel.hostname not in LOOPBACK_HOSTS
                    and not renderer_allow_private):
                raise RuntimeError('HTTP für OM_RENDERER_URL ist nur auf Loopback oder mit OM_RENDERER_ALLOW_PRIVATE=1 erlaubt')
            if len(renderer_token) < 16:
                raise RuntimeError('OM_RENDERER_TOKEN oder OM_RENDERER_TOKEN_FILE mit mindestens 16 Zeichen ist erforderlich')
        settings = cls(
            product=product,
            catalog_release_classes=classes,
            base_url=(_env("OM_BASE_URL") or default_url).rstrip("/"),
            extra_base_urls=tuple(u.strip().rstrip("/") for u in _env("OM_EXTRA_BASE_URLS").split(",") if u.strip()),
            data_dir=Path(_env("OM_DATA_DIR") or "/data"),
            webroot=_env("OM_WEBROOT") or "/webroot",
            code_pepper=_env("CODE_PEPPER"),
            teacher_password_hash=_env("TEACHER_PASSWORD_HASH"),
            publish_key=_env("PUBLISH_KEY"),
            lti_state_key=lti_state_key,
            lti_tool_key_pem=_env("LTI_TOOL_KEY").replace("\\n", "\n"),
            lti_tool_kid=_env("LTI_TOOL_KID") or "lti-2026-1",
            lti_salt_current=_env("LTI_SALT_CURRENT"),
            lti_salts=lti_salts,
            lti_platforms=lti_platforms,
            teacher_api_token=_env("TEACHER_API_TOKEN"),
            statistik_token=_env("STATISTIK_TOKEN"),
            peer_apis=parse_peer_apis(_env("OM_PEER_APIS")),
            plugin_directory_url=plugin_directory_url,
            plugin_allow_private=_env("OM_PLUGIN_ALLOW_PRIVATE") == "1",
            renderer_url=renderer_url,
            renderer_token=renderer_token,
            renderer_timeout=renderer_timeout,
            renderer_allow_private=renderer_allow_private,
        )
        # LTI 1.3 über plain HTTP wäre angreifbar (id_token im Klartext-POST): nur HTTPS erlauben
        # (lokale Entwicklung auf localhost/127.0.0.1 ausgenommen).
        if settings.lti_configured:
            try:
                basis = urlsplit(settings.base_url)
                basis.port
            except ValueError:
                raise RuntimeError('LTI 1.3 benötigt eine gültige HTTPS-URL für OM_BASE_URL') from None
            if (not basis.hostname or basis.scheme != "https"
                    and not (basis.scheme == "http" and basis.hostname in LOOPBACK_HOSTS)):
                raise RuntimeError('LTI 1.3 benötigt HTTPS für OM_BASE_URL')
        return settings
