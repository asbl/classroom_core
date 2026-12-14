"""Zwei-Faktor-Anmeldung für den Lehrkraftbereich: TOTP (RFC 6238) und Login-Bremse.

- TOTP: SHA-1, 6 Stellen, 30 s — das, was jede Authenticator-App kann. Das Geheimnis liegt in
  `teacher_settings` (SQLite im Daten-Volume, im nächtlichen Backup enthalten). Zurücksetzen bei
  verlorenem Gerät nur auf dem Server (Runbook), nicht über das Dashboard.
- Bremse: Fehlversuche (Passwort oder Code) je Absender-IP; ab dem 5. wächst die Wartezeit
  (2, 4, 8 … höchstens 60 s). Bewusst keine harte Sperre: hinter der Schul-NAT teilen sich alle
  Geräte eine IP, ein Kind darf die Lehrkraft nicht aussperren können.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import secrets
import sqlite3
import struct
import time
from urllib.parse import quote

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


class Bremse:
    """Wachsende Wartezeit nach Fehlversuchen, je Schlüssel (IP). Nur im Arbeitsspeicher."""

    FREI = 4          # so viele Fehlversuche ohne Wartezeit
    MAX_WARTEN = 60
    VERGESSEN = 3600  # nach 1 h ohne Fehlversuch beginnt die Zählung neu

    def __init__(self):
        self._eintraege: dict[str, tuple[int, float, float]] = {}   # key -> (fehler, frei_ab, zuletzt)

    def wartezeit(self, key: str, now: float | None = None) -> int:
        now = now if now is not None else time.time()
        fehler, frei_ab, zuletzt = self._eintraege.get(key, (0, 0.0, 0.0))
        if now - zuletzt > self.VERGESSEN:
            self._eintraege.pop(key, None)
            return 0
        return max(0, math.ceil(frei_ab - now))

    def fehlschlag(self, key: str, now: float | None = None) -> int:
        now = now if now is not None else time.time()
        fehler, _, zuletzt = self._eintraege.get(key, (0, 0.0, 0.0))
        if now - zuletzt > self.VERGESSEN:
            fehler = 0
        fehler += 1
        warten = 0 if fehler <= self.FREI else min(2 ** (fehler - self.FREI), self.MAX_WARTEN)
        self._eintraege[key] = (fehler, now + warten, now)
        if len(self._eintraege) > 5000:     # Speicher begrenzen: Alte zuerst vergessen
            for k in [k for k, v in self._eintraege.items() if now - v[2] > self.VERGESSEN]:
                del self._eintraege[k]
        return fehler

    def erfolg(self, key: str) -> None:
        self._eintraege.pop(key, None)
