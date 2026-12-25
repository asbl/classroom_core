"""Auswertung der Events für das Lehrkraft-Dashboard (Plan Abschnitt 7) — reine Funktionen.

Klassifikation wie in mathe-apps-container engines/grundschule/core/log.js:
  ok && !hint  = ohne Hilfe richtig   (ok0)
  ok && hint>0 = mit Hilfe richtig    (okHint)
  !ok          = falsch (Lösung gezeigt)
  rep == 1     = Wiederholungs-/Zusatzaufgabe danach (rep; rep_ok0 = dann ohne Hilfe gelöst)
Zeit: Summe data.ms je Aufgabe + first/last ts. due-Vergleich: Event-ts gegen das `due`
der Stunde aus dem veröffentlichten Klassenkatalog.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from os import PathLike

from .catalog.reader import CatalogReader, webroot_reader
from .catalog.schema_v1 import (  # noqa: F401  SCHULZEIT/parse_due: bestehende Importe aus stats
    SCHULZEIT,
    app_stunde,
    einsatz_key,
    einsatz_teile,
    parse_due,
    stunden_aliasse,
    stunden_id,
)
MAX_MS = 6 * 3600 * 1000   # eine Aufgabe zaehlt hoechstens 6 h — schuetzt die Summen vor Ausreissern


def num(value, cap: int = MAX_MS) -> int:
    """Zahl aus Client-Daten: nur endliche, nicht negative Zahlen, sonst 0; nach oben gekappt.
    Die Events kommen von den SuS-Geraeten — ein kaputter Wert darf das Dashboard nicht sprengen."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0
    return max(0, min(int(value), cap))


# Anzeigenamen für Kennungen, die nicht „Klasse NN“ heißen sollen (Kurse der Oberstufe).
# Muss zu KLASSEN_NAMEN in webroot/zeitstrahl.js passen.
KLASSEN_NAMEN = {"klasse-12": "Q1 Informatik"}


def klassen_name(klasse: str) -> str:
    """'klasse-05' -> 'Klasse 05', 'klasse-12' -> 'Q1 Informatik'."""
    return KLASSEN_NAMEN.get(klasse) or str(klasse or "").replace("klasse-", "Klasse ")


def lokalzeit(ts: int, muster: str) -> str:
    return datetime.fromtimestamp(ts, SCHULZEIT).strftime(muster)


def load_manifest(webroot: str | PathLike | CatalogReader, klasse: str) -> dict | None:
    """Veröffentlichtes Klassenmanifest (Schema 1) über den Inhaltskatalog (ADR 0001).

    Pfade bleiben für den Altbetrieb und die Paketwerkzeuge unterstützt.
    Jeder Aufruf erhält eine eigene Kopie; Änderungen durch Aufrufer wirken nicht zurück."""
    reader = webroot_reader(webroot) if isinstance(webroot, (str, PathLike)) else webroot
    return reader.manifest_v1(klasse)


def manifest_index(manifest: dict | None) -> dict:
    """Ordnet (Stundenangabe, Set) eindeutig zu. Mehrdeutige Altangaben bleiben offen."""
    exakt, alt = {}, {}
    for stunde in (manifest or {}).get("stunden", []) or []:
        sid = stunden_id(stunde)
        for u in stunde.get("uebungen") or []:
            set_id = u.get("set")
            if not isinstance(set_id, str) or not set_id:
                continue
            meta = {"stunde": sid, "due": stunde.get("due"), "pflicht": bool(u.get("pflicht")),
                    "titel": u.get("titel", set_id), "datum": stunde.get("datum") or "",
                    "stundentitel": stunde.get("titel") or ""}
            exakt.setdefault((sid, set_id), meta)
            for angabe in {"", stunde.get("datum") or "", app_stunde(u.get("url") or ""), *stunden_aliasse(stunde)}:
                kandidaten = alt.setdefault((angabe, set_id), {})
                kandidaten.setdefault(sid, meta)
    eindeutig = {key: next(iter(werte.values())) for key, werte in alt.items() if len(werte) == 1}
    return {**eindeutig, **exakt}


def done_einsaetze(done: dict, mindex: dict) -> dict:
    """Häkchen älterer Apps nur übernehmen, wenn genau ein Einsatz passt."""
    aus = {}
    for key, wert in done.items():
        stunde, set_id = einsatz_teile(key)
        meta = mindex.get((stunde, set_id))
        if not meta or not isinstance(wert, dict):
            continue
        aktuell = einsatz_key(meta["stunde"], set_id)
        if aktuell not in aus or key == aktuell:
            aus[aktuell] = wert
    return aus


