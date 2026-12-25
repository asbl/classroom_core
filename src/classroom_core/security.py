"""Gemeinsame HTTP-Härtung für hostende Anwendungen.

- `client_key(request)`: Schlüssel für Rate-Limits (Login, Beitritt). `X-Real-IP` wird nur
  vertraut, wenn `OM_TRUST_PROXY=1` gesetzt ist — nur dann garantiert ein Proxy, den Header
  zu überschreiben. Sonst zählt die direkte Peer-Adresse, damit die Bremse nicht per
  mitgesendetem Header umgangen werden kann.
- `origin_erlaubt(request, base_urls)`: Origin/Referer-Check gegen die eigenen Domains
  (CSRF-Härtung zusätzlich zum SameSite=lax-Cookie) für Cookie-authentifizierte POSTs.
- `PAGE_HEADERS`: Security-Header für HTML-Antworten (kein Inline-Skript/Style nötig).
- `csrf_middleware` / `html_header_middleware`: als FastAPI-Middleware registrieren.
"""

from __future__ import annotations

import hmac
import os
from urllib.parse import urlsplit

from fastapi import Request

from fastapi.responses import JSONResponse

PAGE_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'self'; base-uri 'self'",
    "Cache-Control": "no-store",
}

SCHREIB_METHODEN = ("POST", "PUT", "PATCH", "DELETE")


def bearer_ok(request: Request, *tokens: str) -> bool:
    """Bearer-Token in konstanter Zeit vergleichen; leere Tokens gelten nie.

    Verglichen werden Bytes: `compare_digest` lehnt Text mit Umlauten mit einem TypeError ab, und jeder
    kann solche Zeichen im Header schicken."""
    header = (request.headers.get("Authorization") or "").encode("utf-8", "surrogatepass")
    treffer = [hmac.compare_digest(header, f"Bearer {token}".encode()) for token in tokens if token]
    return any(treffer)


def client_key(request: Request) -> str:
    if os.environ.get("OM_TRUST_PROXY") == "1":
        return request.headers.get("x-real-ip") or (request.client.host if request.client else "?")
    return request.client.host if request.client else "?"


def _origin_of(url: str) -> str:
    """Origin einer URL als `scheme://host[:port]`; Default-Ports (80/443) fallen weg,
    Pfad und Query spielen keine Rolle. Ungueltig oder „null“ -> leerer String."""
    try:
        teile = urlsplit(url.strip())
        port = teile.port
    except ValueError:
        return ""
    if teile.scheme not in ("http", "https") or not teile.hostname:
        return ""
    host = teile.hostname
    if ":" in host:
        host = f"[{host}]"
    if port is not None and not (teile.scheme == "https" and port == 443) \
            and not (teile.scheme == "http" and port == 80):
        return f"{teile.scheme}://{host}:{port}"
    return f"{teile.scheme}://{host}"


def origin_erlaubt(request: Request, base_urls) -> bool:
    """Origin (oder Referer) muss eine der eigenen Domains sein — als Origin verglichen
    (Schema+Host+Port), damit ein Referer mit Pfad oder ein Origin mit explizitem
    Default-Port (:443) nicht fälschlich abgelehnt wird. Fehlt der Header ganz (sehr
    alte Browser), greift ohnehin das SameSite=lax-Cookie; „null“ (Sandbox-Iframe) nicht."""
    # Sec-Fetch-Site setzt der Browser selbst (nicht fälschbar durch Seiten-JS). Bei
    # Referrer-Policy: no-referrer senden manche Browser (Firefox) „Origin: null“ auch
    # bei same-origin-POST — dann entscheidet dieser Header.
    if request.headers.get("sec-fetch-site", "").lower() == "same-origin":
        return True
    quelle = request.headers.get("origin") or request.headers.get("referer") or ""
    if not quelle:
        return True
    eigene = {_origin_of(str(b)) for b in base_urls}
    eigene.discard("")
    quelle_origin = _origin_of(quelle)
    return bool(quelle_origin) and quelle_origin in eigene


def csrf_middleware(app, prefixes) -> None:
    """POST/PUT/PATCH/DELETE unter den Prefixen brauchen eine eigene Origin/Referer."""
    @app.middleware("http")
    async def _csrf(request: Request, call_next):
        if request.method in SCHREIB_METHODEN and request.url.path.startswith(tuple(prefixes)):
            settings = getattr(app.state, "settings", None)
            if settings is not None and not origin_erlaubt(request, settings.base_urls):
                return JSONResponse({"detail": "Herkunft nicht erlaubt."}, status_code=403)
        return await call_next(request)


def html_header_middleware(app, prefixes) -> None:
    """Security-Header auf HTML-Antworten unter den Prefixen (überschreibt vorhandene CSP nicht)."""
    @app.middleware("http")
    async def _header(request: Request, call_next):
        response = await call_next(request)
        if (request.url.path.startswith(tuple(prefixes))
                and response.headers.get("content-type", "").startswith("text/html")):
            for name, wert in PAGE_HEADERS.items():
                if name not in response.headers:
                    response.headers[name] = wert
        return response
