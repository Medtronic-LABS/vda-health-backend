"""Prescriptions-only app (FEATURES=rx, the pilot product): review screen (/verify), prescription APIs for staff and
patients, the privacy gateway and the AI reader. Imports nothing from the document pipeline or chat (no Docling,
sentence-transformers, torch or BGE-M3), so it runs in the slim image (Dockerfile.rx) on a small server."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse

from . import common, config, db
from .rx import routes as rx_routes, service as rx_service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("sehat")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    config.RX_DIR.mkdir(parents=True, exist_ok=True)
    rx_service.start()
    log.info("Ready (prescriptions only, %s). Reader: %s", config.APP_ENV, config.RX_READ_MODEL)
    yield
    rx_service.stop()


app = common.make_app("Sehat Saathi prescriptions", lifespan)
app.include_router(rx_routes.router)


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/verify")


@app.get("/verify", include_in_schema=False)
def verify_page():
    """Prescription review by the ANM / MO."""
    return FileResponse(config.STATIC_DIR / "verify.html", headers={"Cache-Control": "no-cache"})


if not config.PRODUCTION:
    @app.get("/patient-test", include_in_schema=False)
    def patient_test_page():
        """The POC patient page, for testing uploads and reminders without the phone app (never in production;
        its chat tab does not work in this mode)."""
        return FileResponse(config.STATIC_DIR / "patient.html", headers={"Cache-Control": "no-cache"})
