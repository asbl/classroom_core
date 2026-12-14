"""Einstellungen des Dienstes: alles aus der Umgebung, `NAME_FILE`-Varianten lesen Docker-Secrets.

Es werden bewusst keine personenbezogenen Daten konfiguriert — der Dienst kennt weder Namen
noch E-Mails, nur gehashte Codes und LTI-Pseudonyme.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

DEFAULT_BASE_URL = "http://localhost:8000"
SALT_PREFIX = "LTI_SALT_"


@dataclass(frozen=True)
class Platform:
    """Eine registrierte LTI-Plattform (Moodle). Nur Adressen und Kennungen, nichts über Menschen."""

    issuer: str
    client_id: str
    auth_login_url: str
    jwks_url: str
    deployment_ids: frozenset


def parse_platforms(raw: str) -> dict:
    """JSON je iss: {client_id, auth_login_url, jwks_url, deployment_ids: [...]}."""
    data = json.loads(raw)
    out = {}
    for issuer, entry in data.items():
        out[issuer] = Platform(
            issuer=issuer,
            client_id=entry["client_id"],
            auth_login_url=entry["auth_login_url"],
            jwks_url=entry["jwks_url"],
            deployment_ids=frozenset(str(d) for d in (entry.get("deployment_ids") or [])),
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
    # Weitere eigene Domains derselben Instanz (z. B. classroom.example.org), kommagetrennt in
    # OM_EXTRA_BASE_URLS — LTI-target_link_uri und Redirects duerfen auf jede davon zeigen.
    extra_base_urls: tuple = ()
    product: str = 'legacy'

    @property
    def database(self) -> Path:
        from .db import DB_NAME
        return self.data_dir / (DB_NAME if self.product == 'legacy' else f'{self.product}.sqlite3')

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
        default_url = DEFAULT_BASE_URL
        settings = cls(
            product=product,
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
        )
        # LTI 1.3 über plain HTTP wäre angreifbar (id_token im Klartext-POST): nur HTTPS erlauben
        # (lokale Entwicklung auf localhost/127.0.0.1 ausgenommen).
        if settings.lti_configured and not settings.base_url.startswith("https://") \
                and "localhost" not in settings.base_url and "127.0.0.1" not in settings.base_url:
            raise RuntimeError('LTI 1.3 benötigt HTTPS für OM_BASE_URL')
        return settings
