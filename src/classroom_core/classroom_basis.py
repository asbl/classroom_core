from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from fastapi import Request
from . import codes
from .config import Settings
from .stats import school_year_end


LOG = logging.getLogger("online-material.classroom")

_IMAGE_COMMIT = re.compile(r"^(?:online-material|classroom):([0-9a-f]{7,40})$")


def asset_version() -> str:
    """Commit des laufenden Images als Cache-Buster für statische Assets (CSS/JS):
    nach jedem Deploy lädt der Browser die Assets garantiert frisch (?v=<sha>)."""
    m = _IMAGE_COMMIT.match(os.environ.get("OM_IMAGE", ""))
    return m.group(1) if m else "dev"

SECURITY_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}

JOIN_CODE_LEN = 6                       # GeoGebra-artig: kurzer Beitrittscode
MAX_TITEL = 120
MAX_POSITIONEN = 50
MAX_PSEUDONYM = 32
MAX_EXPIRES_DAYS = 400
DEFAULT_EXPIRES_DAYS = 30
STATUS_WERTE = {"offen", "in_arbeit", "erledigt"}
ZAEHLER_KEYS = {"bearbeitet", "geloest", "selbst", "falsch"}
MAX_ZAEHLER = 100000
PSEUDONYM_RE = re.compile(r"^[\w \-.,:!?()\[\]]+$", re.UNICODE)
KLASSE_RE = re.compile(r"klasse-\d{2}")


class ClassroomError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def position_url(pos: dict) -> str:
    """Klassenpfad für Player und Auftrag, ohne die Zuordnungen des Quellmanifests."""
    from urllib.parse import parse_qsl, urlencode, urlsplit

    from .catalog.schema_v1 import test_pfad
    u = pos["url"].lstrip("/")
    if not u.startswith(pos["klasse"] + "/"):
        u = f"{pos['klasse']}/{u}"
    url = urlsplit("/" + u)
    params = [(key, value) for key, value in parse_qsl(url.query, keep_blank_values=True)
              if key not in {"set", "stunde"}]
    test = test_pfad(url.path)
    if test:       # Classroom zeigt den Test selbst an; die JSON-Datei enthält Lösungen
        url = url._replace(path=f"/classroom/test/{test[0]}/{test[1]}")
    return url._replace(query=urlencode(params)).geturl()


def position_href(pos: dict, href: str) -> bool:
    """Prüft eine relative Player-Adresse inklusive Query gegen eine Auftragsposition.

    ``embed=1`` wird vom Classroom-Frame ergänzt und ist deshalb ausdrücklich erlaubt.
    Alle anderen Parameter, ihre Werte und ihre Anzahl müssen zur Position passen.
    """
    from urllib.parse import parse_qsl, urlsplit

    try:
        erwartet = urlsplit(position_url(pos))
        tatsaechlich = urlsplit(href)
        soll = parse_qsl(erwartet.query, keep_blank_values=True)
        ist = parse_qsl(tatsaechlich.query, keep_blank_values=True)
    except (TypeError, ValueError, KeyError):
        return False
    if ([value for key, value in soll if key == "embed"] not in ([], ["1"])
            or [value for key, value in ist if key == "embed"] not in ([], ["1"])):
        return False
    soll = [(key, value) for key, value in soll if key != "embed"]
    ist = [(key, value) for key, value in ist if key != "embed"]
    return (not tatsaechlich.scheme and not tatsaechlich.netloc and not tatsaechlich.fragment
            and tatsaechlich.path == erwartet.path and sorted(ist) == sorted(soll))


# ---------------------------------------------------------------- Beitrittscode

def generate_join_code() -> str:
    return "".join(secrets.choice(codes.CROCKFORD) for _ in range(JOIN_CODE_LEN))


def normalize_join_code(code: str) -> str:
    return re.sub(r"[\s\-]", "", (code or "")).upper()


def is_valid_join_code(code: str) -> bool:
    c = normalize_join_code(code)
    return len(c) == JOIN_CODE_LEN and all(ch in codes.CROCKFORD for ch in c)


def hash_join_code(code: str, pepper: str) -> str:
    return hashlib.sha256((normalize_join_code(code) + "\x1f" + pepper).encode()).hexdigest()


# ---------------------------------------------------------------- Token

def _mac_key(settings: Settings) -> bytes:
    seed = settings.lti_state_key or settings.code_pepper.encode()
    return hashlib.sha256(b"cr-token\x1f" + seed).digest()


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode() + b"=" * (-len(text) % 4))


