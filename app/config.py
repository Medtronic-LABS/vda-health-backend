"""All settings come from environment variables (see .env.example and docker-compose.yml)."""
import os
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data"))
CONFIG_DIR = Path(os.getenv("CONFIG_DIR", "/app/config"))

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:devpassword@localhost:5434/sehat")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# Prescriptions: reading the masked photo, fallback, and the checking calls.
# Reader (2026-12-21, product version): two readings at the same time with 3.6 Flash: the main one with high thinking
# (Kaggle modern Indian prescriptions: names 89% right vs 79% without thinking; median 10 s) and a check reading
# without thinking (~4 s). Agreement + the medicine list give the confidence score (read.confidence). Pro is the fallback.
RX_READ_MODEL = os.getenv("RX_READ_MODEL", "gemini-3.6-flash")
RX_READ_THINKING = os.getenv("RX_READ_THINKING", "high")        # main reading (2026-12-21: high = 89% names on Kaggle vs 79%)
RX_CHECK_THINKING = os.getenv("RX_CHECK_THINKING", "minimal")
RX_READ_PROMPT = os.getenv("RX_READ_PROMPT", "v2")          # v2 (default since 2026-12-22): amount / quantity / notations + examples; v1 = December prompt
RX_READ_HINDI = os.getenv("RX_READ_HINDI", "1") == "1"       # 2026-12-23: Hindi instruction rules in prompt v2 (on; AIIMS set 1 unchanged: names 63/64, whole line 61/64)
RX_FALLBACK_MODEL = os.getenv("RX_FALLBACK_MODEL", "gemini-3.1-pro-preview")
RX_CHECK_MODEL = os.getenv("RX_CHECK_MODEL", "gemini-3.5-flash-lite")
RX_DIR = DATA_DIR / "rx"              # per prescription: original.jpg (never sent) and masked.jpg

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")

STATIC_DIR = Path(__file__).parent / "static"

# Deployment (2026-12-23). The document search and chat POC (FEATURES=all) was removed on 2026-12-24.
APP_ENV = os.getenv("APP_ENV", "dev").lower()              # "production": API docs off, required settings checked
PRODUCTION = APP_ENV == "production"
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "15"))      # photos are 0.2-5 MB; Caddy has the same limit


def check_production() -> None:
    """Refuse to start in production without the settings that have no safe default."""
    if not PRODUCTION:
        return
    missing = [k for k, v in (("ADMIN_TOKEN", ADMIN_TOKEN), ("GEMINI_API_KEY", GEMINI_API_KEY),
                              ("DATABASE_URL", os.getenv("DATABASE_URL", ""))) if not v]
    if "devpassword" in DATABASE_URL:
        missing.append("POSTGRES_PASSWORD (the development default is set)")
    if len(ADMIN_TOKEN) < 24 and "ADMIN_TOKEN" not in missing:
        missing.append("ADMIN_TOKEN (use at least 24 random characters)")
    if missing:
        raise SystemExit("Production settings missing: " + ", ".join(missing))
