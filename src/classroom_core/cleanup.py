"""Löschkonzept (Phase 6): Codes und ihre Daten werden gelöscht, sobald `expires` erreicht ist.

- `cleanup_expired` läuft beim App-Start und auf POST /api/admin/cleanup (Bearer PUBLISH_KEY):
  Events + xAPI-Statements + Code-Zeile aller abgelaufenen Codes. Export für die Lehrkraft
  vorher über /lehrkraft/export.* (Doku verweist darauf).
- `purge_code_data` löscht die Daten eines einzelnen Codes sofort (beim Sperren via
  /api/admin/codes/revoke oder online im Lehrkraftbereich via /lehrkraft/code/{id}/entfernen);
  die Code-Zeile bleibt bis zum Ablauf als Label bestehen.
- LTI-Pseudonyme „vergisst“ das Schuljahres-Salz: ohne LTI_SALT_<jahr> für das laufende Jahr
  antwortet der Launch 503 (Rotation siehe README/Runbook).
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime, timedelta, timezone

LOG = logging.getLogger("online-material.cleanup")


def purge_code_data(db: sqlite3.Connection, code_id: int) -> dict:
    events = db.execute("DELETE FROM events WHERE code_id = ?", (code_id,)).rowcount
    xapi = db.execute("DELETE FROM xapi_statements WHERE code_id = ?", (code_id,)).rowcount
    storage = db.execute("DELETE FROM user_storage WHERE code_id = ?", (code_id,)).rowcount
    db.commit()
    return {"events": events, "xapi": xapi, "user_storage": storage}


def cleanup_expired(db: sqlite3.Connection, today: str | None = None) -> dict:
    today = today or date.today().isoformat()
    expired = [row[0] for row in db.execute("SELECT id FROM codes WHERE expires < ?", (today,))]
    purged = 0
    for code_id in expired:
        purge_code_data(db, code_id)
        db.execute("DELETE FROM codes WHERE id = ?", (code_id,))
        purged += 1
    # Classroom-Aufträge samt Pseudonymen und Fortschritt (ON DELETE CASCADE, FK an in db.connect).
    classroom = db.execute("DELETE FROM classroom_auftraege WHERE expires < ?", (today,)).rowcount
    # Player-Versuche ohne Events (Dialog geöffnet, nie gespielt) nach 7 Tagen verwerfen;
    # Versuche MIT Events bleiben bis zum Auftragsablauf erhalten (Lernstatistik).
    stale = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
    player = db.execute(
        "DELETE FROM player_attempts WHERE erstellt < ? AND NOT EXISTS"
        " (SELECT 1 FROM player_events pe WHERE pe.attempt_id = player_attempts.attempt_id)",
        (stale,),
    ).rowcount
    db.commit()
    if purged:
        LOG.info("cleanup: %d abgelaufene Codes samt Daten gelöscht (Stichtag %s)", purged, today)
    if classroom:
        LOG.info("cleanup: %d abgelaufene Classroom-Aufträge samt Daten gelöscht (Stichtag %s)",
                 classroom, today)
    if player:
        LOG.info("cleanup: %d Player-Versuche ohne Events gelöscht", player)
    return {"date": today, "deleted_codes": purged, "deleted_code_ids": expired,
            "deleted_classroom_auftraege": classroom, "deleted_player_attempts": player}
