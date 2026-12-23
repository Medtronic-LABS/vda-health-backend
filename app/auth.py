"""Checks shared by both app modes (full and prescriptions only), kept out of main.py so the prescription routes
never import the document pipeline (main.py loads the BGE-M3 search model)."""
import hmac
import re

from fastapi import HTTPException

from . import config

PATIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,40}$")


def check_patient_id(patient_id: str) -> None:
    if not PATIENT_ID_RE.match(patient_id or ""):
        raise HTTPException(400, "Invalid patient id")


def check_admin(token: str | None) -> None:
    """Staff calls need the X-Admin-Token header. An empty ADMIN_TOKEN means open access, which is allowed only outside
    production (config.check_production refuses to start without one)."""
    if config.ADMIN_TOKEN and not hmac.compare_digest(token or "", config.ADMIN_TOKEN):
        raise HTTPException(401, "Admin token required")