def make_token(settings: Settings, auftrag_id: int, pseudonym: str, expires_ts: int, quelle: str = "code") -> str:
    payload = json.dumps({"a": auftrag_id, "p": pseudonym, "e": expires_ts, "q": quelle},
                         ensure_ascii=False, separators=(",", ":")).encode()
    sig = hmac.new(_mac_key(settings), payload, hashlib.sha256).digest()
    return f"cr.{_b64e(payload)}.{_b64e(sig)}"


def verify_token(settings: Settings, token: str, now: int | None = None) -> dict | None:
    """Ticket prüfen (Signatur, Quelle und Ablauf); liefert {a, p, e, q} oder None."""
    parts = (token or "").split(".")
    if len(parts) != 3 or parts[0] != "cr":
        return None
    try:
        payload = _b64d(parts[1])
        sig = _b64d(parts[2])
    except (ValueError, TypeError):
        return None
    if not hmac.compare_digest(hmac.new(_mac_key(settings), payload, hashlib.sha256).digest(), sig):
        return None
    try:
        data = json.loads(payload)
        a, p, e = int(data["a"]), str(data["p"]), int(data["e"])
    except (ValueError, KeyError, TypeError):
        return None
    if e < (now if now is not None else int(time.time())):
        return None
    if data.get('q') not in ('code', 'lti', 'gruppe'):
        return None
    return {"a": a, "p": p, "e": e, "q": data['q']}


def rueckkehrcode(settings: Settings, auftrag_id: int, pseudonym: str) -> str:
    """Kurzer Code, mit dem nur die Person selbst ein vergebenes Kürzel auf einem anderen Gerät öffnet.

    Er wird berechnet und nicht gespeichert; so gibt es ihn auch für Teilnahmen aus der Zeit davor."""
    text = "\x1f".join(("rueckkehr", str(auftrag_id), pseudonym)).encode()
    zahl = int.from_bytes(hmac.new(_mac_key(settings), text, hashlib.sha256).digest()[:8], "big")
    return "".join(codes.CROCKFORD[zahl >> (5 * i) & 31] for i in range(4))


def rueckkehrcode_ok(settings: Settings, auftrag_id: int, pseudonym: str, eingabe: str) -> bool:
    eingabe = normalize_join_code(eingabe).translate(str.maketrans("OIL", "011"))
    return hmac.compare_digest(eingabe.encode(), rueckkehrcode(settings, auftrag_id, pseudonym).encode())


def token_ablauf(settings: Settings, auftrag_expires: str) -> int:
    """Ablauf des Tickets: Ende des Löschdatums des Auftrags (Sekunden)."""
    d = date.fromisoformat(auftrag_expires)
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()) + 86399


def _token_aus_request(request: Request, settings: Settings) -> dict:
    auth = request.headers.get("Authorization") or ""
    token = auth[7:] if auth.startswith("Bearer ") else (request.headers.get("X-CR-Token") or "")
    data = verify_token(settings, token)
    if not data:
        raise ClassroomError(401, "beitritts-token fehlt oder ist ungültig")
    return data


# ---------------------------------------------------------------- Aufträge

def lti_ref_fuer(issuer: str, deployment_id: str, context_id: str, positionen: list[dict]) -> str:
    """Eindeutiger Schlüssel eines Deep-Linking-Auftrags: Plattform, Einsatz, Kurs und
    die gewählten Positionen. Damit legt der erste Launch genau einen Auftrag an."""
    material = json.dumps([p.get("set") or p.get("url") for p in positionen], ensure_ascii=False)
    return hashlib.sha256("\x1f".join(["lti-ref", issuer, deployment_id, context_id or "",
                                       material]).encode()).hexdigest()


