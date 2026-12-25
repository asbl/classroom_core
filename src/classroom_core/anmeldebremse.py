"""Bremse gegen Durchprobieren von Passwörtern und Codes.

Zähler gelten je Zweck und Konto, nie für alles hinter einer Adresse gemeinsam:

- **Bekannte Herkunft:** Von dieser Adresse gelang die Anmeldung in den letzten 30 Tagen. Sie hat einen eigenen,
  großzügigen Zähler. Fehlversuche von fremden Adressen sperren sie nicht aus.
- **Fremde Herkunft:** Alle fremden Adressen teilen sich einen Zähler je Konto (gegen verteiltes Raten), dazu kommt ein
  Zähler je Adresse (gegen das Durchprobieren vieler Konten).

Ein gelungener Beitritt mit einem Auftragscode setzt keinen Zähler zurück, sonst ließe sich die Bremse mit einem
bekannten Code aushebeln. Die Zähler liegen im Arbeitsspeicher, die bekannten Herkünfte als HMAC in der Datenbank:
Dort steht nie eine IP-Adresse. Beide verfallen von selbst.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import math
import sqlite3
import time
from dataclasses import dataclass

from . import security

TABELLE = "anmelde_herkunft"
BEKANNT_TAGE = 30
ALLE = "*"      # irgendein Konto dieses Zwecks


@dataclass(frozen=True)
class Stufe:
    frei: int              # Fehlversuche ohne Wartezeit
    max_warten: int        # Obergrenze der Wartezeit in Sekunden
    abbau: int = 0         # alle so viele Sekunden verfällt ein Fehlversuch, 0 = erst nach `vergessen`
    vergessen: int = 3600


FREMD = Stufe(4, 60)
KONTO_FREMD = Stufe(10, 60)
KONTO_BEKANNT = Stufe(10, 30, abbau=60)
ZWEI_FAKTOR = Stufe(5, 900, vergessen=86400)
VIELE_BEKANNT = Stufe(60, 10, abbau=10)     # eine Schule hinter einer Adresse: viele Tippfehler sind normal
KUERZEL = Stufe(5, 300)


class Bremse:
    """Wachsende Wartezeit (2, 4, 8 … Sekunden) nach Fehlversuchen je Schlüssel."""

    MAX_EINTRAEGE = 5000

    def __init__(self):
        self._eintraege: dict[str, tuple[int, float, float, int]] = {}   # key -> (fehler, frei_ab, zuletzt, vergessen)

    def _stand(self, key: str, stufe: Stufe, now: float) -> tuple[int, float]:
        fehler, frei_ab, zuletzt, _ = self._eintraege.get(key, (0, 0.0, 0.0, 0))
        if now - zuletzt > stufe.vergessen:
            self._eintraege.pop(key, None)
            return 0, 0.0
        if stufe.abbau:
            fehler = max(0, fehler - int((now - zuletzt) // stufe.abbau))
        return fehler, frei_ab

    def wartezeit(self, key: str, now: float | None = None, stufe: Stufe = FREMD) -> int:
        now = now if now is not None else time.time()
        return max(0, math.ceil(self._stand(key, stufe, now)[1] - now))

    def fehlschlag(self, key: str, now: float | None = None, stufe: Stufe = FREMD) -> int:
        now = now if now is not None else time.time()
        fehler = self._stand(key, stufe, now)[0] + 1
        warten = 0 if fehler <= stufe.frei else min(2 ** min(fehler - stufe.frei, 20), stufe.max_warten)
        self._eintraege[key] = (fehler, now + warten, now, stufe.vergessen)
        if len(self._eintraege) > self.MAX_EINTRAEGE:     # Speicher begrenzen: erst Verfallene, dann Älteste
            for k in [k for k, v in self._eintraege.items() if now - v[2] > v[3]]:
                del self._eintraege[k]
            zuviel = len(self._eintraege) - self.MAX_EINTRAEGE
            for k in sorted(self._eintraege, key=lambda k: self._eintraege[k][2])[:max(0, zuviel)]:
                del self._eintraege[k]
        return fehler

    def erfolg(self, key: str) -> None:
        self._eintraege.pop(key, None)

    def abziehen(self, key: str) -> None:
        """Einen vorab gezählten Versuch zurücknehmen, der doch gelungen ist."""
        if key in self._eintraege:
            fehler, _, zuletzt, vergessen = self._eintraege[key]
            self._eintraege[key] = (max(0, fehler - 1), 0.0, zuletzt, vergessen)


# ---------------------------------------------------------------- Bekannte Herkunft

def schema(db: sqlite3.Connection) -> None:
    db.execute(f"CREATE TABLE IF NOT EXISTS {TABELLE} (schluessel TEXT PRIMARY KEY, zuletzt INTEGER NOT NULL) STRICT")


def _netz(ip: str) -> str:
    """IPv6-Geräte wechseln ihre Adresse innerhalb des /64 laufend."""
    try:
        adresse = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if adresse.version == 6:
        if adresse.ipv4_mapped:
            return str(adresse.ipv4_mapped)
        return str(ipaddress.ip_network((adresse, 64), strict=False))
    return str(adresse)


def _schluessel(settings, zweck: str, name: str, ip: str) -> str:
    text = "\x1f".join(("herkunft", zweck, name, ip))
    return hmac.new(settings.code_pepper.encode(), text.encode(), hashlib.sha256).hexdigest()


def _bekannt(app, zweck: str, name: str, ip: str) -> bool:
    return bool(app.state.db.execute(
        f"SELECT 1 FROM {TABELLE} WHERE schluessel=? AND zuletzt>?",
        (_schluessel(app.state.settings, zweck, name, ip), int(time.time()) - BEKANNT_TAGE * 86400)).fetchone())


def _merken(app, zweck: str, name: str, ip: str) -> None:
    jetzt = int(time.time())
    # Höchstens einmal je Stunde schreiben: Eine Klasse tritt mit 30 Geräten gleichzeitig bei.
    app.state.db.execute(
        f"INSERT INTO {TABELLE} VALUES(?,?) ON CONFLICT(schluessel) DO UPDATE SET zuletzt=excluded.zuletzt"
        " WHERE zuletzt<excluded.zuletzt-3600", (_schluessel(app.state.settings, zweck, name, ip), jetzt))


def bereinigen(db: sqlite3.Connection) -> None:
    db.execute(f"DELETE FROM {TABELLE} WHERE zuletzt<=?", (int(time.time()) - BEKANNT_TAGE * 86400,))


# ---------------------------------------------------------------- Ein Anmeldeversuch

class Versuch:
    """Zähler, die für einen Anmeldeversuch gelten.

    Rechnet die Prüfung nebenläufig (bcrypt), wird der Versuch vorher mit `vorab` gezählt und bei Erfolg
    zurückgenommen. Sonst kämen beliebig viele gleichzeitige Anfragen an der Bremse vorbei."""

    def __init__(self, app, zaehler: list[tuple[str, Stufe]], zurueck=(), merken=()):
        if not hasattr(app.state, "anmeldebremse"):
            app.state.anmeldebremse = Bremse()
        self._app, self._bremse = app, app.state.anmeldebremse
        self._zaehler, self._zurueck, self._merken = zaehler, zurueck, merken
        self._vorab = False

    def wartezeit(self) -> int:
        return max((self._bremse.wartezeit(key, stufe=stufe) for key, stufe in self._zaehler), default=0)

    def fehlschlag(self) -> int:
        return max(self._bremse.fehlschlag(key, stufe=stufe) for key, stufe in self._zaehler)

    def vorab(self) -> int:
        self._vorab = True
        return self.fehlschlag()

    def erfolg(self) -> None:
        for key, _ in self._zaehler:
            if key in self._zurueck:
                self._bremse.erfolg(key)
            elif self._vorab:
                self._bremse.abziehen(key)
        for herkunft in self._merken:
            _merken(self._app, *herkunft)


def konto(app, request, zweck: str, name: str, *, lehrkraft: bool = True) -> Versuch:
    """Anmeldung mit Passwort. Eine Lehrkraft macht die Adresse auch für den Beitritt der Klasse bekannt."""
    ip = _netz(security.client_key(request))
    merken = [(zweck, name, ip)]
    if lehrkraft:
        merken += [(zweck, ALLE, ip), ("beitritt", ALLE, ip)]
    if _bekannt(app, zweck, name, ip):
        eigen = f"konto|{zweck}|{name}|{ip}"
        return Versuch(app, [(eigen, KONTO_BEKANNT)], [eigen], merken)
    eigen = f"konto|{zweck}|{name}|fremd"
    adresse = VIELE_BEKANNT if _bekannt(app, zweck, ALLE, ip) else FREMD
    return Versuch(app, [(eigen, KONTO_FREMD), (f"adresse|{zweck}|{ip}", adresse)], [eigen], merken)


def zwei_faktor(app, request, zweck: str, name: str) -> Versuch:
    """Zweiter Faktor. Der Zähler überdauert neue Anmeldungen mit dem Passwort."""
    ip = _netz(security.client_key(request))
    key = f"2fa|{zweck}|{name}|{ip if _bekannt(app, zweck, name, ip) else 'fremd'}"
    return Versuch(app, [(key, ZWEI_FAKTOR)], [key])


def beitritt(app, request) -> Versuch:
    """Codes von Lernenden. Erfolg macht die Adresse bekannt, setzt aber nichts zurück."""
    ip = _netz(security.client_key(request))
    stufe = VIELE_BEKANNT if _bekannt(app, "beitritt", ALLE, ip) else FREMD
    return Versuch(app, [(f"beitritt|{ip}", stufe)], merken=[("beitritt", ALLE, ip)])


def kuerzel(app, auftrag: int, name: str) -> Versuch:
    """Rückkehrcode zu einem vergebenen Kürzel."""
    key = f"kuerzel|{auftrag}|{name}"
    return Versuch(app, [(key, KUERZEL)], [key])
