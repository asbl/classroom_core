from __future__ import annotations

import asyncio
import html
import logging
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import anmeldebremse, security, totp
from .config import Settings
from .teacher_layout import _klassen_query, _page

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


KONTO = "lehrkraft"      # ein gemeinsames Konto


def _passwort_versuch(request: Request, app) -> anmeldebremse.Versuch:
    return anmeldebremse.konto(app, request, KONTO, KONTO)


def _code_versuch(request: Request, app) -> anmeldebremse.Versuch:
    return anmeldebremse.zwei_faktor(app, request, KONTO, KONTO)


async def _password_ok(app, password: str) -> bool:
    # bcrypt rechnet ~0,25 s: im Thread, damit der Event-Loop (alle anderen Anfragen) weiterläuft.
    return await asyncio.to_thread(_login_ok, app, password)


def _totp_ok(app, secret: str, code, mark: bool = True) -> bool:
    """Code prüfen; derselbe Zeitschritt gilt nur einmal (Replay-Schutz).

    `mark=False` beim Einrichten: der soeben eingegebene Enroll-Code darf im
    direkt anschließenden Login-Zeitschritt noch einmal verwendet werden, sonst
    müsste man bis zu 30 s warten.
    """
    counter = totp.match(secret, code)
    if counter is None:
        return False
    if mark:
        if counter <= _state(app, "totp_last", lambda: -1):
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


def _melden(was: str, n: int) -> None:
    LOG.warning("Lehrkraft-Anmeldung fehlgeschlagen (%s), %d. Fehlversuch in Folge", was, n)


def _set_session_cookie(resp, app) -> None:
    token = secrets.token_urlsafe(32)
    _sessions(app)[token] = datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS)
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=True, max_age=SESSION_HOURS * 3600)


async def login(request: Request, app):
    """Form-POST (Browser, ohne JS) oder JSON (API). Ist Zwei-Faktor eingerichtet, setzt der
    Browser-Weg erst ein kurzlebiges Zwischen-Cookie (-> /lehrkraft/2fa); JSON braucht `totp`."""
    json_mode = "application/json" in request.headers.get("content-type", "")
    versuch, zweiter = _passwort_versuch(request, app), _code_versuch(request, app)
    warten = versuch.wartezeit()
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
    if warten := versuch.wartezeit():       # erneut, denn das Lesen der Anfrage kann dauern
        return _zu_viele(warten, json_mode)
    n = versuch.vorab()
    if not password or not await _password_ok(app, password):
        _melden("Passwort", n)
        warten = versuch.wartezeit()
        if warten:
            return _zu_viele(warten, json_mode)
        if json_mode:
            return JSONResponse({"detail": "Anmeldung fehlgeschlagen."}, status_code=401)
        return HTMLResponse(_page("Anmelden", LOGIN_FORM + _fehler("Anmeldung fehlgeschlagen.")), status_code=401)
    secret = totp.stored_secret(app.state.db)
    if json_mode:
        if secret and (warten := zweiter.wartezeit()):
            return _zu_viele(warten, json_mode)
        if secret and not _totp_ok(app, secret, body.get("totp")):
            _melden("Zwei-Faktor", zweiter.fehlschlag())
            warten = zweiter.wartezeit()
            if warten:
                return _zu_viele(warten, json_mode)
            return JSONResponse({"detail": "Zwei-Faktor-Code fehlt oder ist falsch."}, status_code=401)
        versuch.erfolg()
        zweiter.erfolg()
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
    versuch.erfolg()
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
    form = await request.form()
    versuch = _code_versuch(request, app)
    warten = versuch.wartezeit()
    if warten:
        return _zu_viele(warten, False, ZWEI_FAKTOR_FORM)
    secret = totp.stored_secret(app.state.db)
    if not secret or not _totp_ok(app, secret, form.get("code")):
        _melden("Zwei-Faktor", versuch.fehlschlag())
        warten = versuch.wartezeit()
        if warten:
            return _zu_viele(warten, False, ZWEI_FAKTOR_FORM)
        eintrag[1] += 1
        if eintrag[1] >= PENDING_VERSUCHE:      # nach 5 falschen Codes wieder beim Passwort anfangen
            _state(app, "pending", dict).pop(token, None)
            return HTMLResponse(_page("Anmelden", LOGIN_FORM + _fehler("Zu viele falsche Codes — bitte neu anmelden.")),
                                status_code=401)
        return HTMLResponse(_page("Bestätigungscode",
                                  ZWEI_FAKTOR_FORM.replace("{fehler}", _fehler("Code falsch oder abgelaufen."))),
                            status_code=401)
    _state(app, "pending", dict).pop(token, None)
    versuch.erfolg()
    _passwort_versuch(request, app).erfolg()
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
          <form method="post" action="/lehrkraft/2fa/einrichten{query}">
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
    klasse = request.query_params.get("klasse")
    if totp.stored_secret(app.state.db):
        return HTMLResponse(_page("Zwei-Faktor", AKTIV, "/lehrkraft/2fa/einrichten", klasse))
    session = request.cookies.get(SESSION_COOKIE) or ""
    geheim = _state(app, "enroll", dict).setdefault(session, totp.new_secret())
    body = EINRICHTEN.format(query=_klassen_query(klasse), fehler=_fehler(fehler), qr=totp.qr_svg(totp.uri(geheim)),
                             geheim=html.escape(" ".join(geheim[i:i + 4] for i in range(0, len(geheim), 4))))
    response = HTMLResponse(_page("Zwei-Faktor einrichten", body, "/lehrkraft/2fa/einrichten", klasse), status_code=status)
    response.headers["Cache-Control"] = "no-store"
    return response


