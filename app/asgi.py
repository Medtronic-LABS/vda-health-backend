"""Entry point for uvicorn (app.asgi:app): the prescriptions app (app/main_rx.py). The document search and chat
POC was removed from this branch on 2026-12-24."""
from .main_rx import app  # noqa: F401
