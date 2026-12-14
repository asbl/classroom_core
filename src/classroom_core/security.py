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

import os

from fastapi import Request

from fastapi.responses import JSONResponse

PAGE_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'self'; base-uri 'self'",
    "Cache-Control": "no-store",
}

SCHREIB_METHODEN = ("POST", "PUT", "PATCH", "DELETE")


def client_key(request: Request) -> str:
    if os.environ.get("OM_TRUST_PROXY") == "1":
        return request.headers.get("x-real-ip") or (request.client.host if request.client else "?")
    return request.client.host if request.client else "?"


def origin_erlaubt(request: Request, base_urls) -> bool:
    """Origin (oder Referer) muss eine der eigenen Domains sein. Fehlt der Header ganz
    (sehr alte Browser), greift ohnehin das SameSite=lax-Cookie."""
    quelle = request.headers.get("origin") or request.headers.get("referer") or ""
    if not quelle:
        return True
    eigene = {str(b).rstrip("/") for b in base_urls}
    return quelle.rstrip("/") in eigene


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
