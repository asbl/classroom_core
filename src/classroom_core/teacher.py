"""Lehrkraft-Dashboard (/lehrkraft) — Login per Bcrypt-Passwort, Session-Cookie.

Übersicht je Code (Label „ABCD-****“): Aufgaben gesamt, ohne Hilfe richtig, mit Hilfe richtig,
falsch, Wiederholungen danach, Zeit (ms), aktiv vor/nach due (aus dem Manifest im Webroot),
Logins (session-Events) je Code. Klassenweit: Nutzungsstatistik (Logins gesamt/7 Tage, aktive
Codes, Aufgaben, ok0-Quote, Aktivität je Tag), häufigste Fehlertypen.
Detail je Code (anzeigen, Ablauf ändern, entfernen = sperren + Daten sofort löschen),
Export als CSV (Semikolon, deutsch) und JSON. Kein Klartext-Code, keine Namen.
"""

from __future__ import annotations

import asyncio
import csv
import hmac
import html
import logging
import io
import json
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import bcrypt
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import codes, security, totp
from .config import Settings
from .stats import klassen_name, code_rows, done_einsaetze, done_marks, err_codes, fehler_hotspots, load_manifest, lokalzeit, manifest_index, nutzungs_stats, set_overview, task_stats

SESSION_COOKIE = "om_session"
SESSION_HOURS = 8
PENDING_COOKIE = "om_2fa"         # Passwort ok, Zwei-Faktor-Code steht noch aus
PENDING_MINUTES = 5
PENDING_VERSUCHE = 5
LOG = logging.getLogger("online-material.lehrkraft")


def _sessions(app) -> dict:
    if not hasattr(app.state, "sessions"):
        app.state.sessions = {}
    return app.state.sessions


def _state(app, name: str, factory):
    if not hasattr(app.state, name):
        setattr(app.state, name, factory())
    return getattr(app.state, name)


def _bremse(app) -> totp.Bremse:
    return _state(app, "login_bremse", totp.Bremse)


def _client_key(request: Request) -> str:
    # X-Real-IP nur bei explizit vertrauenswürdigem Proxy (OM_TRUST_PROXY=1) — siehe security.py.
    return security.client_key(request)


async def _password_ok(app, password: str) -> bool:
    # bcrypt rechnet ~0,25 s: im Thread, damit der Event-Loop (alle anderen Anfragen) weiterläuft.
    return await asyncio.to_thread(_login_ok, app, password)


def _totp_ok(app, secret: str, code) -> bool:
    """Code prüfen; derselbe Zeitschritt gilt nur einmal (Replay-Schutz)."""
    counter = totp.match(secret, code)
    if counter is None or counter <= _state(app, "totp_last", lambda: -1):
        return False
    app.state.totp_last = counter
    return True


def _login_ok(app, password: str) -> bool:
    settings: Settings = app.state.settings
    try:
        return bcrypt.checkpw(password.encode(), settings.teacher_password_hash.encode())
    except ValueError:
        return False


def _current_session(request: Request, app) -> bool:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return False
    exp = _sessions(app).get(token)
    if not exp:
        return False
    if exp < datetime.now(timezone.utc):
        _sessions(app).pop(token, None)
        return False
    return True


