"""Entry point for uvicorn (app.asgi:app): FEATURES=rx -> prescriptions only (app/main_rx.py), otherwise the full POC
(app/main.py, documents + chat + prescriptions)."""
from . import config

if config.RAG_ENABLED:
    from .main import app  # noqa: F401
else:
    from .main_rx import app  # noqa: F401
