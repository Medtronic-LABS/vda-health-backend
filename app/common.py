"""App set-up shared by both modes: production hardening and the health check."""
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import config, db


def make_app(title: str, lifespan) -> FastAPI:
    config.check_production()
    off = config.PRODUCTION                                   # no interactive API docs in production
    app = FastAPI(title=title, lifespan=lifespan, docs_url=None if off else "/docs",
                  redoc_url=None if off else "/redoc", openapi_url=None if off else "/openapi.json")

    limit = config.MAX_UPLOAD_MB * 1024 * 1024

    @app.middleware("http")
    async def upload_limit(request: Request, call_next):
        size = request.headers.get("content-length")
        if size and size.isdigit() and int(size) > limit:
            return JSONResponse({"detail": f"File too large (max {config.MAX_UPLOAD_MB} MB)"}, status_code=413)
        return await call_next(request)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        """For the load balancer / Docker health check: the app answers and the database responds. No details."""
        try:
            with db.connect() as conn:
                conn.execute("SELECT 1").fetchone()
        except Exception:  # noqa: BLE001 - any database problem is "unhealthy"
            return JSONResponse({"status": "db_unavailable"}, status_code=503)
        return {"status": "ok"}

    return app