CSS = """
/* Ruhiges, typografiegetriebenes Layout: Linien statt Karten, keine Schatten,
   keine Farbflaechen. Einzige Akzentfarbe ist der Text selbst. */
:root {
  --ink: #17191d;
  --muted: #6b7078;
  --line: #e3e4e7;
  --line-stark: #c9cbd0;
  --fehler: #a1140f;
  --bg: #ffffff;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font: 16px/1.6 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  -webkit-text-size-adjust: 100%;
}
a { color: inherit; text-decoration: underline; text-underline-offset: .15em; }
a:hover { text-decoration-thickness: 2px; }
:focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; }

.top {
  display: flex; flex-wrap: wrap; gap: .5rem 1.5rem; align-items: baseline;
  max-width: 74rem; margin: 0 auto; padding: 1.4rem 1.5rem .9rem;
  border-bottom: 1px solid var(--line);
}
.brand { font-weight: 600; text-decoration: none; letter-spacing: -.01em; }
.brand span { color: var(--muted); font-weight: 400; }
nav { margin-left: auto; display: flex; flex-wrap: wrap; gap: 1.1rem; font-size: .93rem; }
nav a { text-decoration: none; color: var(--muted); padding-bottom: .15rem; }
nav .logout-form { display: inline; margin: 0; }
nav .logout-form button { background: none; border: 0; padding: 0; font: inherit;
  color: var(--muted); cursor: pointer; text-decoration: none; }
nav .logout-form button:hover { color: var(--ink); text-decoration: underline; }
nav a:hover { color: var(--ink); text-decoration: underline; }
nav a[aria-current="page"] { color: var(--ink); font-weight: 600; box-shadow: inset 0 -.12em 0 var(--ink); }

.wrap { max-width: 74rem; margin: 0 auto; padding: 2rem 1.5rem 4rem; }
h1 { margin: 0 0 .4rem; font-size: 1.5rem; font-weight: 600; letter-spacing: -.01em; }
h2 { margin: 2.2rem 0 .5rem; font-size: 1.05rem; font-weight: 600; }
.lead { margin: 0 0 1.6rem; color: var(--muted); max-width: 48rem; }
.muted { color: var(--muted); }
.fehler { color: var(--fehler); font-weight: 600; margin: .8rem 0; }

.zahlen { margin: 0 0 1.4rem; color: var(--muted); font-size: .95rem; }
.zahlen b { color: var(--ink); font-weight: 600; font-variant-numeric: tabular-nums; }
.zahlen .t { padding: 0 .45rem; }
.zahlen a.t { color: var(--ink); }
.zahlen a.t[aria-current] { text-decoration-thickness: 2px; font-weight: 600; }
button.klein { padding: .25rem .6rem; font-size: .85rem; }
td form { margin: 0; }
optgroup { font-style: normal; color: var(--muted); }

.filter { display: flex; flex-wrap: wrap; gap: .4rem 1.1rem; margin: 0 0 .6rem; font-size: .93rem; }
.filter a { color: var(--muted); text-decoration: none; }
.filter a:hover { color: var(--ink); text-decoration: underline; }
.filter a[aria-current="true"] { color: var(--ink); font-weight: 600; text-decoration: underline; text-underline-offset: .2em; }

table { width: 100%; border-collapse: collapse; font-size: .93rem; font-variant-numeric: tabular-nums; }
caption { text-align: left; color: var(--muted); font-size: .85rem; padding: .2rem 0 .5rem; }
th {
  text-align: left; font-weight: 600; font-size: .8rem; color: var(--muted);
  padding: .4rem .8rem .4rem 0; border-bottom: 1px solid var(--line-stark); white-space: nowrap;
}
td { padding: .5rem .8rem .5rem 0; border-bottom: 1px solid var(--line); vertical-align: top; }
tbody tr:hover td { background: #fafafa; }
th:last-child, td:last-child { padding-right: 0; }
.tablewrap { overflow-x: auto; }

.grosscode { font-size: 1.6rem; margin: .6rem 0 1rem; }
.codezeigen summary { cursor: pointer; margin-bottom: .4rem; }
.code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; letter-spacing: .04em; }
.typ { color: var(--muted); font-size: .85rem; }
.balken { white-space: nowrap; letter-spacing: .08em; }
.hinweis { color: var(--muted); font-size: .85rem; margin: .5rem 0 0; }

form { margin: 0; }
form p { margin: 0 0 1rem; }
label { display: block; margin: 0 0 1.1rem; }
label > span, .label {
  display: block; font-size: .85rem; color: var(--muted); margin-bottom: .3rem;
}
input, select {
  font: inherit; width: 100%; max-width: 24rem; padding: .5rem .6rem;
  color: var(--ink); background: #fff; border: 1px solid var(--line-stark); border-radius: 2px;
}
input:focus, select:focus { border-color: var(--ink); }
button {
  font: inherit; font-weight: 600; padding: .55rem 1.2rem;
  color: #fff; background: var(--ink); border: 1px solid var(--ink);
  border-radius: 2px; cursor: pointer;
}
button:hover { background: #000; }
button.gefahr { background: #fff; color: var(--fehler); border-color: var(--fehler); }
button.gefahr:hover { background: var(--fehler); color: #fff; }
.row { display: flex; flex-wrap: wrap; gap: 0 1.5rem; }
.row > label { flex: 1 1 12rem; }
.radio { display: flex; flex-direction: column; gap: .55rem; margin: 0 0 1.4rem; }
.radio label {
  display: grid; grid-template-columns: auto 1fr; gap: 0 .55rem;
  align-items: start; margin: 0; cursor: pointer;
}
.radio input { width: auto; max-width: none; margin: .35rem 0 0; }
.radio .wahl { display: block; font-size: 1rem; color: var(--ink); margin: 0; }
.radio .wahl small { display: block; color: var(--muted); font-size: .85rem; }

.login { max-width: 20rem; margin: 3rem auto 0; }
.schritte { padding-left: 1.2rem; max-width: 40rem; }
.schritte > li { margin: 0 0 1.6rem; padding-left: .3rem; }
.qr { margin: .8rem 0 .4rem; }
.qr svg { display: block; border: 1px solid var(--line); }
.geheim { color: var(--ink); white-space: nowrap; }
.login h1 { margin-bottom: 1.4rem; }

.preview { display: block; width: 100%; height: 36rem; border: 1px solid var(--line-stark); border-radius: 2px; }
.leer { color: var(--muted); margin: 1.2rem 0; }
.leer p { margin: .3rem 0 1rem; }

/* Zusatzinfos erst auf Klick: die Seiten bleiben kurz, die Daten bleiben erreichbar. */
details.kompakt { margin: .8rem 0 1.3rem; }
details.kompakt > summary {
  cursor: pointer; color: var(--muted); font-size: .93rem;
  padding: .35rem 0; list-style: none;
}
details.kompakt > summary::-webkit-details-marker { display: none; }
details.kompakt > summary::before { content: "▸ "; }
details.kompakt[open] > summary::before { content: "▾ "; }
details.kompakt > summary:hover { color: var(--ink); }
details.kompakt[open] > summary { border-bottom: 1px solid var(--line); margin-bottom: .6rem; }

/* Selten gebrauchte Nav-Punkte hinter „Mehr“, damit die Kopfzeile atmet. */
nav details.mehr { position: relative; }
.mehr > summary { cursor: pointer; list-style: none; color: var(--muted); }
.mehr > summary::-webkit-details-marker { display: none; }
.mehr > summary::after { content: " ▾"; }
.mehr[open] > summary, .mehr > summary:hover { color: var(--ink); }
.mehr-inhalt {
  position: absolute; right: 0; top: 100%; z-index: 10;
  display: grid; gap: .45rem; min-width: 9rem;
  padding: .6rem .9rem; background: var(--bg); border: 1px solid var(--line-stark);
}
.mehr-inhalt a { color: var(--muted); text-decoration: none; }
.mehr-inhalt a:hover { color: var(--ink); text-decoration: underline; }

@media (max-width: 40rem) {
  .wrap { padding: 1.4rem 1.1rem 3rem; }
  .top { padding: 1rem 1.1rem .8rem; }
  nav { gap: .8rem; }
  .preview { height: 26rem; }
}
@media print {
  .top, nav, .filter, .noprint { display: none; }
  .wrap { padding: 0; max-width: none; }
  td, th { border-color: #bbb; }
  .code { font-size: 1.2rem; }
}
/* Classroom (Phase 7) */
.code-anzeige { font-size: 1.6rem; background: var(--panel); border: 1px solid var(--linie);
  border-radius: .5rem; padding: .6rem 1rem; display: inline-block; }
.code-anzeige code { font-size: 1.6rem; letter-spacing: .12em; }
form.inline { display: inline-block; margin-right: 1rem; }
.matrix td, .matrix th { min-width: 6rem; text-align: left; }
.matrix td.st-erledigt { background: #dcfce7; }
.matrix td.st-in_arbeit { background: #fef3c7; }
.matrix .quelle, .matrix .zahl { color: var(--muted); font-size: .8rem; }
"""


NAV = (("/lehrkraft/", "Übersicht"), ("/lehrkraft/codes", "Codes"),
       ("/lehrkraft/diagnose", "Selbstdiagnose"), ("/lehrkraft/feedback", "Feedback"),
       ("/lehrkraft/foerder", "Förderung"), ("/lehrkraft/loesungen", "Lösungen"),
       ("/lehrkraft/hervorheben", "Hervorheben"), ("/lehrkraft/vorschau", "Vorschau"))


def _page(title: str, body: str, active: str = "") -> str:
    # Kein Inline-<style>/<script>: die nginx-CSP (default-src 'self') würde es blocken.
    nav = "".join(
        f"<a href='{href}'{' aria-current=\"page\"' if href == active else ''}>{html.escape(label)}</a>"
        for href, label in NAV)
    nav += ("<details class='mehr'><summary>Mehr</summary><div class='mehr-inhalt'>"
            "<a href='/lehrkraft/2fa/einrichten'>Zwei-Faktor</a>"
            "<a href='/lehrkraft/export.csv'>CSV-Export</a>"
            "</div></details>"
            "<form method='post' action='/lehrkraft/logout' class='logout-form'>"
            "<button type='submit'>Abmelden</button></form>")
    return ("<!doctype html><html lang='de'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>{html.escape(title)}</title>"
            "<link rel='stylesheet' href='/lehrkraft.css'></head><body>"
            "<header class='top'><a class='brand' href='/lehrkraft/'>Online-Material <span>Lehrkraft</span></a>"
            f"<nav>{nav}</nav>"
            "</header><main class='wrap'>" + body + "</main></body></html>")


LOGIN_FORM = """
      <div class="login">
        <h1>Lehrkraft</h1>
        <form method="post" action="/lehrkraft/login">
          <label><span>Passwort</span>
            <input type="password" name="password" required autofocus></label>
          <p><button type="submit">Anmelden</button></p>
        </form>
      </div>"""


