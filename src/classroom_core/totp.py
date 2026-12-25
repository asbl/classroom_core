"""Zwei-Faktor-Anmeldung für den Lehrkraftbereich: TOTP (RFC 6238).

- TOTP: SHA-1, 6 Stellen, 30 s — das, was jede Authenticator-App kann. Das Geheimnis liegt in
  `teacher_settings` (SQLite im Daten-Volume, im nächtlichen Backup enthalten). Zurücksetzen bei
  verlorenem Gerät nur auf dem Server (Runbook), nicht über das Dashboard.
- Die Bremse gegen Durchprobieren liegt in `anmeldebremse`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import sqlite3
import struct
import time
from urllib.parse import quote

from .anmeldebremse import Bremse  # noqa: F401  bisheriger Ort

STEP = 30
DIGITS = 6
WINDOW = 1            # ±1 Zeitschritt Uhrenabweichung
ISSUER = "Online-Material"
KEY = "totp_secret"


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret: str, counter: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def match(secret: str, code: str, now: float | None = None) -> int | None:
    """Zeitschritt, zu dem `code` passt (für den Replay-Schutz), sonst None."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    current = int((now if now is not None else time.time()) // STEP)
    for counter in range(current - WINDOW, current + WINDOW + 1):
        if hmac.compare_digest(code_at(secret, counter), code):
            return counter
    return None


def uri(secret: str, account: str = "Lehrkraft") -> str:
    label = quote(f"{ISSUER}:{account}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}&digits={DIGITS}&period={STEP}"


def qr_svg(text: str) -> str:
    """QR-Code als Inline-SVG (nur Markup, kein Style/Script — passt zur CSP default-src 'self')."""
    import segno
    return segno.make(text, error="m").svg_inline(scale=5, dark="#17191d", light="#ffffff")


def stored_secret(db: sqlite3.Connection) -> str | None:
    row = db.execute("SELECT value FROM teacher_settings WHERE key = ?", (KEY,)).fetchone()
    return row[0] if row else None


def store_secret(db: sqlite3.Connection, secret: str) -> None:
    with db:
        db.execute("INSERT INTO teacher_settings(key, value) VALUES (?, ?)"
                   " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (KEY, secret))