ERR_RE = __import__("re").compile(r"[A-Z][A-Z0-9_]{0,39}")


def err_codes(d) -> list:
    """Fehlertypen eines LA.log-Satzes (engine.js `err`), nur gültige Kennungen (Client-Daten)."""
    err = d.get("err")
    return [e for e in err if isinstance(e, str) and ERR_RE.fullmatch(e)][:10] if isinstance(err, list) else []


def runden_zahlen(d) -> tuple[int, int, int] | None:
    """(ohne Hilfe richtig, mit Hilfe richtig, gesamt) eines Rundenergebnisses oder None."""
    correct, total, with_help = d.get("correct"), d.get("total"), d.get("withHelp", 0)
    if (type(correct) is not int or type(total) is not int or type(with_help) is not int
            or not 0 <= correct or not 0 < total <= 10000 or not 0 <= with_help or correct + with_help > total):
        return None
    return correct, with_help, total


def runden_fehler(d) -> dict[str, int]:
    """Fehlertypen einer Runde: {typ: anzahl}, nur gültige Kennungen (Client-Daten)."""
    errors = d.get("errors")
    return {typ: n for typ, n in errors.items() if isinstance(typ, str) and ERR_RE.fullmatch(typ)
            and type(n) is int and n > 0} if isinstance(errors, dict) else {}


def task_stats(rows, mindex) -> dict:
    """rows: [(ts, set_id, stunde, data-json-string)] der type='task'-Events eines Codes."""
    s = {"n": 0, "ok0": 0, "okHint": 0, "wrong": 0, "rep": 0, "rep_ok0": 0,
         "ms": 0, "first_ts": None, "last_ts": None, "in_time": 0, "late": 0, "no_due": 0,
         "per_set": {}, "per_einsatz": {}}
    for ts, set_id, stunde, data_json in rows:
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        ok = d.get("ok") is True or d.get("ok") == 1
        hint = num(d.get("hint"), cap=1000)
        rep = d.get("rep") == 1
        ms = num(d.get("ms"))
        s["n"] += 1
        s["ms"] += ms
        if ok and not hint:
            s["ok0"] += 1
            if rep:
                s["rep_ok0"] += 1
        elif ok:
            s["okHint"] += 1
        else:
            s["wrong"] += 1
        if rep:
            s["rep"] += 1
        s["first_ts"] = ts if s["first_ts"] is None else min(s["first_ts"], ts)
        s["last_ts"] = ts if s["last_ts"] is None else max(s["last_ts"], ts)
        meta = mindex.get((stunde or "", set_id), {})
        due_ts = parse_due(meta.get("due"))
        if due_ts is None:
            s["no_due"] += 1
        elif ts <= due_ts:
            s["in_time"] += 1
        else:
            s["late"] += 1
        if not set_id:
            continue
        einsatz = einsatz_key(meta.get("stunde") or stunde, set_id)
        for gruppen, key in ((s["per_set"], set_id), (s["per_einsatz"], einsatz)):
            ps = gruppen.setdefault(key, {"n": 0, "ok0": 0, "okHint": 0, "wrong": 0, "rep": 0, "ms": 0,
                                          "in_time": 0, "late": 0, "no_due": 0, "fehler": {},
                                          "pflicht": meta.get("pflicht", False), "titel": meta.get("titel", set_id)})
            if gruppen is s["per_einsatz"]:
                ps.update(set_id=set_id, datum=meta.get("datum", ""), stundentitel=meta.get("stundentitel", ""))
            ps["n"] += 1
            ps["ms"] += ms
            ps["ok0" if ok and not hint else "okHint" if ok else "wrong"] += 1
            # Fehlversuche nach Typ — auch bei Aufgaben, die danach ohne Hilfe gelöst wurden
            # (z. B. NUR_SPALTEN_ABGEZOGEN im ersten Versuch, richtig im zweiten).
            for e in err_codes(d):
                ps["fehler"][e] = ps["fehler"].get(e, 0) + 1
            if rep:
                ps["rep"] += 1
            if due_ts is None:
                ps["no_due"] += 1
            elif ts <= due_ts:
                ps["in_time"] += 1
            else:
                ps["late"] += 1
    return s


def cockpit_zeitraum():
    jetzt = datetime.now(SCHULZEIT)
    start = jetzt.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6)
    return start.timestamp(), jetzt.timestamp()