ZWEI_FAKTOR_FORM = """
      <div class="login">
        <h1>Bestätigungscode</h1>
        <p class="muted">Sechsstelliger Code aus deiner Authenticator-App.</p>
        <form method="post" action="/lehrkraft/2fa">
          <label><span>Code</span>
            <input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]{6,7}"
                   maxlength="7" required autofocus></label>
          <p><button type="submit">Bestätigen</button></p>
        </form>
        {fehler}
        <p class="hinweis"><a href="/lehrkraft/login">Zurück zur Anmeldung</a></p>
      </div>"""


def _fehler(text: str) -> str:
    return f"<p class='fehler'>{html.escape(text)}</p>" if text else ""


def _zu_viele(warten: int, json_mode: bool, form: str = LOGIN_FORM):
    text = f"Zu viele Fehlversuche. Bitte {warten} Sekunden warten."
    headers = {"Retry-After": str(warten)}
    if json_mode:
        return JSONResponse({"detail": text}, status_code=429, headers=headers)
    return HTMLResponse(_page("Anmelden", form.replace("{fehler}", "") + _fehler(text)), status_code=429,
                        headers=headers)


def _fehlschlag(request: Request, app, was: str) -> None:
    n = _bremse(app).fehlschlag(_client_key(request))
    LOG.warning("Lehrkraft-Anmeldung fehlgeschlagen (%s), %d. Fehlversuch in Folge", was, n)


def _set_session_cookie(resp, app) -> None:
    token = secrets.token_urlsafe(32)
    _sessions(app)[token] = datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS)
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=True, max_age=SESSION_HOURS * 3600)


async def login(request: Request, app):
    """Form-POST (Browser, ohne JS) oder JSON (API). Ist Zwei-Faktor eingerichtet, setzt der
    Browser-Weg erst ein kurzlebiges Zwischen-Cookie (-> /lehrkraft/2fa); JSON braucht `totp`."""
    json_mode = "application/json" in request.headers.get("content-type", "")
    warten = _bremse(app).wartezeit(_client_key(request))
    if warten:
        return _zu_viele(warten, json_mode)
    if json_mode:
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"detail": "Body ist kein JSON."}, status_code=400)
        body = body if isinstance(body, dict) else {}
        password = str(body.get("password") or "")
    else:
        body = await request.form()
        password = str(body.get("password") or "")
    if not password or not await _password_ok(app, password):
        _fehlschlag(request, app, "Passwort")
        if json_mode:
            return JSONResponse({"detail": "Anmeldung fehlgeschlagen."}, status_code=401)
        return HTMLResponse(_page("Anmelden", LOGIN_FORM + _fehler("Anmeldung fehlgeschlagen.")), status_code=401)
    secret = totp.stored_secret(app.state.db)
    if json_mode:
        if secret and not _totp_ok(app, secret, body.get("totp")):
            _fehlschlag(request, app, "Zwei-Faktor")
            return JSONResponse({"detail": "Zwei-Faktor-Code fehlt oder ist falsch."}, status_code=401)
        _bremse(app).erfolg(_client_key(request))
        resp = JSONResponse({"ok": True})
        _set_session_cookie(resp, app)
        return resp
    if secret:
        token = secrets.token_urlsafe(32)
        _state(app, "pending", dict)[token] = [datetime.now(timezone.utc) + timedelta(minutes=PENDING_MINUTES), 0]
        resp = RedirectResponse("/lehrkraft/2fa", status_code=303)
        resp.set_cookie(PENDING_COOKIE, token, httponly=True, samesite="lax", secure=True,
                        max_age=PENDING_MINUTES * 60, path="/lehrkraft/")
        return resp
    _bremse(app).erfolg(_client_key(request))
    resp = RedirectResponse("/lehrkraft/", status_code=303)
    _set_session_cookie(resp, app)
    return resp


def _pending(request: Request, app):
    """Zwischenstand nach dem Passwort: [ablauf, fehlversuche] oder None."""
    token = request.cookies.get(PENDING_COOKIE) or ""
    eintrag = _state(app, "pending", dict).get(token)
    if not eintrag or eintrag[0] < datetime.now(timezone.utc):
        _state(app, "pending", dict).pop(token, None)
        return None, token
    return eintrag, token


def zwei_faktor_page(request: Request, app):
    """GET /lehrkraft/2fa — Codeabfrage nach dem Passwort."""
    eintrag, _ = _pending(request, app)
    if not eintrag:
        return RedirectResponse("/lehrkraft/login", status_code=303)
    return HTMLResponse(_page("Bestätigungscode", ZWEI_FAKTOR_FORM.replace("{fehler}", "")))


async def zwei_faktor(request: Request, app):
    """POST /lehrkraft/2fa — Code prüfen, dann erst die eigentliche Sitzung."""
    eintrag, token = _pending(request, app)
    if not eintrag:
        return RedirectResponse("/lehrkraft/login", status_code=303)
    warten = _bremse(app).wartezeit(_client_key(request))
    if warten:
        return _zu_viele(warten, False, ZWEI_FAKTOR_FORM)
    form = await request.form()
    secret = totp.stored_secret(app.state.db)
    if not secret or not _totp_ok(app, secret, form.get("code")):
        _fehlschlag(request, app, "Zwei-Faktor")
        eintrag[1] += 1
        if eintrag[1] >= PENDING_VERSUCHE:      # nach 5 falschen Codes wieder beim Passwort anfangen
            _state(app, "pending", dict).pop(token, None)
            return HTMLResponse(_page("Anmelden", LOGIN_FORM + _fehler("Zu viele falsche Codes — bitte neu anmelden.")),
                                status_code=401)
        return HTMLResponse(_page("Bestätigungscode",
                                  ZWEI_FAKTOR_FORM.replace("{fehler}", _fehler("Code falsch oder abgelaufen."))),
                            status_code=401)
    _state(app, "pending", dict).pop(token, None)
    _bremse(app).erfolg(_client_key(request))
    resp = RedirectResponse("/lehrkraft/", status_code=303)
    resp.delete_cookie(PENDING_COOKIE, path="/lehrkraft/")
    _set_session_cookie(resp, app)
    return resp


EINRICHTEN = """
      <h1>Zwei-Faktor-Anmeldung einrichten</h1>
      <p class="lead">Nach dem Passwort fragt der Lehrkraftbereich dann zusätzlich nach einem sechsstelligen
      Code aus einer Authenticator-App (z.&nbsp;B. Aegis, 2FAS, Google oder Microsoft Authenticator).</p>
      {fehler}
      <ol class="schritte">
        <li>QR-Code mit der App scannen.
          <div class="qr">{qr}</div>
          <p class="hinweis">Ohne Kamera: Schlüssel von Hand eingeben —
          <span class="code geheim">{geheim}</span> (zeitbasiert, 6 Stellen, 30 Sekunden).</p></li>
        <li>Den Code, den die App jetzt anzeigt, hier eintragen.
          <form method="post" action="/lehrkraft/2fa/einrichten">
            <label><span>Code aus der App</span>
              <input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]{{6,7}}"
                     maxlength="7" required></label>
            <p><button type="submit">Aktivieren</button></p>
          </form></li>
      </ol>
      <p class="hinweis">Diese Seite zeigt den Schlüssel nur, solange die Einrichtung offen ist.
      Danach lässt er sich nicht mehr anzeigen.</p>"""