def lti_system_lehrer(db: sqlite3.Connection, issuer: str, deployment_id: str) -> int:
    """System-Konto je Moodle-Einsatz (iss|deployment) für Deep-Linking-Aufträge, die
    ohne Classroom-Login entstehen. bcrypt gegen '!' schlägt immer fehl — nie einloggbar."""
    username = "lti:" + hashlib.sha256(f"{issuer}\x1f{deployment_id}".encode()).hexdigest()[:16]
    with db:
        row = db.execute("SELECT id FROM classroom_lehrer WHERE username = ?", (username,)).fetchone()
        if row:
            return row[0]
        cur = db.execute("INSERT INTO classroom_lehrer(username, passwort_hash, rolle, created, aktiv)"
                         " VALUES (?,?, 'lti', ?, 1)",
                         (username, "!", datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return cur.lastrowid


def create_auftrag(db: sqlite3.Connection, settings: Settings, *, lehrer_id: int, titel: str, modus: str,
                   positionen: list[dict], expires: str, gruppe_id: int | None = None, ausgabe: dict | None = None,
                   lti_ref: str | None = None, lti_iss: str | None = None, lti_deployment: str | None = None,
                   lti_context: str | None = None, lti_memberships_url: str | None = None) -> tuple[dict, str]:
    """Legt einen Auftrag an; gibt (Auftrag, Klartext-Beitrittscode) zurück — der Code wird
    nur einmalig zurückgegeben und nur als Hash gespeichert."""
    code = generate_join_code()
    for _ in range(100):
        try:
            with db:
                if gruppe_id is not None and (modus != "code" or not db.execute(
                        "SELECT 1 FROM classroom_gruppen WHERE id=? AND lehrer_id=?", (gruppe_id, lehrer_id)).fetchone()):
                    raise ClassroomError(400, "Für Lerngruppen bitte eine eigene Gruppe und Zugang mit Code wählen.")
                cur = db.execute(
                    "INSERT INTO classroom_auftraege(lehrer_id, code_hash, titel, modus, positionen, expires, created,"
                    " lti_ref, lti_iss, lti_deployment, lti_context, lti_memberships_url)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (lehrer_id, hash_join_code(code, settings.code_pepper), titel, modus,
                     json.dumps(positionen, ensure_ascii=False), expires,
                     datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     lti_ref, lti_iss, lti_deployment, lti_context, lti_memberships_url))
                if gruppe_id is not None:
                    if db.execute("SELECT 1 FROM classroom_archiv WHERE gruppe=?", (gruppe_id,)).fetchone():
                        raise ClassroomError(409, "Gruppe ist archiviert.")
                    db.execute("INSERT INTO classroom_gruppenauftraege(auftrag,gruppe) VALUES (?,?)", (cur.lastrowid, gruppe_id))
                    if ausgabe:
                        ziel = ausgabe["ziel"]
                        if ziel is not None and (not ziel or not set(ziel) <= {r[0] for r in db.execute(
                                "SELECT id FROM classroom_mitglieder WHERE gruppe=?", (gruppe_id,))}):
                            raise ClassroomError(400, "Teilgruppe prüfen.")
                        db.execute("INSERT INTO classroom_ausgaben VALUES(?,?,?,?,?,?)",
                                   (cur.lastrowid, ziel is not None, ausgabe["portal"], ausgabe["faellig"],
                                    ausgabe["aufgabe"], ausgabe.get("niveau", "")))
                        if ausgabe.get("datei"):
                            db.execute("INSERT INTO classroom_dateiaufgaben VALUES(?)", (cur.lastrowid,))
                        for mid in set(ziel or ()):
                            db.execute("INSERT INTO classroom_zielgruppe VALUES(?,?)", (cur.lastrowid, mid))
                        if "lernstand5" in ausgabe:
                            from .lernstand5 import verknuepfen
                            verknuepfen(db, cur.lastrowid, ziel, ausgabe["lernstand5"],
                                       ausgabe.get("vorgang"), ausgabe.get("bereiche"), len(positionen),
                                       aufbewahren=ausgabe.get("aufbewahren") is True,
                                       tageswerte=ausgabe.get("tageswerte") is True)
            break
        except sqlite3.IntegrityError:
            if lti_ref:
                raise
            code = generate_join_code()
    else:
        raise ClassroomError(500, "code-kollision")
    return get_auftrag(db, cur.lastrowid), code


def get_auftrag(db: sqlite3.Connection, auftrag_id: int) -> dict | None:
    row = db.execute("SELECT id, code_hash, titel, modus, positionen, expires, created,"
                     " lti_ref, lti_iss, lti_deployment, lti_context, lti_memberships_url"
                     " FROM classroom_auftraege WHERE id = ?", (auftrag_id,)).fetchone()
    return _auftrag_row(row) if row else None


def get_auftrag_by_code(db: sqlite3.Connection, settings: Settings, code: str) -> dict | None:
    if not is_valid_join_code(code):
        return None
    row = db.execute("SELECT id, code_hash, titel, modus, positionen, expires, created,"
                     " lti_ref, lti_iss, lti_deployment, lti_context, lti_memberships_url"
                     " FROM classroom_auftraege WHERE code_hash = ?",
                     (hash_join_code(code, settings.code_pepper),)).fetchone()
    return _auftrag_row(row) if row else None


def get_auftrag_by_lti_ref(db: sqlite3.Connection, lti_ref: str) -> dict | None:
    row = db.execute("SELECT id, code_hash, titel, modus, positionen, expires, created,"
                     " lti_ref, lti_iss, lti_deployment, lti_context, lti_memberships_url"
                     " FROM classroom_auftraege WHERE lti_ref = ?", (lti_ref,)).fetchone()
    return _auftrag_row(row) if row else None


def setze_lti_kontext(db: sqlite3.Connection, auftrag_id: int, *, context: str | None,
                     memberships_url: str | None) -> None:
    """Kurs-Kontext und NRPS-Endpunkt am Deep-Linking-Auftrag aktualisieren (nur URLs/IDs)."""
    with db:
        db.execute("UPDATE classroom_auftraege SET lti_context = COALESCE(?, lti_context),"
                   " lti_memberships_url = COALESCE(?, lti_memberships_url) WHERE id = ?",
                   (context, memberships_url, auftrag_id))


def list_auftraege(db: sqlite3.Connection, lehrer_id: int) -> list[dict]:
    rows = db.execute(
        "SELECT a.id, a.titel, a.modus, a.positionen, a.expires, a.created,"
        " (SELECT COUNT(*) FROM classroom_pseudonyme p WHERE p.auftrag_id = a.id) AS teilnehmer"
        " FROM classroom_auftraege a WHERE a.lehrer_id=? ORDER BY a.id DESC", (lehrer_id,)).fetchall()
    return [{"id": r[0], "titel": r[1], "modus": r[2],
             "positionen": json.loads(r[3]), "expires": r[4], "created": r[5],
             "teilnehmer": r[6]} for r in rows]


def _auftrag_row(row) -> dict:
    return {"id": row[0], "titel": row[2], "modus": row[3],
            "positionen": json.loads(row[4]), "expires": row[5], "created": row[6],
            "lti_ref": row[7], "lti_iss": row[8], "lti_deployment": row[9],
            "lti_context": row[10], "lti_memberships_url": row[11]}


def delete_auftrag(db: sqlite3.Connection, auftrag_id: int) -> bool:
    # ON DELETE CASCADE (foreign_keys=ON in db.connect) löscht Pseudonyme + Fortschritt.
    with db:
        db.execute("DELETE FROM kompetenztest_attempts WHERE owner LIKE ?", (f"cr:{auftrag_id}:%",))
        cur = db.execute("DELETE FROM classroom_auftraege WHERE id = ?", (auftrag_id,))
    return cur.rowcount > 0


def rotate_code(db: sqlite3.Connection, settings: Settings, auftrag_id: int) -> str:
    code = generate_join_code()
    for _ in range(100):
        try:
            with db:
                db.execute("UPDATE classroom_auftraege SET code_hash = ? WHERE id = ?",
                           (hash_join_code(code, settings.code_pepper), auftrag_id))
            return code
        except sqlite3.IntegrityError:
            code = generate_join_code()
    raise ClassroomError(500, "code-kollision")


# ---------------------------------------------------------------- Pseudonyme + Fortschritt

def upsert_pseudonym(db: sqlite3.Connection, auftrag_id: int, pseudonym: str, quelle: str) -> int:
    with db:
        row = db.execute("SELECT id FROM classroom_pseudonyme WHERE auftrag_id = ? AND pseudonym = ? AND quelle = ?",
                         (auftrag_id, pseudonym, quelle)).fetchone()
        if row:
            return row[0]
        cur = db.execute("INSERT INTO classroom_pseudonyme(auftrag_id, pseudonym, quelle, created)"
                         " VALUES (?,?,?,?)",
                         (auftrag_id, pseudonym, quelle,
                          datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return cur.lastrowid


def get_pseudonym_id(db: sqlite3.Connection, auftrag_id: int, pseudonym: str, quelle: str = "code") -> int | None:
    if quelle == "gruppe":
        from .gruppen import BERECHTIGT
        row = db.execute("""SELECT p.id FROM classroom_pseudonyme p
            JOIN classroom_gruppenauftraege g ON g.auftrag=p.auftrag_id
            JOIN classroom_mitglieder m ON m.gruppe=g.gruppe AND m.kuerzel=p.pseudonym
            WHERE g.auftrag=? AND p.quelle='gruppe' AND m.ticket IS NOT NULL AND ((m.ticket || g.sitzung)=? OR EXISTS (
                SELECT 1 FROM classroom_portal s JOIN classroom_ausgaben x ON x.auftrag=g.auftrag
                WHERE s.mitglied=m.id AND s.bis>unixepoch() AND x.portal=1
                AND ('portal.' || s.digest || g.sitzung)=?)) AND """ + BERECHTIGT,
                         (auftrag_id, pseudonym, pseudonym)).fetchone()
    else:
        row = db.execute("SELECT id FROM classroom_pseudonyme WHERE auftrag_id = ? AND pseudonym = ? AND quelle = ?",
                         (auftrag_id, pseudonym, quelle)).fetchone()
    return row[0] if row else None


def put_fortschritt(db: sqlite3.Connection, pseudonym_id: int, pos: int,
                    status: str, zaehler: dict, runde=None, feedback=None) -> None:
    jetzt = datetime.now(timezone.utc).isoformat(timespec="seconds")
    daten = json.dumps(zaehler, ensure_ascii=False)
    with db:
        if feedback is not None:
            db.execute("INSERT INTO classroom_feedback(pseudonym_id,pos,wert,kommentar,grund) VALUES (?,?,?,?,?) ON CONFLICT(pseudonym_id,pos) "
                       "DO UPDATE SET wert=excluded.wert, kommentar=excluded.kommentar, grund=excluded.grund",
                       (pseudonym_id, pos, feedback['wert'], feedback.get('text', '').strip(),
                        feedback.get('grund') or ''))
            db.execute("INSERT OR IGNORE INTO classroom_fortschritt VALUES (?,?, 'offen', '{}', ?)",
                       (pseudonym_id, pos, jetzt))
            return
        if 'bearbeitet' in zaehler:
            saved = db.execute("INSERT INTO classroom_runden(pseudonym_id,pos,runde,erstellt,daten) "
                               "VALUES (?,?,?,?,?) ON CONFLICT(pseudonym_id,pos,runde) DO NOTHING",
                               (pseudonym_id, pos, runde, jetzt, daten))
            if not saved.rowcount:
                return
        db.execute("INSERT INTO classroom_fortschritt(pseudonym_id,pos,status,zaehler,updated) VALUES (?,?,?,?,?) "
                   "ON CONFLICT(pseudonym_id,pos) DO UPDATE SET status=excluded.status, "
                   "zaehler=CASE WHEN excluded.zaehler='{}' THEN classroom_fortschritt.zaehler "
                   "ELSE excluded.zaehler END, updated=excluded.updated",
                   (pseudonym_id, pos, status, daten, jetzt))


def get_fortschritt(db: sqlite3.Connection, pseudonym_id: int) -> list[dict]:
    rows = db.execute("SELECT pos,status,zaehler,updated,wert,grund FROM classroom_fortschritt "
                      "LEFT JOIN classroom_feedback USING(pseudonym_id,pos) WHERE pseudonym_id=? ORDER BY pos",
                      (pseudonym_id,))
    return [{"pos": pos, "status": status, "zaehler": json.loads(daten), "updated": zeit,
             **({"feedback": wert} if wert else {}), **({"grund": grund} if grund else {})}
            for pos, status, daten, zeit, wert, grund in rows]


def fortschrittsmatrix(db: sqlite3.Connection, auftrag_id: int, n_pos: int) -> list[dict]:
    """Zeilen: Pseudonyme (nur Pseudonym + Quelle, keine Namen), Spalten: Positionen."""
    rows = db.execute(
        "SELECT p.id, p.pseudonym, p.quelle, p.created FROM classroom_pseudonyme p"
        " WHERE p.auftrag_id = ? ORDER BY p.id", (auftrag_id,)).fetchall()
    fort = {r[0]: r for r in db.execute(
        "SELECT f.pseudonym_id, f.pos, f.status, f.zaehler FROM classroom_fortschritt f"
        " JOIN classroom_pseudonyme p ON p.id = f.pseudonym_id WHERE p.auftrag_id = ?",
        (auftrag_id,)).fetchall()}
    # pro pseudonym_id: {pos: (status, zaehler)}
    je_pseudo: dict[int, dict[int, tuple[str, dict]]] = {}
    for pid, pos, status, zaehler in fort.values():
        je_pseudo.setdefault(pid, {})[pos] = (status, json.loads(zaehler))
    out = []
    for pid, pseudonym, quelle, created in rows:
        zellen = []
        for pos in range(n_pos):
            s = je_pseudo.get(pid, {}).get(pos)
            zellen.append({"status": s[0], "zaehler": s[1]} if s else {"status": "offen", "zaehler": {}})
        out.append({"pseudonym": pseudonym, "quelle": quelle, "created": created, "zellen": zellen})
    return out


def expires_aus_tagen(tage: str | int | None) -> str:
    try:
        tage = int(tage) if tage not in (None, "") else DEFAULT_EXPIRES_DAYS
    except (ValueError, TypeError):
        tage = DEFAULT_EXPIRES_DAYS
    tage = max(1, min(tage, MAX_EXPIRES_DAYS))
    ende = min(date.today() + timedelta(days=tage), date.fromisoformat(school_year_end()))
    return ende.isoformat()