def code_rows(db, webroot, klasse=None, *, zeitraum=None):
    """Pro Code: Stammdaten + task_stats. Lädt je Klasse das Manifest aus dem Webroot.
    Liefert Liste von Dicts für Dashboard/Export. Events werden in einer Abfrage gebündelt."""
    sql = "SELECT c.id, c.klasse, c.lerngruppe, c.label, c.expires, c.revoked, c.created, c.kind FROM codes c"
    params = []
    if klasse:
        sql += " WHERE c.klasse = ?"
        params.append(klasse)
    codes = db.execute(sql, params).fetchall()
    tasks, sessions = defaultdict(list), defaultdict(list)
    event_sql = ("SELECT e.code_id,e.type,e.ts,e.set_id,e.stunde,e.data FROM events e "
                 "JOIN codes c ON c.id=e.code_id WHERE e.type IN ('task','session')")
    if klasse:
        event_sql += " AND c.klasse=?"
    event_sql += " ORDER BY e.code_id,e.type,e.ts"
    for cid, art, ts, set_id, stunde, data in db.execute(event_sql, params):
        if art == "task":
            tasks[cid].append((ts, set_id, stunde, data))
        else:
            sessions[cid].append((ts,))
    out = []
    manifests = {}
    for cid, kl, lg, label, expires, revoked, created, kind in codes:
        if kl not in manifests:
            manifests[kl] = manifest_index(load_manifest(webroot, kl))
        rows = tasks.get(cid, ())
        sess = sessions.get(cid, ())
        stats = task_stats(rows, manifests[kl])
        stats["logins"] = len(sess)
        stats["first_login"] = sess[0][0] if sess else None
        stats["last_login"] = sess[-1][0] if sess else None
        out.append({"id": cid, "klasse": kl, "lerngruppe": lg, "label": label,
                    "expires": expires, "revoked": bool(revoked), "created": created,
                    "kind": kind or "einzeln", "stats": stats})
        if zeitraum is not None:
            seit, bis = zeitraum
            out[-1]["aktuell"] = task_stats((row for row in rows if seit <= row[0] <= bis), manifests[kl])
    return out


def nutzungs_stats(db, klasse=None, tage: int = 14) -> dict:
    """Nutzungsstatistik mit drei Streaming-Abfragen statt Abfragen je Code.

    Sitzungen, Runden und einzelne Aufgaben bleiben getrennte Kennzahlen.
    """
    now = datetime.now(SCHULZEIT)
    woche = (now - timedelta(days=7)).timestamp()
    pro_tag: dict[str, dict] = {}
    total = {"logins": 0, "aufgaben": 0, "ok0": 0, "runden": 0}

    def tag_von(ts: int) -> str:
        return datetime.fromtimestamp(ts, SCHULZEIT).date().isoformat()

    def day(ts: int) -> dict:
        return pro_tag.setdefault(tag_von(ts), {"logins": 0, "aufgaben": 0, "runden": 0})

    def event_query(columns: str, event_types) -> tuple[str, list]:
        types = (event_types,) if isinstance(event_types, str) else tuple(event_types)
        placeholders = ",".join("?" for _ in types)
        sql = (f"SELECT {columns} FROM events e JOIN codes c ON c.id=e.code_id "
               f"WHERE e.type IN ({placeholders}) AND c.revoked=0")
        params: list = list(types)
        if klasse:
            sql += " AND c.klasse=?"
            params.append(klasse)
        return sql, params

    count_sql = "SELECT count(*) FROM codes c WHERE c.revoked=0"
    count_params: list = []
    if klasse:
        count_sql += " AND c.klasse=?"
        count_params.append(klasse)
    codes = db.execute(count_sql, count_params).fetchone()[0]

    last_sessions: dict[int, int] = {}
    sql, params = event_query("e.code_id,e.ts", "session")
    for cid, ts in db.execute(sql, params):
        total["logins"] += 1
        last_sessions[cid] = max(ts, last_sessions.get(cid, ts))
        day(ts)["logins"] += 1
    aktive = sum(ts >= woche for ts in last_sessions.values())

    sql, params = event_query("e.code_id,e.type,e.ts,e.data", ("task", "round"))
    for _cid, event_type, ts, data_json in db.execute(sql, params):
        if event_type == "round":
            total["runden"] += 1
            day(ts)["runden"] += 1
            continue
        total["aufgaben"] += 1
        day(ts)["aufgaben"] += 1
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        if isinstance(d, dict) and (d.get("ok") is True or d.get("ok") == 1) \
                and not num(d.get("hint"), cap=1000):
            total["ok0"] += 1
    tage_liste = []
    for i in range(tage - 1, -1, -1):
        tag = (now - timedelta(days=i)).date().isoformat()
        e = pro_tag.get(tag, {"logins": 0, "aufgaben": 0, "runden": 0})
        tage_liste.append({"datum": tag, "logins": e["logins"], "aufgaben": e["aufgaben"],
                           "runden": e["runden"]})
    return {"codes": codes, "aktive_7d": aktive, "logins": total["logins"],
            "logins_7d": sum(t["logins"] for t in tage_liste[-7:]),
            "aufgaben": total["aufgaben"], "ok0": total["ok0"], "runden": total["runden"],
            "sessions": total["logins"], "code_art": "zugangscodes", "aktivitaet": "sessions",
            "aufgaben_art": "task_events", "pro_tag": tage_liste}