AKTIV = """
      <h1>Zwei-Faktor-Anmeldung</h1>
      <p class="lead">Ist aktiv. Die Anmeldung verlangt nach dem Passwort einen Code aus deiner Authenticator-App.</p>
      <p>Gerät verloren oder gewechselt? Zurücksetzen geht nur auf dem Server (siehe Runbook
      <span class="code">online-material</span>: Eintrag <span class="code">totp_secret</span> in
      <span class="code">teacher_settings</span> löschen). Danach hier neu einrichten.</p>"""


def einrichten_page(request: Request, app, fehler: str = "", status: int = 200):
    """GET /lehrkraft/2fa/einrichten — QR-Code und Bestätigung (nur mit Sitzung)."""
    denied = _require(request, app)
    if denied:
        return denied
    if totp.stored_secret(app.state.db):
        return HTMLResponse(_page("Zwei-Faktor", AKTIV, "/lehrkraft/2fa/einrichten"))
    session = request.cookies.get(SESSION_COOKIE) or ""
    geheim = _state(app, "enroll", dict).setdefault(session, totp.new_secret())
    body = EINRICHTEN.format(fehler=_fehler(fehler), qr=totp.qr_svg(totp.uri(geheim)),
                             geheim=html.escape(" ".join(geheim[i:i + 4] for i in range(0, len(geheim), 4))))
    response = HTMLResponse(_page("Zwei-Faktor einrichten", body, "/lehrkraft/2fa/einrichten"), status_code=status)
    response.headers["Cache-Control"] = "no-store"
    return response


async def einrichten(request: Request, app):
    """POST /lehrkraft/2fa/einrichten — erst ein gültiger Code aus der App aktiviert den Schlüssel."""
    denied = _require(request, app)
    if denied:
        return denied
    if totp.stored_secret(app.state.db):
        return RedirectResponse("/lehrkraft/2fa/einrichten", status_code=303)
    session = request.cookies.get(SESSION_COOKIE) or ""
    geheim = _state(app, "enroll", dict).get(session)
    form = await request.form()
    if not geheim or not _totp_ok(app, geheim, form.get("code")):
        return einrichten_page(request, app, "Code passt nicht — bitte den aktuellen Code aus der App eingeben.", 400)
    totp.store_secret(app.state.db, geheim)
    _state(app, "enroll", dict).pop(session, None)
    LOG.warning("Zwei-Faktor-Anmeldung für den Lehrkraftbereich aktiviert")
    return RedirectResponse("/lehrkraft/2fa/einrichten", status_code=303)


