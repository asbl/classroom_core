from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .catalog.reader import CatalogUnavailable


def register_learning_routes(app: FastAPI) -> None:
    """Use the host application's app.state.settings and app.state.db."""
    settings = getattr(app.state, "settings", None)
    product = getattr(settings, "product", None) or getattr(app.state, "product", None)
    if product == "classroom":
        from . import release as release_api

        @app.put("/api/releases/{scope}")
        @app.post("/api/releases/{scope}")
        async def release_publish(request: Request, scope: str):
            return await release_api.publish(request, app.state.settings, scope)

        @app.post("/api/releases/{scope}/rollback")
        async def release_rollback(request: Request, scope: str):
            return await release_api.rollback(request, app.state.settings, scope)

    @app.exception_handler(CatalogUnavailable)
    async def unavailable(request: Request, error: CatalogUnavailable):
        return JSONResponse({"detail": "Klasseninhalte vorübergehend nicht verfügbar."},
                            status_code=503, headers={"Cache-Control": "no-store"})

    @app.get("/api/stats")
    async def stats_get(request: Request):
        from .appstats import get_stats
        return await get_stats(request, app.state.settings, app.state.db)

    @app.post("/api/events")
    async def events(request: Request):
        from .events import post_events
        return await post_events(request, app.state.settings, app.state.db)

    # Player-Vertrag v1 (Phasen 3/4): Versuche und Events des Hosts, Auth per cr-Ticket.
    from .player import host as player_host

    @app.post("/api/player/attempts")
    async def player_attempts_post(request: Request):
        return await player_host.post_attempt(request, app.state.settings, app.state.db)

    @app.post("/api/player/events")
    async def player_events_post(request: Request):
        return await player_host.post_events(request, app.state.settings, app.state.db)

    @app.post("/api/player/legacy")
    async def player_legacy_post(request: Request):
        return await player_host.post_legacy(request, app.state.settings, app.state.db)

    @app.post("/api/player/xapi")
    async def player_xapi_post(request: Request):
        return await player_host.post_xapi(request, app.state.settings, app.state.db)

    # UserStorage: Häkchen/Fortschritt je Schülercode (nur kind='einzeln', sonst 403)
    @app.get("/api/userstorage")
    async def userstorage_get(request: Request):
        from .userstorage import get_storage
        return await get_storage(request, app.state.settings, app.state.db)

    @app.put("/api/userstorage")
    @app.patch("/api/userstorage")
    async def userstorage_put(request: Request):
        from .userstorage import put_storage
        return await put_storage(request, app.state.settings, app.state.db)

    from . import admin, teacher

    @app.post("/api/admin/codes")
    async def admin_create(request: Request):
        return await admin.create_codes(request, app.state.settings, app.state.db)

    @app.get("/api/admin/codes")
    async def admin_list(request: Request):
        return admin.list_codes(request, app.state.settings, app.state.db)

    @app.post("/api/admin/codes/revoke")
    async def admin_revoke(request: Request):
        return await admin.revoke_code(request, app.state.settings, app.state.db)

    @app.post("/api/admin/cleanup")
    async def admin_cleanup(request: Request):
        return await admin.cleanup(request, app.state.settings, app.state.db)

    # Phase 4: Lehrkraft-Dashboard (Session-Cookie nach Bcrypt-Login)
    @app.get("/lehrkraft.css")
    async def css():
        return teacher.stylesheet()

    @app.get("/lehrkraft/login")
    async def login_get():
        return teacher.login_page()

    @app.post("/lehrkraft/login")
    async def login_post(request: Request):
        return await teacher.login(request, app)

    @app.get("/lehrkraft/2fa")
    async def zwei_faktor_get(request: Request):
        return teacher.zwei_faktor_page(request, app)

    @app.post("/lehrkraft/2fa")
    async def zwei_faktor_post(request: Request):
        return await teacher.zwei_faktor(request, app)

    @app.get("/lehrkraft/2fa/einrichten")
    async def einrichten_get(request: Request):
        return teacher.einrichten_page(request, app)

    @app.post("/lehrkraft/2fa/einrichten")
    async def einrichten_post(request: Request):
        return await teacher.einrichten(request, app)

    @app.post("/lehrkraft/logout")
    async def logout_post(request: Request):
        return teacher.logout(request, app)

    @app.get("/lehrkraft/export.csv")
    async def export_csv(request: Request):
        return teacher.export(request, app, "csv")

    @app.get("/lehrkraft/export.json")
    async def export_json(request: Request):
        return teacher.export(request, app, "json")

    @app.get("/lehrkraft/")
    async def overview(request: Request):
        return teacher.overview(request, app)

    # Codes im Dashboard erzeugen (Session; die API mit Bearer-Key bleibt daneben bestehen).
    @app.get("/lehrkraft/codes")
    async def codes_get(request: Request):
        return teacher.codes_form_page(request, app)

    @app.post("/lehrkraft/codes")
    async def codes_post(request: Request):
        return await teacher.create_codes(request, app)

    @app.get("/lehrkraft/vorschau")
    async def lehrkraft_vorschau(request: Request):
        return teacher.vorschau(request, app)

    @app.get("/lehrkraft/code/{code_id}")
    async def code_detail(request: Request, code_id: int):
        return teacher.code_detail(request, app, code_id)

    @app.post("/lehrkraft/code/{code_id}/ablauf")
    async def code_ablauf(request: Request, code_id: int):
        return await teacher.code_ablauf(request, app, code_id)

    @app.post("/lehrkraft/code/{code_id}/entfernen")
    async def code_entfernen(request: Request, code_id: int):
        return await teacher.code_entfernen(request, app, code_id)

    # Hotspot → Förderung und Lösungsfreigabe je Klasse (app/teacher_klasse.py)
    from . import teacher_klasse

    @app.get("/lehrkraft/foerder")
    async def foerder_get(request: Request):
        return teacher_klasse.foerder_page(request, app)

    @app.post("/lehrkraft/foerder")
    async def foerder_post(request: Request):
        return await teacher_klasse.foerder_post(request, app)

    @app.post("/lehrkraft/foerder/{foerder_id}/entfernen")
    async def foerder_entfernen(request: Request, foerder_id: int):
        return await teacher_klasse.foerder_entfernen(request, app, foerder_id)

    @app.get("/lehrkraft/loesungen")
    async def loesungen_get(request: Request):
        return teacher_klasse.loesungen_page(request, app)

    @app.post("/lehrkraft/loesungen")
    async def loesungen_post(request: Request):
        return await teacher_klasse.loesungen_post(request, app)

    @app.get("/lehrkraft/hervorheben")
    async def hervorheben_get(request: Request):
        return teacher_klasse.hervorheben_page(request, app)

    @app.post("/lehrkraft/hervorheben")
    async def hervorheben_post(request: Request):
        return await teacher_klasse.hervorheben_post(request, app)

    @app.get("/lehrkraft/diagnose")
    async def diagnose_get(request: Request):
        return teacher_klasse.diagnose_page(request, app)

    @app.get("/lehrkraft/api/diagnose")
    async def lehrkraft_api_diagnose(request: Request):
        return teacher_klasse.api_diagnose(request, app)

    # Feedback der Kinder zu Materialien (app/feedback.py)
    @app.get("/lehrkraft/feedback")
    async def feedback_page(request: Request):
        return teacher_klasse.feedback_page(request, app)

    @app.get("/lehrkraft/api/feedback")
    async def feedback_api(request: Request):
        return teacher_klasse.api_feedback(request, app)

    @app.get("/lehrkraft/api/klasse")
    async def lehrkraft_api_klasse(request: Request):
        return teacher_klasse.api_klasse(request, app)

    # Maschinen-API des Lehrkraftbereichs (Session oder Bearer TEACHER_API_TOKEN, nur GET)
    @app.get("/lehrkraft/api/uebersicht")
    async def lehrkraft_api_uebersicht(request: Request):
        return teacher.api_uebersicht(request, app)

    from . import security
    security.csrf_middleware(app, ("/lehrkraft",))
    security.html_header_middleware(app, ("/lehrkraft",))

    from . import xapi

    @app.post("/xapi/statements")
    async def xapi_post(request: Request):
        return await xapi.post_statements(request, app.state.settings, app.state.db)

    @app.get("/xapi/statements")
    async def xapi_get(request: Request):
        return xapi.get_statements(request, app.state.settings, app.state.db)

    @app.get("/xapi/about")
    async def xapi_about():
        return xapi.about()
