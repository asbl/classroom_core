"""Löschkonzept: Zugang und Aufbewahrung sind getrennt.

- `expires` beendet nur den Zugang. Ergebnisse (Codes samt Events, Classroom-Aufträge samt Fortschritt und
  Abgaben, Lernstandsdaten) bleiben bis 30 Tage nach Ende des auf sie folgenden Schuljahres (`loeschdatum`).
- `cleanup_expired` läuft beim App-Start und auf POST /api/admin/cleanup (Bearer PUBLISH_KEY).
- `purge_code_data` löscht die Daten eines einzelnen Codes sofort (beim Sperren via
  /api/admin/codes/revoke oder online im Lehrkraftbereich via /lehrkraft/code/{id}/entfernen);
  die Code-Zeile bleibt bis zum Löschdatum als Label bestehen.
- LTI-Pseudonyme „vergisst“ das Schuljahres-Salz: ohne LTI_SALT_<jahr> für das laufende Jahr
  antwortet der Launch 503 (Rotation siehe README/Runbook).
"""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone

LOG = logging.getLogger("online-material.cleanup")
NACHFRIST_TAGE = 30


def _schuljahr(tag: date) -> int:
    """Kalenderjahr, in dem das Schuljahr von `tag` am 1. August begonnen hat."""
    return tag.year if tag.month >= 8 else tag.year - 1


def loeschdatum(datum: str) -> str:
    """Letzter Aufbewahrungstag: 30 Tage nach Ende des Schuljahres, das auf das von `datum` folgt."""
    return (date(_schuljahr(date.fromisoformat(datum)) + 2, 7, 31) + timedelta(days=NACHFRIST_TAGE)).isoformat()


def loeschgrenze(heute: str) -> str:
    """Alles mit einem Datum davor darf am Tag `heute` gelöscht werden (Umkehrung von `loeschdatum`)."""
    stichtag = date.fromisoformat(heute) - timedelta(days=NACHFRIST_TAGE)
    return date(_schuljahr(stichtag) - 1, 8, 1).isoformat()


def _purge_code_data(db: sqlite3.Connection, code_id: int) -> dict:
    db.execute("DELETE FROM foerder_empfaenger WHERE code_id = ?", (code_id,))
    db.execute("DELETE FROM kompetenztest_attempts WHERE owner LIKE ?", (f"code:{code_id}:%",))
    events = db.execute("DELETE FROM events WHERE code_id = ?", (code_id,)).rowcount
    xapi = db.execute("DELETE FROM xapi_statements WHERE code_id = ?", (code_id,)).rowcount
    storage = db.execute("DELETE FROM user_storage WHERE code_id = ?", (code_id,)).rowcount
    return {"events": events, "xapi": xapi, "user_storage": storage}


def purge_code_data(db: sqlite3.Connection, code_id: int) -> dict:
    with db:
        return _purge_code_data(db, code_id)


def cleanup_expired(db: sqlite3.Connection, today: str | None = None) -> dict:
    from .lernstand5 import foerderverlauf_sichern, schuljahr_bereinigen
    from .rueckmeldungen import bereinigen
    from . import anmeldebremse

    today = today or date.today().isoformat()
    grenze = loeschgrenze(today)
    with db:
        db.execute("DELETE FROM kompetenztest_attempts WHERE expires <= ?", (int(time.time()),))
        expired = [row[0] for row in db.execute("SELECT id FROM codes WHERE expires < ?", (grenze,))]
        for code_id in expired:
            _purge_code_data(db, code_id)
            db.execute("DELETE FROM codes WHERE id = ?", (code_id,))
        # Testversuche enden mit dem Zugang; Ergebnisse bleiben am Auftrag.
        abgelaufene_auftraege = [row[0] for row in db.execute(
            "SELECT id FROM classroom_auftraege WHERE expires < ?", (today,))]
        for auftrag_id in abgelaufene_auftraege:
            db.execute("DELETE FROM kompetenztest_attempts WHERE owner LIKE ?", (f"cr:{auftrag_id}:%",))
        foerderverlauf_sichern(db, today)
        erhebungen = schuljahr_bereinigen(db, today)
        bereinigen(db, today)
        anmeldebremse.bereinigen(db)
        # Samt Pseudonymen und Fortschritt (ON DELETE CASCADE, FK an in db.connect).
        classroom = db.execute("DELETE FROM classroom_auftraege WHERE expires < ?", (grenze,)).rowcount
        # Player-Versuche ohne Events (Dialog geöffnet, nie gespielt) nach 7 Tagen verwerfen;
        # Versuche MIT Events bleiben erhalten, solange ihr Auftrag besteht (Lernstatistik).
        stale = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
        player = db.execute(
            "DELETE FROM player_attempts WHERE erstellt < ? AND NOT EXISTS"
            " (SELECT 1 FROM player_events pe WHERE pe.attempt_id = player_attempts.attempt_id)",
            (stale,),
        ).rowcount
    purged = len(expired)
    if purged:
        LOG.info("cleanup: %d Codes nach Ablauf der Aufbewahrung samt Daten gelöscht (Stichtag %s)", purged, today)
    if classroom:
        LOG.info("cleanup: %d Classroom-Aufträge nach Ablauf der Aufbewahrung gelöscht (Stichtag %s)",
                 classroom, today)
    if erhebungen:
        LOG.info("cleanup: %d Lernstandserhebungen nach Ablauf der Aufbewahrung gelöscht (Stichtag %s)", erhebungen, today)
    if player:
        LOG.info("cleanup: %d Player-Versuche ohne Events gelöscht", player)
    return {"date": today, "deleted_codes": purged, "deleted_code_ids": expired,
            "deleted_classroom_auftraege": classroom, "deleted_player_attempts": player}
