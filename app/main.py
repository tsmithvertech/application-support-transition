import logging

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware

from app import config
from app.db import Base, engine
from app.routers import admin, auth, customers, imports, portfolio, review
from app.web import NotAuthenticated, render

log = logging.getLogger("tracker")


def create_app() -> FastAPI:
    secret = config.validate()  # refuses to start in production without SECRET_KEY
    app = FastAPI(title="Support Conversion Tracker", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware, secret_key=secret, https_only=config.IS_PROD,
        same_site="lax", max_age=60 * 60 * 12, session_cookie="sct_session",
    )
    if not config.IS_PROD:
        from app import models  # noqa: F401  (register tables)
        Base.metadata.create_all(engine)  # production uses Alembic migrations

    @app.get("/health", include_in_schema=False)
    def health():
        return {"status": "ok"}

    @app.exception_handler(NotAuthenticated)
    async def _unauth(request: Request, exc: NotAuthenticated):
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException):
        user = None
        return render(request, "error.html", status_code=exc.status_code, user=user,
                      code=exc.status_code, detail=exc.detail)

    for r in (auth, portfolio, customers, review, imports, admin):
        app.include_router(r.router)
    return app


app = create_app()
