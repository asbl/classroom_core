"""LTI 1.3 (Phase 2b): /lti/login, /lti/launch, /.well-known/jwks.json.

Ablauf: Moodle -> /lti/login (302 zur Plattform) -> Moodle postet id_token+state auf /lti/launch
-> Prüfung gegen JWKS -> Pseudonym (HMAC, Schuljahres-Salz) -> Code-Bindung (find-or-create,
Klartext nur Fernet-verschlüsselt in der DB) -> 302 auf `<base_url>/#code=XXXX-XXXX`.
Das Fragment sieht der Server nie. Lehrkraft-Launches landen auf /lehrkraft/login (eigenes
Passwort, entschieden 2026-12-04). Ohne LTI-Konfiguration antworten die Routen 503.
"""

from __future__ import annotations

import html
import logging
import re
import secrets
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import lti_core
from .codes import code_for_lti, is_valid_format, verify_code
from .config import school_year
from .klasse import einstellungen
from .lti_core import JwksCache, LaunchError, LEARNER, TEACHER, ANONYMOUS, NonceStore, verify_launch, open_sealed, seal
from .stats import school_year_end

LOG = logging.getLogger("online-material.lti")

SECURITY_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'",
    "Cache-Control": "no-store",
}

KLASSE_RE = re.compile(r"klasse-\d{2}")


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='de'><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title></head><body><h1>{html.escape(title)}</h1>{body}</body></html>",
        status_code=status, headers=SECURITY_HEADERS)


