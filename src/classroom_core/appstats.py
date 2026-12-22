"""GET /api/stats — anonymisierte Zeit- und Erfolgsstatistik je Online-Übung (App-Version).

Wo die Daten gespeichert werden (und warum dort):

* Gesammelt werden sie über den bestehenden Kanal POST /api/events — jede Oberfläche, die den
  Code hat (Lernapps via core/report.js, Einstiegsseite, persönliche Seite), kann sie senden.
  Jedes `task`-Event trägt bereits `data.ms` (Bearbeitungszeit) und `data.ok`/`data.hint`
  (Erfolg) und landet mit seiner App-Version in der Spalte `events.version` (aus dem Manifest
  aufgelöst bzw. vom Client als `app_version` gemeldet).
* Ablegen: die Roh-Events bleiben pro Code in `events` (bestehender, löschbarer Bestand).
  Für oberflächenübergreifende, anonymisierte Auswertungen (z. B. Zeitschätzung „ca. X Min“
  auf der persönlichen Seite) wird hier zur Laufzeit aggregiert — ohne code_id, ohne Gerät:
  die Antwort enthält nur Zähler je (Einsatz, Version). UserStorage/localStorage kämen nicht
  infrage: die wären pro Code bzw. pro Gerät gespeichert und nicht teilbar.
* App-Version: Publish trägt je Übung `v` (sha256[:16] der App-Datei) ins Manifest. Diese
  Auswertung wertet nur Events aus, deren `version` der laut aktuellem Manifest gültigen
  Version des Einsatzes entspricht. Wird eine App überarbeitet und neu publiziert, hat sie
  einen neuen Hash — die Statistik beginnt unter der neuen Version bei null, alte Versionen
  bleiben in `events` unberücksichtigt.

Antwort: {"klasse": …, "sets": {"om:<stunde>:<set>": {"v", "n", "ms", "ok0", "ok_hint", "wrong"}}}
  ok0 = ohne Hilfe richtig, ok_hint = mit Hilfe richtig (Klassifikation wie app/stats.py).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from fastapi import Request
from fastapi.responses import JSONResponse

from .codes import is_valid_format, verify_code
from .config import Settings
from .catalog import classroom_reader
from .catalog.schema_v1 import einsatz_key, stunden_id
from .stats import MAX_MS, SCHULZEIT, manifest_index, num


def set_versionen(manifest: dict | None) -> dict[tuple[str, str], str]:
    """{(stunden_id, set_id): App-Version `v`} aus dem Manifest (Publish: sha256[:16] der App-Datei)."""
    out: dict[tuple[str, str], str] = {}
    for stunde in (manifest or {}).get("stunden", []) or []:
        sid = stunden_id(stunde)
        for u in stunde.get("uebungen") or []:
            set_id = u.get("set")
            if isinstance(set_id, str) and set_id:
                out[(sid, set_id)] = str(u.get("v") or "")
    return out


def wiederholungen(db, manifest, code_id, heute):
    index = manifest_index(manifest)
    stand, geuebt = {}, set()
    for zeit, stunde, kennung, daten in db.execute(
            "SELECT ts, stunde, set_id, data FROM events WHERE code_id=? AND type='round' ORDER BY ts, rowid",
            (code_id,)):
        meta = index.get((stunde or '', kennung))
        if not meta:
            continue
        runde = json.loads(daten)
        if not isinstance(runde, dict):
            continue
        richtig, gesamt = runde.get('correct'), runde.get('total')
        if type(richtig) is not int or type(gesamt) is not int or not 0 <= richtig <= gesamt or not gesamt:
            continue
        key = einsatz_key(meta['stunde'], kennung)
        tag = datetime.fromtimestamp(zeit, SCHULZEIT).date()
        if tag >= heute:
            geuebt.add(key)
            continue
        vorher, serie, _ = stand.get(key, (None, 0, False))
        fehler = richtig < gesamt
        stand[key] = (tag, 0 if fehler else min(4, serie + (tag != vorher)), fehler)
    kandidaten = []
    for key, (tag, serie, fehler) in stand.items():
        termin = tag + timedelta(days=(1, 1, 3, 7, 21)[serie])
        if termin <= heute:
            kandidaten.append((not fehler, termin, key))
    return [{'einsatz': key, 'fehler': not sicher} for sicher, _, key in sorted(kandidaten)[:3]
            if key not in geuebt]


def aggregiere(db: sqlite3.Connection, manifest: dict | None, klasse: str) -> dict[str, dict]:
    """Aggregiert alle task-Events nicht gesperrter Codes je Einsatz — nur mit der laut Manifest
    aktuellen App-Version. Ergebnis: {einsatz_key: {v, n, ms, ok0, ok_hint, wrong}}."""
    mindex = manifest_index(manifest)
    versionen = set_versionen(manifest)
    sets: dict[str, dict] = {}
    for set_id, stunde, version, data_json in db.execute(
            "SELECT e.set_id, e.stunde, e.version, e.data FROM events e"
            " JOIN codes c ON c.id = e.code_id WHERE e.type = 'task' AND c.revoked = 0 AND c.klasse=?", (klasse,)):
        if not set_id:
            continue
        meta = mindex.get((stunde or "", set_id))
        if not meta:
            continue   # Set nicht (mehr) im aktuellen Manifest
        v = versionen.get((meta["stunde"], set_id), "")
        if (version or "") != v:
            continue   # Event stammt von einer überarbeiteten (alten) App-Version
        key = einsatz_key(meta["stunde"], set_id)
        s = sets.setdefault(key, {"v": v, "n": 0, "ms": 0, "ok0": 0, "ok_hint": 0, "wrong": 0})
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        ok = d.get("ok") is True or d.get("ok") == 1
        hint = num(d.get("hint"), cap=1000)
        s["n"] += 1
        s["ms"] += num(d.get("ms"), cap=MAX_MS)
        if ok and not hint:
            s["ok0"] += 1
        elif ok:
            s["ok_hint"] += 1
        else:
            s["wrong"] += 1
    return sets


async def get_stats(request: Request, settings: Settings, db: sqlite3.Connection) -> JSONResponse:
    code = request.headers.get("X-Code") or ""
    if not is_valid_format(code):
        return JSONResponse({"detail": "Code fehlt oder ist ungültig."}, status_code=401)
    who = verify_code(db, code, settings.code_pepper)
    if not who:
        return JSONResponse({"detail": "Unbekannter oder abgelaufener Code."}, status_code=401)
    manifest = classroom_reader(settings, required=True).manifest_v1(who["klasse"])
    sets = aggregiere(db, manifest, who['klasse'])
    plan = []
    if who['kind'] == 'einzeln' and request.query_params.get('plan') == '1':
        plan = wiederholungen(db, manifest, who['id'], datetime.now(SCHULZEIT).date())
    return JSONResponse({"klasse": who["klasse"], "sets": sets, "wiederholen": plan},
                        headers={"Cache-Control": "no-store"})