async def einrichten(request: Request, app):
    """POST /lehrkraft/2fa/einrichten — erst ein gültiger Code aus der App aktiviert den Schlüssel."""
    denied = _require(request, app)
    if denied:
        return denied
    if totp.stored_secret(app.state.db):
        return RedirectResponse("/lehrkraft/2fa/einrichten" + _klassen_query(request.query_params.get("klasse")), status_code=303)
    session = request.cookies.get(SESSION_COOKIE) or ""
    geheim = _state(app, "enroll", dict).get(session)
    form = await request.form()
    if not geheim or not _totp_ok(app, geheim, form.get("code"), mark=False):
        return einrichten_page(request, app, "Code passt nicht — bitte den aktuellen Code aus der App eingeben.", 400)
    totp.store_secret(app.state.db, geheim)
    _state(app, "enroll", dict).pop(session, None)
    LOG.warning("Zwei-Faktor-Anmeldung für den Lehrkraftbereich aktiviert")
    return RedirectResponse("/lehrkraft/2fa/einrichten" + _klassen_query(request.query_params.get("klasse")), status_code=303)


def logout(request: Request, app) -> RedirectResponse:
    token = request.cookies.get(SESSION_COOKIE)
    _sessions(app).pop(token, None)
    resp = RedirectResponse("/lehrkraft/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


def login_page() -> HTMLResponse:
    return HTMLResponse(_page("Anmelden", LOGIN_FORM))


# Maschinen-Token (Bearer TEACHER_API_TOKEN, Secret-Datei) für Agenten/CI: nur lesend (GET),
# nur auf diese Pfade — nie Login/2FA-Einrichtung (dort liegen Einrichtungsgeheimnisse), nie die
# Detailseite eines Codes (sie zeigt den Klartext-Code, und der darf schreiben) und nie schreibende Routen. Doku: docs/zugang-lehrkraft-token.md.
TOKEN_PFADE = ("/lehrkraft/api/", "/lehrkraft/export.csv", "/lehrkraft/export.json", "/lehrkraft/vorschau")


def _token_ok(request: Request, settings) -> bool:
    return security.bearer_ok(request, settings.teacher_api_token)


def _statistik_ok(request: Request, settings) -> bool:
    """Anonyme Statistik: eigenes Token des Aggregators oder das Lese-Token."""
    return security.bearer_ok(request, settings.statistik_token, settings.teacher_api_token)


def _token_erlaubt(request: Request) -> bool:
    if request.method not in ("GET", "HEAD"):
        return False
    path = request.url.path
    return path.startswith(TOKEN_PFADE) or path.rstrip("/") == "/lehrkraft"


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