def register_lti(app: FastAPI, classroom=None) -> None:
    # settings erst zur Request-Zeit lesen (Lifespan setzt app.state.settings).
    def _settings():
        return app.state.settings

    def _not_configured() -> HTMLResponse:
        return _page("LTI nicht eingerichtet", "<p>Der LTI-Zugang ist auf diesem Server nicht konfiguriert.</p>", status=503)

    @app.get("/lti/login")
    @app.post("/lti/login")
    async def lti_login(request: Request) -> Response:
        settings = _settings()
        if not settings.lti_configured:
            return _not_configured()
        params = await request.form() if request.method == "POST" else request.query_params
        iss = str(params.get("iss") or "")
        login_hint = str(params.get("login_hint") or "")
        target_link_uri = str(params.get("target_link_uri") or "")
        client_id = str(params.get("client_id") or "")
        deployment_id = str(params.get("lti_deployment_id") or "")
        message_hint = str(params.get("lti_message_hint") or "")
        platform = settings.platform(iss)
        if platform is None:
            return _page("Unbekannte Plattform", "<p>Dieser Server kennt diese Plattform nicht.</p>", status=400)
        if client_id != platform.client_id:
            return _page("Start nicht möglich", "<p>Kennung des Werkzeugs passt nicht.</p>", status=400)
        if deployment_id not in platform.deployment_ids:
            return _page("Start nicht möglich", "<p>Dieser Einsatz ist nicht freigegeben.</p>", status=400)
        # Nur die Einstiegsseiten der eigenen Domains erlauben (base_url + OM_EXTRA_BASE_URLS,
        # z. B. classroom.example.org): andere Pfade (/apps/…) hätten im Moodle-Iframe die
        # CSP frame-ancestors 'self' und wären dort blockiert (Audit 2026-12-04, B1).
        erlaubte_ziele = {b + "/" for b in settings.base_urls} | set(settings.base_urls)
        if target_link_uri not in erlaubte_ziele:
            return _page("Start nicht möglich", "<p>Zieladresse passt nicht zu diesem Werkzeug.</p>", status=400)
        nonce = secrets.token_urlsafe(24)
        state = seal(key=settings.lti_state_key, nonce=nonce, issuer=iss, target=target_link_uri,
                     hint=message_hint or None)
        query = urlencode({
            "scope": "openid", "response_type": "id_token", "client_id": platform.client_id,
            "redirect_uri": f"{settings.base_url}/lti/launch", "login_hint": login_hint,
            "state": state, "response_mode": "form_post", "nonce": nonce, "prompt": "none",
            "lti_message_hint": message_hint,
        })
        return RedirectResponse(f"{platform.auth_login_url}?{query}", status_code=302, headers=SECURITY_HEADERS)

    @app.post("/lti/launch")
    async def lti_launch(request: Request) -> Response:
        settings = _settings()
        if not settings.lti_configured:
            return _not_configured()
        form = await request.form()
        if str(form.get("error") or ""):
            return _page("Start nicht möglich", "<p>Moodle hat den Start abgelehnt.</p>", status=400)
        sealed = open_sealed(settings.lti_state_key, str(form.get("state") or ""))
        if sealed is None:
            return _page("Start nicht möglich", "<p>Zustand fehlt oder ist abgelaufen — bitte in Moodle neu starten.</p>", status=400)
        keys = getattr(app.state, "lti_keys", None) or JwksCache()
        try:
            launch = await verify_launch(id_token=str(form.get("id_token") or ""), state=sealed,
                                         settings=settings, keys=keys)
        except LaunchError as failure:
            LOG.info("launch refused: code=%s issuer=%s", failure.code, sealed.issuer)
            return _page("Start nicht möglich", "<p>Der Start konnte nicht geprüft werden.</p>", status=failure.status)
        store = getattr(app.state, "lti_nonces", None)
        if store is None:
            store = app.state.lti_nonces = NonceStore()
        if not store.consume(sealed.nonce):
            LOG.info("launch refused: nonce bereits verwendet")
            return _page("Start nicht möglich",
                         "<p>Dieser Start wurde bereits verwendet — bitte in Moodle neu starten.</p>",
                         status=401)
        if (launch.custom or {}).get('classroom') and (classroom is None or settings.product not in ('legacy', 'classroom')):
            return _page('Start nicht möglich', '<p>Kein Classroom-Zugang auf dieser Instanz.</p>', status=400)
        if launch.mode == LEARNER:
            custom = launch.custom or {}
            if custom.get("classroom"):
                # Classroom-Auftrag: Beitritt per LTI, Pseudonym = LTI-HMAC (nie sub/Name).
                try:
                    token, _auftrag = classroom.lti_join(app.state.db, settings,
                                                         pseudonym=launch.pseudonym, custom=custom)
                except classroom.ClassroomError as failure:
                    return _page("Start nicht möglich", f"<p>{html.escape(failure.code)}</p>",
                                 status=failure.status)
                # Ticket im Fragment: sieht der Server nie, landet nicht in Logs.
                # Redirect auf die Domain des Launches (material. oder classroom.example.org).
                return RedirectResponse(f"{sealed.target.rstrip('/')}/classroom.html#cr={token}",
                                        status_code=302, headers=SECURITY_HEADERS)
            klasse = custom.get("klasse") if KLASSE_RE.fullmatch(custom.get("klasse") or "") else "klasse-00"
            lerngruppe = (custom.get("lerngruppe") or "lti")[:32]
            try:
                code = code_for_lti(app.state.db, pseudonym_value=launch.pseudonym, klasse=klasse,
                                    lerngruppe=lerngruppe, pepper=settings.code_pepper,
                                    state_key=settings.lti_state_key, expires=school_year_end())
            except LaunchError as failure:
                return _page("Start nicht möglich", "<p>Der Start ist gerade nicht möglich.</p>", status=failure.status)
            # Code im Fragment: sieht der Server nie, landet nicht in Logs.
            return RedirectResponse(f"{sealed.target.rstrip('/')}/#code={code}", status_code=302, headers=SECURITY_HEADERS)
        if launch.mode == TEACHER:
            auftrag_id = classroom.lti_auftrag_id(app.state.db, settings, launch.custom or {}) if classroom else None
            if auftrag_id:
                # Classroom-Auftrag: direkt zur Fortschrittsansicht (Lehrkraft-Login wie gehabt).
                return RedirectResponse(f"{sealed.target.rstrip('/')}/classroom/auftraege/{auftrag_id}",
                                        status_code=302, headers=SECURITY_HEADERS)
            return RedirectResponse(f"{sealed.target.rstrip('/')}/lehrkraft/login", status_code=302, headers=SECURITY_HEADERS)
        return _page("Ohne Anmeldung gestartet",
                     f"<p>Moodle hat keine Kennung mitgeschickt. Bitte Code auf "
                     f"<a href='{html.escape(settings.base_url)}/'>{html.escape(settings.base_url)}/</a> eingeben.</p>")

    @app.get("/.well-known/jwks.json")
    async def jwks() -> JSONResponse:
        settings = _settings()
        if not settings.lti_configured or not settings.lti_tool_key_pem.strip():
            return JSONResponse({"keys": []}, headers=SECURITY_HEADERS)
        key = lti_core.load_private_key(settings.lti_tool_key_pem)
        return JSONResponse(lti_core.public_jwks(key, settings.lti_tool_kid), headers=SECURITY_HEADERS)

    @app.get("/api/whoami")
    async def whoami(request: Request) -> JSONResponse:
        settings = _settings()
        code = request.headers.get("X-Code") or ""
        if not is_valid_format(code):
            return JSONResponse({"detail": "Code fehlt oder ist ungültig."}, status_code=401)
        who = verify_code(app.state.db, code, settings.code_pepper)
        if not who:
            return JSONResponse({"detail": "Unbekannter oder abgelaufener Code."}, status_code=401)
        row = app.state.db.execute("SELECT label FROM codes WHERE id = ?", (who["id"],)).fetchone()
        return JSONResponse({"klasse": who["klasse"], "lerngruppe": who["lerngruppe"],
                             "expires": who["expires"], "label": row[0] if row else None,
                             "kind": who.get("kind") or "einzeln",
                             "school_year": school_year(),
                             # Lehrkraft-Einstellungen über dem Manifest: Förderzuweisungen, Lösungssperren
                             **einstellungen(app.state.db, settings.webroot, who["klasse"],
                                             who["id"], who.get("kind") or "einzeln")},
                            headers={"Cache-Control": "no-store"})
