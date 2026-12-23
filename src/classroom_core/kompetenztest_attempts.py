"""Serverseitige, kurze Versuche für Kompetenztests.

Der Browser erhält nur eine zufällige Versuchkennung. Seed, Testversion und die beim Start
freigegebenen Kompetenzen bleiben in der Datenbank; Antworten werden nie gespeichert.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from typing import Any
from urllib.parse import parse_qsl

from .kompetenztest import Kompetenztest, TestFehler, ausgabe, auswerten, neuer_seed

ATTEMPT_TTL = 2 * 60 * 60
_ATTEMPT_RE = re.compile(r"[A-Za-z0-9_-]{24,64}")


def auswahl_ids(test: Kompetenztest, kennungen: Any, erlaubt: Any = None) -> list[str]:
    """Validiere eine Auswahl und gib sie in der Reihenfolge der Testdatei zurück.

    `erlaubt=None` bedeutet alle Kompetenzen des Tests. Eine leere oder unbekannte
    Freigabe ist dagegen keine Freigabe und wird abgelehnt.
    """
    if kennungen is not None and (not isinstance(kennungen, (list, tuple))
                                  or not kennungen or len(kennungen) > 80
                                  or any(not isinstance(k, str) for k in kennungen)
                                  or len(set(kennungen)) != len(kennungen)):
        raise TestFehler("Ungültige Kompetenzen.")
    if erlaubt is not None:
        if (not isinstance(erlaubt, (list, tuple)) or not erlaubt or len(erlaubt) > 80
                or any(not isinstance(k, str) for k in erlaubt)
                or len(set(erlaubt)) != len(erlaubt) or set(erlaubt) - set(test.ids())):
            raise TestFehler("Ungültige Kompetenzauswahl.")
        if kennungen is None or set(kennungen) - set(erlaubt):
            raise TestFehler("Kompetenz nicht freigegeben.")
    gesucht = set(kennungen) if kennungen is not None else set(test.ids())
    if not gesucht or gesucht - set(test.ids()):
        raise TestFehler("Unbekannte Kompetenz.")
    return [k.id for k in test.kompetenzen if k.id in gesucht]


def freigabe_aus_query(test: Kompetenztest, query: str | None) -> list[str] | None:
    """Liest die serverseitig aus dem Manifest stammende `kompetenzen`-Freigabe."""
    try:
        werte = [wert for key, wert in parse_qsl(query or "", keep_blank_values=True)
                 if key == "kompetenzen"]
    except ValueError:
        raise TestFehler("Ungültige Kompetenzauswahl.") from None
    if not werte:
        return None
    if len(werte) != 1:
        raise TestFehler("Ungültige Kompetenzauswahl.")
    return auswahl_ids(test, werte[0].split(","))


def _material_hash(data: bytes) -> str:
    if not isinstance(data, bytes) or not data:
        raise TestFehler("Testdatei fehlt.")
    return hashlib.sha256(data).hexdigest()


def _owner(owner: str) -> str:
    if not isinstance(owner, str) or not 1 <= len(owner) <= 256:
        raise TestFehler("Ungültiger Versuchskontext.")
    return owner


def start_versuch(db, test: Kompetenztest, data: bytes, kennungen: Any, owner: str,
                  erlaubt: Any = None, *, now: int | None = None) -> dict[str, Any]:
    """Legt einen serverseitigen Versuch an und liefert die Fassung ohne Seed."""
    ids = auswahl_ids(test, kennungen, erlaubt)
    owner = _owner(owner)
    material = _material_hash(data)
    erstellt = int(time.time() if now is None else now)
    attempt = secrets.token_hex(16)
    seed = neuer_seed()
    with db:
        db.execute("DELETE FROM kompetenztest_attempts WHERE expires <= ?", (erstellt,))
        db.execute(
            "INSERT INTO kompetenztest_attempts"
            "(attempt_id,owner,material,kompetenzen,seed,created,expires,used) VALUES (?,?,?,?,?,?,?,0)",
            (attempt, owner, material, json.dumps(ids, separators=(",", ":")), seed,
             erstellt, erstellt + ATTEMPT_TTL))
    fassung = ausgabe(test, ids, seed)
    fassung.pop("seed", None)
    fassung["attempt"] = attempt
    return fassung


def wert_versuch(db, test: Kompetenztest, data: bytes, kennungen: Any, attempt: Any,
                 antworten: Any, owner: str, erlaubt: Any = None, *,
                 now: int | None = None) -> tuple[dict[str, Any], str]:
    """Wertet genau einen gültigen, noch nicht verbrauchten Versuch aus."""
    if not isinstance(attempt, str) or not _ATTEMPT_RE.fullmatch(attempt):
        raise TestFehler("Testversuch fehlt oder ist ungültig.")
    if not isinstance(antworten, dict):
        raise TestFehler("Antworten müssen ein Objekt sein.")
    owner = _owner(owner)
    material = _material_hash(data)
    jetzt = int(time.time() if now is None else now)
    with db:
        row = db.execute(
            "SELECT kompetenzen,seed,expires,used FROM kompetenztest_attempts"
            " WHERE attempt_id=? AND owner=? AND material=?",
            (attempt, owner, material)).fetchone()
        if not row or row[3] or row[2] <= jetzt:
            raise TestFehler("Testversuch ist ungültig, abgelaufen oder bereits ausgewertet.")
        try:
            gestartet = json.loads(row[0])
        except (TypeError, ValueError):
            raise TestFehler("Testversuch ist ungültig.") from None
        ids = auswahl_ids(test, kennungen, gestartet)
        if erlaubt is not None:
            ids = auswahl_ids(test, ids, erlaubt)
        ergebnis = auswerten(test, ids, row[1], antworten)
        geaendert = db.execute(
            "UPDATE kompetenztest_attempts SET used=1 WHERE attempt_id=? AND used=0",
            (attempt,)).rowcount
        if geaendert != 1:
            raise TestFehler("Testversuch wurde bereits ausgewertet.")
    return ergebnis, attempt
