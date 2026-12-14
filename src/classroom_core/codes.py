"""Schüler-Codes: Erzeugung, Hash, Verifikation.

Der Klartext-Code wird nie gespeichert — nur SHA-256(code + Pepper). Das Nachschlagen
erfolgt über den Hash (gleichzeitig die Verifikation). Format: 8 Zeichen Crockford Base32
(ohne I/L/O/U), gruppiert XXXX-XXXX (~40 Bit; mit nginx-limit_req nicht brute-forcebar).
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import sqlite3
from datetime import date

from cryptography.fernet import Fernet

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_RE_CHARS = set(CROCKFORD) | {"-"}


def _fernet(state_key: bytes) -> Fernet:
    """Ableitung aus dem LTI_STATE_KEY: der Klartext-Code liegt nur verschlüsselt in der DB."""
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(state_key).digest()))


def seal_code(code: str, state_key: bytes) -> str:
    return _fernet(state_key).encrypt(code.encode()).decode()


def open_code(enc: str, state_key: bytes) -> str:
    return _fernet(state_key).decrypt(enc.encode()).decode()


def normalize(code: str) -> str:
    return (code or "").strip().upper()


def is_valid_format(code: str) -> bool:
    code = normalize(code)
    if len(code) != 9 or code[4] != "-" or not set(code) <= CODE_RE_CHARS:
        return False
    return all(c in CROCKFORD for c in code[:4] + code[5:])


def hash_code(code: str, pepper: str) -> str:
    return hashlib.sha256((normalize(code) + "\x1f" + pepper).encode()).hexdigest()


def generate_code() -> str:
    raw = "".join(secrets.choice(CROCKFORD) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def create_code(db: sqlite3.Connection, *, klasse: str, lerngruppe: str, pepper: str, expires: str,
                lti_pseudonym: str | None = None, kind: str = "einzeln",
                seal_key: bytes | None = None) -> str:
    """Legt einen Code an und gibt den Klartext-Code zurück (einmalig, z. B. für die QR-Liste).
    Gespeichert wird außer dem Hash nur ein Anzeige-Label (erste 4 Zeichen), nie der ganze Code.
    `lti_pseudonym` bindet den Code an einen LTI-Launch (UNIQUE — alte Bindung vorher lösen).
    Mit `seal_key` wird der Klartext zusätzlich verschlüsselt abgelegt, damit die Lehrkraft
    den Code später im Dashboard wieder ansehen kann (nie im Klartext, nie in Logs)."""
    if lti_pseudonym:
        db.execute("UPDATE codes SET lti_pseudonym = NULL WHERE lti_pseudonym = ?", (lti_pseudonym,))
    for _ in range(100):
        code = generate_code()
        try:
            db.execute(
                "INSERT INTO codes(hash, label, klasse, lerngruppe, lti_pseudonym, created, expires, kind,"
                " lti_code_enc) VALUES (?,?,?,?,?,?,?,?,?)",
                (hash_code(code, pepper), code[:4] + "-****", klasse, lerngruppe, lti_pseudonym,
                 date.today().isoformat(), expires, "klasse" if kind == "klasse" else "einzeln",
                 seal_code(code, seal_key) if seal_key else None),
            )
            db.commit()
            return code
        except sqlite3.IntegrityError:
            continue
    raise RuntimeError("Code-Kollision nach 100 Versuchen")


def code_for_lti(db: sqlite3.Connection, *, pseudonym_value: str, klasse: str, lerngruppe: str,
                 pepper: str, state_key: bytes, expires: str) -> str:
    """Code zur LTI-Pseudonym-Bindung: vorhanden+gültig -> entschlüsseln, sonst neu anlegen.

    Gesperrte/abgelaufene Bindungen werden durch einen neuen Code ersetzt (Re-Identifikation
    über dieselbe Moodle-sub).
    """
    today = date.today().isoformat()
    row = db.execute("SELECT id, revoked, expires, lti_code_enc FROM codes WHERE lti_pseudonym = ?",
                     (pseudonym_value,)).fetchone()
    if row and not row[1] and row[2] >= today and row[3]:
        try:
            return open_code(row[3], state_key)
        except Exception:
            pass  # Entschlüsselung fehlgeschlagen -> neu ausstellen
    code = create_code(db, klasse=klasse, lerngruppe=lerngruppe, pepper=pepper, expires=expires,
                       lti_pseudonym=pseudonym_value)
    db.execute("UPDATE codes SET lti_code_enc = ? WHERE lti_pseudonym = ?",
               (seal_code(code, state_key), pseudonym_value))
    db.commit()
    return code


def verify_code(db: sqlite3.Connection, code: str, pepper: str) -> dict | None:
    """Code gegen die Hashes prüfen; abgelaufen oder gesperrt -> None."""
    if not is_valid_format(code):
        return None
    row = db.execute(
        "SELECT id, klasse, lerngruppe, expires, revoked, kind FROM codes WHERE hash = ?",
        (hash_code(code, pepper),),
    ).fetchone()
    if not row or row[4] or row[3] < date.today().isoformat():
        return None
    return {"id": row[0], "klasse": row[1], "lerngruppe": row[2], "expires": row[3],
            "kind": row[5] or "einzeln"}