def done_marks(db, code_id: int) -> dict:
    """Häkchen je Übungsset aus dem UserStorage eines Codes: {set_id: {...}} (leer ohne Eintrag)."""
    row = db.execute("SELECT value FROM user_storage WHERE code_id = ? AND key = 'done'",
                     (code_id,)).fetchone()
    if not row:
        return {}
    try:
        done = json.loads(row[0])
    except ValueError:
        return {}
    return done if isinstance(done, dict) else {}


def haeufigste_fehler(fehler, limit=8):
    return sorted(fehler.items(), key=lambda item: (-item[1], item[0]))[:limit]


def fehler_hotspots(db, klasse=None, limit: int = 8) -> list[tuple[str, int]]:
    """Klassenweites Ranking der Fehlertypen über alle task-Events und die Runden der Materialansicht
    (dort gibt es keine einzelnen task-Events): [(typ, anzahl)] absteigend.
    Gesperrte Codes ausgenommen, optional auf eine Klasse eingeschränkt. Gleiche Zählweise wie
    in task_stats/set_overview — auch Fehlversuche, die danach ohne Hilfe gelöst wurden."""
    sql = ("SELECT e.type, e.data FROM events e JOIN codes c ON c.id = e.code_id"
           " WHERE e.type IN ('task','round') AND c.revoked = 0")
    params: list = []
    if klasse:
        sql += " AND c.klasse = ?"
        params.append(klasse)
    fehler: dict[str, int] = {}
    for art, data_json in db.execute(sql, params):
        try:
            d = json.loads(data_json)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if art == "round":
            for e, n in (runden_fehler(d) if d.get("ansicht") else {}).items():
                fehler[e] = fehler.get(e, 0) + n
            continue
        for e in err_codes(d):
            fehler[e] = fehler.get(e, 0) + 1
    return haeufigste_fehler(fehler, limit)


def set_overview(db, webroot, klasse=None) -> list[dict]:
    """Klassenübersicht je Übungsset (Nummer) über alle Codes (optional einer Klasse):
    [{set_id, titel, pflicht, codes, n, ok0, okHint, wrong, ms, fehler: [(typ, anzahl)], erledigt}].
    `codes` = Anzahl Codes mit Aufgaben in diesem Set, `erledigt` = Anzahl Häkchen aus dem
    UserStorage (nur Einzelcodes; bei Klassencodes liegen die Häkchen lokal auf den Geräten)."""
    sql = "SELECT id, klasse, kind FROM codes WHERE revoked = 0"
    params: list = []
    if klasse:
        sql += " AND klasse = ?"
        params.append(klasse)
    manifests: dict = {}
    out: dict = {}

    def index_fuer(kl):
        if kl not in manifests:
            manifests[kl] = manifest_index(load_manifest(webroot, kl))
        return manifests[kl]

    codes = db.execute(sql, params).fetchall()
    rows_by_code = defaultdict(list)
    event_sql = ("SELECT e.code_id,e.ts,e.set_id,e.stunde,e.data FROM codes c "
                 "CROSS JOIN events e ON e.code_id=c.id WHERE c.revoked=0 AND e.type='task'")
    if klasse:
        event_sql += " AND c.klasse=?"
    for cid, ts, set_id, stunde, data in db.execute(event_sql, params):
        rows_by_code[cid].append((ts, set_id, stunde, data))
    for cid, kl, _kind in codes:
        for einsatz, ps in task_stats(rows_by_code.get(cid, ()), index_fuer(kl))["per_einsatz"].items():
            o = out.setdefault((kl, einsatz), {"set_id": ps["set_id"], "titel": ps["titel"], "pflicht": ps["pflicht"],
                                               "klasse": kl, "stunde": einsatz_teile(einsatz)[0],
                                               "datum": ps["datum"], "stundentitel": ps["stundentitel"],
                                               "codes": 0, "n": 0, "ok0": 0, "okHint": 0, "wrong": 0, "ms": 0,
                                               "fehler": {}, "erledigt": 0})
            o["codes"] += 1
            for k in ("n", "ok0", "okHint", "wrong", "ms"):
                o[k] += ps[k]
            for e, c in ps["fehler"].items():
                o["fehler"][e] = o["fehler"].get(e, 0) + c
    # Häkchen aus dem UserStorage (Einzelcodes)
    usql = ("SELECT c.klasse, us.value FROM user_storage us JOIN codes c ON c.id = us.code_id"
            " WHERE us.key = 'done' AND c.kind != 'klasse' AND c.revoked = 0")
    if klasse:
        usql += " AND c.klasse = ?"
    for kl, value in db.execute(usql, params):
        try:
            done = json.loads(value)
        except ValueError:
            continue
        if not isinstance(done, dict):
            continue
        index = index_fuer(kl)
        for einsatz in done_einsaetze(done, index):
            stunde, set_id = einsatz_teile(einsatz)
            meta = index[(stunde, set_id)]
            o = out.setdefault((kl, einsatz), {"set_id": set_id, "titel": meta["titel"], "pflicht": meta["pflicht"],
                                               "klasse": kl, "stunde": stunde,
                                               "datum": meta["datum"], "stundentitel": meta["stundentitel"],
                                               "codes": 0, "n": 0, "ok0": 0, "okHint": 0, "wrong": 0, "ms": 0,
                                               "fehler": {}, "erledigt": 0})
            o["erledigt"] += 1
    for o in out.values():
        o["fehler"] = sorted(o["fehler"].items(), key=lambda x: -x[1])[:5]
        o["event_art"] = "task"
        o["aufgaben_art"] = "task_events"
        o["runden"] = 0
    return sorted(out.values(), key=lambda o: o["titel"])


