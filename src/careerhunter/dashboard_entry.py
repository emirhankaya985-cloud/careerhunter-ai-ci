"""Private panel entry point for a new Render workspace, before and after setup."""
import os
import secrets

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from . import private_site


def create_app() -> FastAPI:
    # One worker. A restart deliberately expires cookies unless a stable
    # signing key has been configured through Render's secret store.
    os.environ.setdefault("DASHBOARD_SESSION_SECRET", secrets.token_urlsafe(48))
    if os.getenv("CAREERHUNTER_DB_TARGET") != "neon":
        raise RuntimeError("Explicit Neon target required")
    if os.getenv("CAREERHUNTER_NEON_DATABASE_URL") and os.getenv("DASHBOARD_PASSWORD"):
        private_site._settings()
        return private_site.app

    # No input forms, login, database calls or data routes before provisioning.
    locked = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    locked.add_api_route("/healthz", private_site.health, methods=["GET"])
    locked.add_api_route("/versionz", private_site.version, methods=["GET"])

    @locked.get("/readyz")
    @locked.get("/")
    def unavailable():
        return PlainTextResponse("Panel henüz kullanıma hazır değil.", status_code=503,
                                 headers={"Cache-Control": "no-store"})

    return locked