def logout(request: Request, app) -> RedirectResponse:
    token = request.cookies.get(SESSION_COOKIE)
    _sessions(app).pop(token, None)
    resp = RedirectResponse("/lehrkraft/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


def login_page() -> HTMLResponse:
    return HTMLResponse(_page("Anmelden", LOGIN_FORM))


def stylesheet() -> "Response":
    from fastapi.responses import Response
    return Response(CSS, media_type="text/css")


CODES_FORM = """
      <h1>Codes erzeugen</h1>
      <p class="lead">Einzelcodes für jedes Kind oder ein gemeinsamer Klassencode für die Lerngruppe.
      Später lässt sich jeder Code in der Übersicht per Klick wieder ansehen.</p>
      {fehler}
      <form method="post" action="/lehrkraft/codes">
        <div class="radio">
          <label><input type="radio" name="kind" value="einzeln" {einzeln_checked}>
            <span class="wahl">Einzelcodes <small>je Kind ein eigener Code, Liste zum Ausdrucken</small></span></label>
          <label><input type="radio" name="kind" value="klasse" {klasse_checked}>
            <span class="wahl">Klassencode <small>ein Code für die ganze Lerngruppe</small></span></label>
        </div>
        <div class="row">
          <label><span>Anzahl (nur Einzelcodes)</span>
            <input type="number" name="count" min="1" max="500" value="{count}"></label>
          <label><span>Klasse</span>
            <input name="klasse" value="{klasse}" placeholder="klasse-05" pattern="klasse-[0-9]{{2}}" required></label>
        </div>
        <div class="row">
          <label><span>Lerngruppe</span>
            <input name="lerngruppe" value="{lerngruppe}" maxlength="32" placeholder="5a" required></label>
          <label><span>Ablaufdatum (leer = Schuljahresende)</span>
            <input type="date" name="expires" value="{expires}"></label>
        </div>
        <p><button type="submit">Codes erzeugen</button></p>
      </form>
      <div class="noprint">
        <h2>So funktioniert es</h2>
        <p><b>Einzelcodes:</b> jede Zeile ein eigener Code. Die Liste lässt sich drucken (Strg+P);
        die Codes werden an die Kinder verteilt, die Zuordnung Kind zu Code bleibt bei dir.</p>
        <p><b>Klassencode:</b> ein Code für alle Kinder der Lerngruppe, etwa an der Tafel.
        Die Auswertung läuft dann gemeinsam auf diesen Code.</p>
        <p class="hinweis">Codes gelten bis zum Ablaufdatum; danach werden Code und zugehörige Daten gelöscht.</p>
      </div>"""


def codes_form_page(request: Request, app, fehler: str = "", werte: dict | None = None, status: int = 200):
    """GET /lehrkraft/codes — Formular (Session-pflichtig)."""
    denied = _require(request, app)
    if denied:
        return denied
    w = werte or {}
    kind = str(w.get("kind") or "einzeln")
    body = CODES_FORM.format(
        fehler=f"<p class='fehler'>{html.escape(fehler)}</p>" if fehler else "",
        einzeln_checked="checked" if kind != "klasse" else "",
        klasse_checked="checked" if kind == "klasse" else "",
        count=html.escape(str(w.get("count") or 10)),
        klasse=html.escape(str(w.get("klasse") or "")),
        lerngruppe=html.escape(str(w.get("lerngruppe") or "")),
        expires=html.escape(str(w.get("expires") or "")))
    return HTMLResponse(_page("Codes erzeugen", body, "/lehrkraft/codes"), status_code=status)


async def create_codes(request: Request, app):
    """POST /lehrkraft/codes — Einzel- oder Klassencodes anlegen, Klartext einmalig anzeigen."""
    denied = _require(request, app)
    if denied:
        return denied
    from . import admin
    form = await request.form()
    werte = {k: str(form.get(k) or "") for k in ("kind", "count", "klasse", "lerngruppe", "expires")}
    kind = "klasse" if werte["kind"] == "klasse" else "einzeln"
    try:
        count = 1 if kind == "klasse" else int(werte["count"] or "1")
    except ValueError:
        count = 0
    try:
        result = admin.create_codes_for(app.state.settings, app.state.db, klasse=werte["klasse"],
                                        lerngruppe=werte["lerngruppe"], count=count,
                                        expires=werte["expires"], kind=kind)
    except ValueError as error:
        return codes_form_page(request, app, str(error), werte |
                               {"count": werte["count"] or "10", "kind": kind}, status=400)
    titel = ("Klassencode" if result["kind"] == "klasse"
             else f"{len(result['codes'])} Einzelcodes")
    rows = "".join(f"<tr><td class='code'>{html.escape(code)}</td><td>{html.escape(result['klasse'])}</td>"
                   f"<td>{html.escape(result['lerngruppe'])}</td><td>{html.escape(result['expires'])}</td></tr>"
                   for code in result["codes"])
    body = (f"<h1>{html.escape(titel)} — {html.escape(result['lerngruppe'])}</h1>"
            "<p class='lead'><b>Jetzt notieren oder drucken.</b> Später lässt sich jeder Code "
            "in der Übersicht per Klick wieder ansehen.</p>"
            "<div class='tablewrap'><table><tr><th>Code</th><th>Klasse</th><th>Gruppe</th><th>Ablauf</th></tr>"
            + rows + "</table></div>"
            "<p class='noprint'><a href='/lehrkraft/codes'>Weitere Codes erzeugen</a> · "
            "<a href='/lehrkraft/'>Zur Übersicht</a></p>")
    response = HTMLResponse(_page("Codes erzeugt", body, "/lehrkraft/codes"))
    response.headers["Cache-Control"] = "no-store"
    return response


# Maschinen-Token (Bearer TEACHER_API_TOKEN, Secret-Datei) für Agenten/CI: nur lesend (GET),
# nur auf diese Pfade — nie Login/2FA-Einrichtung (dort liegen Einrichtungsgeheimnisse) und
# nie schreibende Routen. Doku: docs/zugang-lehrkraft-token.md.
TOKEN_PFADE = ("/lehrkraft/api/", "/lehrkraft/export.csv", "/lehrkraft/export.json", "/lehrkraft/vorschau")
TOKEN_CODE_RE = re.compile(r"/lehrkraft/code/\d+/?$")


def _token_ok(request: Request, settings) -> bool:
    if not settings.teacher_api_token:
        return False
    return hmac.compare_digest(request.headers.get("Authorization") or "",
                               f"Bearer {settings.teacher_api_token}")


def _token_erlaubt(request: Request) -> bool:
    if request.method not in ("GET", "HEAD"):
        return False
    path = request.url.path
    return (path.startswith(TOKEN_PFADE) or path.rstrip("/") == "/lehrkraft"
            or bool(TOKEN_CODE_RE.fullmatch(path)))


def _require(request: Request, app):
    if _current_session(request, app):
        return None
    if _token_erlaubt(request) and _token_ok(request, app.state.settings):
        return None
    if request.url.path.startswith("/lehrkraft/api/"):
        return JSONResponse({"detail": "nicht angemeldet"}, status_code=401)
    if request.method == "GET":
        return RedirectResponse("/lehrkraft/login", status_code=303)
    return JSONResponse({"detail": "nicht angemeldet"}, status_code=401)


def _webroot(app) -> str:
    return (app.state.settings and app.state.settings.webroot) or "/webroot"


def _klassen(app) -> list[str]:
    """Klassen mit veröffentlichtem Manifest im Webroot (für Filter und Vorschau)."""
    try:
        root = Path(_webroot(app))
        return sorted(p.name for p in root.iterdir()
                      if p.is_dir() and p.name.startswith("klasse-") and (p / "manifest.json").is_file())
    except OSError:
        return []


def _e(value) -> str:
    """Werte aus Client-Daten (Events, xAPI) immer escapen — sie kommen von den SuS-Geraeten."""
    return html.escape("" if value is None else str(value))


def _typ(kind: str) -> str:
    return "<span class='typ'>Klasse</span>" if kind == "klasse" else "<span class='typ'>einzeln</span>"


def _balken(wert: int, maxwert: int, laenge: int = 16) -> str:
    """Textbalken aus █ — kein Inline-Style (nginx-CSP default-src 'self' blockt style="")."""
    if not wert:
        return "<span class='muted'>·</span>"
    n = max(1, round(laenge * wert / maxwert)) if maxwert else laenge
    return f"<span class='balken'>{'█' * n}</span>"


def overview(request: Request, app) -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    klasse = request.query_params.get("klasse") or None
    db: sqlite3.Connection = app.state.db
    alle = code_rows(db, _webroot(app))
    rows = [r for r in alle if r["klasse"] == klasse] if klasse else alle
    einzel = sum(1 for r in alle if r.get("kind") != "klasse")
    klassen = sum(1 for r in alle if r.get("kind") == "klasse")
    aktiv = sum(1 for r in alle if r["stats"]["n"])
    filter_links = ["<a href='/lehrkraft/'%s>Alle</a>" % ("" if klasse else " aria-current='true'")]
    for name in _klassen(app):
        current = " aria-current='true'" if name == klasse else ""
        filter_links.append(f"<a href='/lehrkraft/?klasse={html.escape(name)}'{current}>"
                            f"{html.escape(klassen_name(name))}</a>")
    zahlen = (f"<p class='zahlen'><b>{len(alle)}</b> Codes<span class='t'>·</span>"
              f"<b>{einzel}</b> einzeln<span class='t'>·</span>"
              f"<b>{klassen}</b> als Klasse<span class='t'>·</span>"
              f"<b>{aktiv}</b> mit Aktivität</p>")
    parts = ["<h1>Übersicht</h1>",
             "<p class='lead'>Ein Klick auf das Code-Kürzel zeigt den Code und seine Auswertung. "
             f"Neue Codes: <a href='/lehrkraft/codes'>Codes erzeugen</a>.</p>",
             zahlen, f"<div class='filter'>{''.join(filter_links)}</div>"]
    hot = fehler_hotspots(db, klasse)
    if hot:
        if klasse:
            # Hotspot → Förderung: ein Klick führt zum Zuweisen einer Übung für genau diesen Fehler.
            chips = "".join(f"<a class='t' href='/lehrkraft/foerder?klasse={html.escape(klasse)}&amp;typ={_e(typ)}'>"
                            f"{_e(typ)} <b>({n})</b></a>" for typ, n in hot)
            hinweis = "Ein Klick weist Kindern mit diesem Fehler eine passende Übung zu."
        else:
            chips = "".join(f"<span class='t'>{_e(typ)} <b>({n})</b></span>" for typ, n in hot)
            hinweis = "Klasse wählen, um zu einem Fehlertyp eine Förderung zuzuweisen."
        parts.append("<h2>Häufigste Fehlertypen</h2>"
                     f"<p class='zahlen'>{chips}</p>"
                     f"<p class='hinweis'>{hinweis}</p>")
    ns = nutzungs_stats(db, klasse)
    if ns["logins"] or ns["aufgaben"]:
        prozent = round(100 * ns["ok0"] / ns["aufgaben"]) if ns["aufgaben"] else 0
        parts.append("<h2>Nutzung</h2>"
                     f"<p class='zahlen'><b>{ns['logins']}</b> Logins<span class='t'>·</span>"
                     f"<b>{ns['logins_7d']}</b> in 7 Tagen<span class='t'>·</span>"
                     f"<b>{ns['aktive_7d']}</b> von <b>{ns['codes']}</b> Codes aktiv (7 Tage)"
                     f"<span class='t'>·</span><b>{ns['aufgaben']}</b> Aufgaben<span class='t'>·</span>"
                     f"<b>{prozent} %</b> ohne Hilfe richtig</p>")
        max_l = max((t["logins"] for t in ns["pro_tag"]), default=0)
        max_a = max((t["aufgaben"] for t in ns["pro_tag"]), default=0)
        if max_l or max_a:
            reihen = "".join(
                f"<tr><td>{datetime.strptime(t['datum'], '%Y-%m-%d').strftime('%d.%m.')}</td>"
                f"<td>{_balken(t['logins'], max_l)} {t['logins']}</td>"
                f"<td>{_balken(t['aufgaben'], max_a)} {t['aufgaben']}</td></tr>"
                for t in ns["pro_tag"])
            parts.append("<details class='kompakt'><summary>Aktivität der letzten 14 Tage</summary>"
                         "<div class='tablewrap'><table>"
                         "<tr><th>Tag</th><th>Logins</th><th>Aufgaben</th></tr>" + reihen + "</table></div></details>")
    if not totp.stored_secret(db):
        parts.insert(1, "<p class='fehler'>Zwei-Faktor-Anmeldung ist noch nicht eingerichtet. "
                        "<a href='/lehrkraft/2fa/einrichten'>Jetzt einrichten</a></p>")
    if not rows:
        parts.append("<div class='leer'><p>Noch keine Codes. Lege Einzelcodes für die Kinder "
                     "oder einen gemeinsamen Klassencode an.</p>"
                     "<p><a href='/lehrkraft/codes'>Codes erzeugen</a></p></div>")
        return HTMLResponse(_page("Übersicht", "".join(parts), "/lehrkraft/"))
    parts.append("<div class='tablewrap'><table><tr><th>Code</th><th>Gruppe</th>"
                 "<th>Aufgaben</th><th>ohne Hilfe</th><th>falsch</th><th>Wiederh.</th>"
                 "<th>zuletzt aktiv</th><th>Logins</th><th>Ablauf</th></tr>")
    for r in rows:
        s = r["stats"]
        last = lokalzeit(s["last_ts"], "%d.%m.%Y %H:%M") if s["last_ts"] else "—"
        state = " (gesperrt)" if r["revoked"] else ""
        parts.append(
            f"<tr><td><a href='/lehrkraft/code/{r['id']}'>{html.escape(r['label'])}</a>{state} "
            f"{_typ(r.get('kind'))}</td>"
            f"<td>{html.escape(r['lerngruppe'])}</td>"
            f"<td>{s['n']}</td><td>{s['ok0']}</td><td>{s['wrong']}</td><td>{s['rep']}</td>"
            f"<td>{last}</td><td>{s['logins']}</td><td>{html.escape(r['expires'])}</td></tr>")
    parts.append("</table></div>")
    # Klassenübersicht je Übungsset (Nummer) mit den häufigsten Fehlertypen und Häkchen
    so = set_overview(db, _webroot(app), klasse)
    if so:
        parts.append("<details class='kompakt'><summary>Übungen je Nummer</summary>"
                     "<div class='tablewrap'><table><tr><th>Set</th><th>Stunde</th><th>Codes</th><th>Aufgaben</th>"
                     "<th>ohne Hilfe</th><th>falsch</th><th>häufigste Fehlertypen</th><th>erledigt</th></tr>")
        for o in so:
            fehler = ", ".join(f"{k} ({v})" for k, v in o["fehler"]) or "—"
            beschriftung = " · ".join(filter(None, ("" if klasse else klassen_name(o["klasse"]), o["datum"], o["stundentitel"])))
            parts.append(f"<tr><td>{html.escape(o['titel'])}</td><td>{_e(beschriftung or '—')}</td>"
                         f"<td>{o['codes']}</td><td>{o['n']}</td><td>{o['ok0']}</td><td>{o['wrong']}</td>"
                         f"<td>{_e(fehler)}</td><td>{o['erledigt']}</td></tr>")
        parts.append("</table></div></details>")
    return HTMLResponse(_page("Übersicht", "".join(parts), "/lehrkraft/"))


def vorschau(request: Request, app) -> HTMLResponse:
    """Klassenvorschau: Einstiegsseite (?klasse=…) im iframe — so sehen es die Kinder."""
    denied = _require(request, app)
    if denied:
        return denied
    klassen = _klassen(app)
    gewaehlt = request.query_params.get("klasse") or (klassen[0] if klassen else "")
    if gewaehlt and gewaehlt not in klassen:
        gewaehlt = klassen[0] if klassen else ""
    parts = ["<h1>Vorschau</h1>",
             "<p class='lead'>So sieht die Klasse den Zeitstrahl: Stunden, bereinigte Arbeitsblätter, "
             "Fördermaterial und Übungssets. Oben im Rahmen kann ein Code eingegeben werden — "
             "mit Klassencode gilt er für die ganze Lerngruppe.</p>"]
    if not klassen:
        parts.append("<div class='leer'><p>Noch nichts veröffentlicht. Die Vorschau zeigt den "
                     "Zeitstrahl aus dem Webroot; sobald ein Publish für eine Klasse gelaufen ist, "
                     "erscheint sie hier.</p></div>")
        return HTMLResponse(_page("Vorschau", "".join(parts), "/lehrkraft/vorschau"))
    filter_links = "".join(
        f"<a href='/lehrkraft/vorschau?klasse={html.escape(name)}'"
        f"{' aria-current=\'true\'' if name == gewaehlt else ''}>{html.escape(klassen_name(name))}</a>"
        for name in klassen)
    parts.append(f"<div class='filter'>{filter_links}</div>")
    if gewaehlt:
        parts.append(f"<iframe class='preview' title='Vorschau {html.escape(gewaehlt)}' "
                     f"src='/index.html?klasse={html.escape(gewaehlt)}&amp;vorschau=1' loading='lazy'></iframe>"
                     "<p class='muted'>Die Vorschau zeigt den aktuellen Stand aus dem Webroot.</p>")
    return HTMLResponse(_page("Vorschau", "".join(parts), "/lehrkraft/vorschau"))


def code_detail(request: Request, app, code_id: int, fehler: str = "", hinweis: str = "") -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    return _code_detail(app, code_id, fehler=fehler, hinweis=hinweis)


def _code_detail(app, code_id: int, fehler: str = "", hinweis: str = "", status: int = 200) -> HTMLResponse:
    db: sqlite3.Connection = app.state.db
    row = db.execute("SELECT id, label, klasse, lerngruppe, expires, revoked, kind, lti_code_enc FROM codes"
                     " WHERE id = ?", (code_id,)).fetchone()
    if not row:
        return HTMLResponse(_page("Code", "<p>Unbekannter Code.</p>"), status_code=404)
    mindex = manifest_index(load_manifest(_webroot(app), row[2]))
    # Stats über ALLE Events des Codes; angezeigt werden nur die letzten 500.
    all_task_rows = db.execute(
        "SELECT ts, set_id, stunde, data FROM events WHERE code_id = ? AND type = 'task'", (code_id,)).fetchall()
    stats = task_stats(all_task_rows, mindex)
    events = db.execute(
        "SELECT ts, type, set_id, stunde, data FROM events WHERE code_id = ? ORDER BY ts DESC LIMIT 500",
        (code_id,)).fetchall()
    # set-titel/pflicht für die Set-Tabelle aus dem Manifest; Häkchen aus dem UserStorage
    done = done_einsaetze(done_marks(db, code_id), mindex) if row[6] != "klasse" else {}
    sess = db.execute("SELECT ts FROM events WHERE code_id = ? AND type = 'session' ORDER BY ts",
                      (code_id,)).fetchall()
    login_txt = f"<b>{len(sess)}</b> Logins" + (f" (zuletzt {lokalzeit(sess[-1][0], '%d.%m.%Y %H:%M')})"
                                                if sess else "")
    parts = [f"<h1>Code {html.escape(row[1])}</h1>",
             f"<p class='lead'>{_typ(row[6])} · {html.escape(row[2])} · {html.escape(row[3])} · "
             f"Ablauf {html.escape(row[4])}{' · gesperrt' if row[5] else ''} · {login_txt} · "
             "<a href='/lehrkraft/'>Zur Übersicht</a></p>",
             _code_verwaltung(app, row, fehler, hinweis),
             "<h2>Sets</h2><div class='tablewrap'><table><tr><th>Set</th><th>Stunde</th><th>Pflicht</th><th>Aufgaben</th>"
             "<th>ohne Hilfe</th><th>falsch</th><th>Fehlertypen</th><th>Häkchen</th></tr>"]
    for einsatz, ps in sorted(stats["per_einsatz"].items(), key=lambda item: (item[1]["datum"], item[1]["titel"])):
        d = done.get(einsatz)
        haekchen = (f"erledigt, {d.get('stars')} Sterne" if d and d.get("stars") is not None
                    else "erledigt" if d else "—")
        stunde = " · ".join(filter(None, (ps["datum"], ps["stundentitel"])))
        parts.append(f"<tr><td>{html.escape(ps['titel'])}</td><td>{_e(stunde or '—')}</td><td>{'ja' if ps['pflicht'] else 'optional'}</td>"
                     f"<td>{ps['n']}</td><td>{ps['ok0']}</td><td>{ps['wrong']}</td>"
                     f"<td>{_e(', '.join(f'{k} ({v})' for k, v in sorted(ps['fehler'].items(), key=lambda x: -x[1])))}</td>"
                     f"<td>{_e(haekchen)}</td></tr>")
    parts.append("</table></div>")   # Sets-Tabelle schließen
    if row[6] != "klasse":
        parts.append(_selbstdiagnose(app, row))
    # xAPI (interaktive H5P-Inhalte): „welcher Code was bearbeitet hat“
    xrows = db.execute(
        "SELECT received, verb, object_id, success, score_scaled, completion FROM xapi_statements"
        " WHERE code_id = ? ORDER BY received DESC LIMIT 50", (code_id,)).fetchall()
    if xrows:
        parts.append(f"<details class='kompakt'><summary>Interaktive Inhalte (H5P/xAPI) — "
                     f"{len(xrows)} neueste</summary>"
                     "<div class='tablewrap'><table><tr><th>Zeit</th><th>Verb</th><th>Inhalt</th>"
                     "<th>erfolgreich</th><th>Score</th><th>abgeschlossen</th></tr>")
        for received, verb, object_id, success, score, completion in xrows:
            parts.append(f"<tr><td>{_e(received)}</td><td>{_e(verb.rsplit('/', 1)[-1])}</td>"
                         f"<td>{_e(object_id)}</td><td>{_e(success)}</td><td>{_e(score)}</td>"
                         f"<td>{_e(completion)}</td></tr>")
        parts.append("</table></div></details>")
    parts.append("<details class='kompakt'><summary>Letzte Ereignisse</summary>"
                 "<div class='tablewrap'><table><tr><th>Zeit</th><th>Typ</th>"
                 "<th>Set</th><th>Stunde</th><th>ok</th><th>Versuche</th><th>Fehler</th><th>Hilfe</th><th>ms</th><th>rep</th></tr>")
    for ts, typ, set_id, stunde, data_json in events:
        try:
            d = json.loads(data_json)
        except ValueError:
            d = {}
        if not isinstance(d, dict):
            d = {}
        try:
            when = lokalzeit(ts, "%d.%m.%Y %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            when = str(ts)
        parts.append(f"<tr><td>{when}</td><td>{_e(typ)}</td><td>{_e(set_id)}</td>"
                     f"<td>{_e(stunde)}</td><td>{_e(d.get('ok'))}</td><td>{_e(d.get('tries', ''))}</td>"
                     f"<td>{_e(', '.join(err_codes(d)))}</td><td>{_e(d.get('hint', 0))}</td>"
                     f"<td>{_e(d.get('ms', ''))}</td><td>{_e(d.get('rep', ''))}</td></tr>")
    parts.append("</table></div></details>")
    response = HTMLResponse(_page(f"Code {row[1]}", "".join(parts)), status_code=status)
    response.headers["Cache-Control"] = "no-store"
    return response


URTEIL_TEXT = {"ueberschaetzt": "überschätzt", "unterschaetzt": "sicherer als gedacht", "passt": "passt"}


def _wert_text(wert: str) -> str:
    return "Übe ich noch" if wert == "ueben" else "Kann ich" if wert == "ok" else "—"


def _selbstdiagnose(app, row) -> str:
    """Selbsteinschätzung des Schülercodes je Bogen neben dem Ergebnis der Übungen zu jeder Nummer."""
    from . import diagnose as sd
    boegen = sd.fuer_code(app.state.db, row[2], load_manifest(_webroot(app), row[2]), row[0])
    out = []
    for b in boegen:
        zeilen = "".join(
            f"<tr><td>{_e(z['nr'])}</td><td>{_e(z['text'])}</td>"
            f"<td>{_wert_text(z['erst']) + ' → ' if z['erst'] and z['erst'] != z['wert'] else ''}{_wert_text(z['wert'])}</td>"
            f"<td>{z['ok0']} von {z['n']}</td><td>{URTEIL_TEXT.get(z['urteil'], '—')}</td></tr>"
            for z in b["zeilen"] if z["wert"] or z["n"])
        out.append(f"<h2>Selbsteinschätzung: {_e(b['bogen']['titel'])}</h2>"
                   "<div class='tablewrap'><table><tr><th>Nr.</th><th>Ich kann …</th><th>Einschätzung</th>"
                   f"<th>Übungen ohne Hilfe</th><th>Abgleich</th></tr>{zeilen}</table></div>")
    return "".join(out)


def _code_verwaltung(app, row, fehler: str, hinweis: str) -> str:
    """Code per Klick ansehen, Ablaufdatum ändern, Code entfernen (sperren + Daten löschen)."""
    klartext = ""
    if row[7]:
        try:
            klartext = codes.open_code(row[7], app.state.settings.seal_key)
        except Exception:
            klartext = ""
    if klartext:
        ansehen = ("<p class='code grosscode'>" + html.escape(klartext[:4] + "-****") + "</p>"
                   "<details class='codezeigen'><summary>Code anzeigen</summary>"
                   f"<p class='code grosscode'>{html.escape(klartext)}</p></details>")
    else:
        ansehen = ("<p class='muted'>Der Klartext dieses Codes ist nicht gespeichert (er wurde vor dieser "
                   "Funktion erzeugt). Er lässt sich nicht wiederherstellen; bei Bedarf einen neuen Code anlegen.</p>")
    meldung = (f"<p class='fehler'>{html.escape(fehler)}</p>" if fehler else
               f"<p class='hinweis'>{html.escape(hinweis)}</p>" if hinweis else "")
    if row[5]:
        entfernen = ("<p class='muted'>Dieser Code ist gesperrt und kann nicht mehr verwendet werden; "
                     "seine Daten wurden entfernt.</p>")
    else:
        entfernen = (f"<form method='post' action='/lehrkraft/code/{row[0]}/entfernen'>"
                     "<p><button type='submit' class='gefahr'>Code entfernen…</button></p></form>"
                     "<p class='hinweis'>Sperrt den Code sofort und löscht alle zugehörigen Daten "
                     "(Ereignisse, xAPI, Häkchen). Danach ist ein Export nicht mehr möglich.</p>")
    return (meldung + ansehen +
            "<details class='kompakt'><summary>Code verwalten</summary>"
            + ("" if row[5] else
               f"<form method='post' action='/lehrkraft/code/{row[0]}/ablauf'>"
               "<div class='row'><label><span>Ablaufdatum</span>"
               f"<input type='date' name='expires' value='{html.escape(row[4])}' required></label></div>"
               "<p><button type='submit'>Ablaufdatum speichern</button></p></form>"
               "<p class='muted'>Nach dem Ablaufdatum werden Code und zugehörige Daten gelöscht.</p>")
            + entfernen + "</details>")


async def code_ablauf(request: Request, app, code_id: int):
    """POST /lehrkraft/code/{id}/ablauf — Ablaufdatum ändern."""
    denied = _require(request, app)
    if denied:
        return denied
    from . import admin
    form = await request.form()
    try:
        neu = admin.set_expiry(app.state.db, code_id, str(form.get("expires") or ""))
    except LookupError:
        return HTMLResponse(_page("Code", "<p>Unbekannter Code.</p>"), status_code=404)
    except ValueError as error:
        return _code_detail(app, code_id, fehler=str(error), status=400)
    return _code_detail(app, code_id, hinweis=f"Ablaufdatum gespeichert: {neu}.")


def _entfernen_confirm(app, code_id: int) -> HTMLResponse:
    """Bestätigungsseite vor dem Entfernen (reines Formular, kein JS wegen CSP)."""
    db: sqlite3.Connection = app.state.db
    row = db.execute("SELECT id, label, klasse, lerngruppe, revoked FROM codes WHERE id = ?",
                     (code_id,)).fetchone()
    if not row:
        return HTMLResponse(_page("Code", "<p>Unbekannter Code.</p>"), status_code=404)
    if row[4]:
        body = (f"<h1>Code {html.escape(row[1])} ist bereits gesperrt</h1>"
                "<p class='lead'>Er kann nicht mehr verwendet werden; seine Daten wurden bereits entfernt.</p>"
                f"<p><a href='/lehrkraft/code/{row[0]}'>Zurück zum Code</a> · "
                "<a href='/lehrkraft/'>Zur Übersicht</a></p>")
    else:
        body = (f"<h1>Code {html.escape(row[1])} entfernen?</h1>"
                f"<p class='lead'>{html.escape(row[2])} · {html.escape(row[3])}</p>"
                "<p>Der Code wird sofort <b>gesperrt</b> und kann nicht mehr eingegeben werden. Alle "
                "gespeicherten Daten des Codes — Ereignisse, xAPI, Häkchen — werden <b>sofort gelöscht</b>; "
                "ein späterer Export ist nicht mehr möglich.</p>"
                f"<form method='post' action='/lehrkraft/code/{row[0]}/entfernen'>"
                "<input type='hidden' name='bestaetigt' value='1'>"
                "<p><button type='submit' class='gefahr'>Ja, Code entfernen und Daten löschen</button></p></form>"
                f"<p class='hinweis'><a href='/lehrkraft/code/{row[0]}'>Abbrechen</a></p>")
    response = HTMLResponse(_page("Code entfernen", body))
    response.headers["Cache-Control"] = "no-store"
    return response


async def code_entfernen(request: Request, app, code_id: int):
    """POST /lehrkraft/code/{id}/entfernen — ohne bestaetigt=1 erst die Bestätigungsseite,
    dann Code sperren und seine Daten sofort löschen (wie POST /api/admin/codes/revoke)."""
    denied = _require(request, app)
    if denied:
        return denied
    from . import admin
    form = await request.form()
    if str(form.get("bestaetigt") or "") != "1":
        return _entfernen_confirm(app, code_id)
    try:
        admin.revoke_code_by_id(app.state.db, code_id)
    except LookupError:
        return HTMLResponse(_page("Code", "<p>Unbekannter Code.</p>"), status_code=404)
    return _code_detail(app, code_id, hinweis="Code entfernt: gesperrt, alle Daten wurden gelöscht.")


def export(request: Request, app, fmt: str):
    denied = _require(request, app)
    if denied:
        return denied
    klasse = request.query_params.get("klasse") or None
    db: sqlite3.Connection = app.state.db
    rows = code_rows(db, _webroot(app), klasse=klasse)
    if fmt == "json":
        return JSONResponse({"klasse": klasse, "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"), "codes": rows})
    def cell(v):
        # CSV-Formelinjection: mit = + - @ beginnende Texte entschärfen.
        s = str(v)
        return "'" + s if s[:1] in "=+-@" else s

    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Code", "Typ", "Klasse", "Gruppe", "Aufgaben", "ohne Hilfe richtig", "mit Hilfe richtig", "falsch",
                "Wiederholungen", "davon ohne Hilfe", "Zeit ms", "vor due", "nach due", "ohne due-Bezug",
                "erstes Event", "letztes Event", "Logins", "Ablauf"])
    for r in rows:
        s = r["stats"]
        w.writerow([cell(r["label"]), "Klassencode" if r.get("kind") == "klasse" else "Einzelcode",
                    cell(r["klasse"]), cell(r["lerngruppe"]), s["n"], s["ok0"], s["okHint"], s["wrong"],
                    s["rep"], s["rep_ok0"], s["ms"], s["in_time"], s["late"], s["no_due"],
                    s["first_ts"], s["last_ts"], s["logins"], cell(r["expires"])])
    from fastapi.responses import Response
    return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=online-material.csv"})


def api_uebersicht(request: Request, app) -> JSONResponse:
    """GET /lehrkraft/api/uebersicht — JSON-Übersicht je Code (Session ODER Maschinen-Token).

    Für Agenten/CI: stabile JSON-Struktur statt HTML — dieselben Daten wie export.json.
    """
    denied = _require(request, app)
    if denied:
        return denied
    klasse = request.query_params.get("klasse") or None
    rows = code_rows(app.state.db, _webroot(app), klasse=klasse)
    return JSONResponse({"klasse": klasse,
                         "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         "codes": rows})