def round_overview(db, webroot, klasse=None) -> list[dict]:
    """Runden getrennt von einzelnen Task-Events je Einsatz und App-Version."""
    sql = ("SELECT c.id,c.klasse,e.stunde,e.set_id,e.version,e.data FROM events e "
           "JOIN codes c ON c.id=e.code_id WHERE e.type='round' AND c.revoked=0")
    params: list = []
    if klasse:
        sql += " AND c.klasse=?"
        params.append(klasse)
    manifests: dict = {}
    out: dict = {}

    def index_fuer(kl):
        if kl not in manifests:
            manifests[kl] = manifest_index(load_manifest(webroot, kl))
        return manifests[kl]

    for cid, kl, stunde, set_id, version, data_json in db.execute(sql, params):
        if not set_id:
            continue
        try:
            data = json.loads(data_json)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        zahlen = runden_zahlen(data)
        if not zahlen:
            continue
        correct, with_help, total = zahlen
        index = index_fuer(kl)
        meta = index.get((stunde or "", set_id), {})
        sid = meta.get("stunde", stunde or "")
        einsatz = einsatz_key(sid, set_id)
        version = version or ""
        key = (kl, einsatz, version)
        o = out.setdefault(key, {
            "set_id": set_id, "titel": meta.get("titel", set_id),
            "pflicht": meta.get("pflicht", False), "klasse": kl, "stunde": sid,
            "datum": meta.get("datum", ""), "stundentitel": meta.get("stundentitel", ""),
            "version": version, "codes": 0, "_code_ids": set(), "n": 0,
            "ok0": 0, "okHint": 0, "wrong": 0, "ms": 0, "zeit_n": 0,
            "fehler": {}, "erledigt": 0, "runden": 0, "wiederholungen": 0,
            "event_art": "round", "aufgaben_art": "aus_runden",
        })
        o["_code_ids"].add(cid)
        o["n"] += total
        o["ok0"] += correct
        o["okHint"] += with_help
        o["wrong"] += total - correct - with_help
        o["runden"] += 1
        o["wiederholungen"] += num(data.get("repeats"), cap=10000)
        duration = data.get("durationMs")
        if type(duration) in (int, float) and duration > 0:
            o["ms"] += num(duration)
            o["zeit_n"] += total
        for typ in err_codes(data):
            o["fehler"][typ] = o["fehler"].get(typ, 0) + 1
        for typ, count in runden_fehler(data).items():
            o["fehler"][typ] = o["fehler"].get(typ, 0) + count
    groups = []
    for o in out.values():
        o["codes"] = len(o.pop("_code_ids"))
        o["fehler"] = sorted(o["fehler"].items(), key=lambda x: -x[1])[:5]
        groups.append(o)
    return sorted(groups, key=lambda o: (o["titel"], o["version"]))


def school_year_end(today: date | None = None) -> str:
    """31.07. des laufenden Schuljahres (Schuljahreswechsel am 1. August)."""
    today = today or date.today()
    year = today.year if (today.month, today.day) >= (7, 31) else today.year - 1
    return f"{year + 1}-07-31"
