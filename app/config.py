"""All settings come from environment variables (see .env.example and docker-compose.yml)."""
import os
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data"))
CONFIG_DIR = Path(os.getenv("CONFIG_DIR", "/app/config"))
# Storage layers, one folder per stage (the same layers as the design's S3 prefixes). Every file is
# named <doc_code>-v<version>, so a new version never overwrites the old one.
RAW_DIR = DATA_DIR / "raw"            # original PDFs, kept unchanged
PARSED_DIR = DATA_DIR / "parsed"      # Docling blocks (+ page header/footer lines)
CLEANED_DIR = DATA_DIR / "cleaned"    # cleaned blocks with chapter names, garbled flags
CHUNKS_DIR = DATA_DIR / "chunks"      # passages (one per line)
TAGGED_DIR = DATA_DIR / "tagged"      # passages with tags and quality flags (what is loaded into the DB)
QUALITY_DIR = DATA_DIR / "quality"    # quality report shown to the approver
STAGE_DIRS = (RAW_DIR, PARSED_DIR, CLEANED_DIR, CHUNKS_DIR, TAGGED_DIR, QUALITY_DIR)

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:devpassword@localhost:5434/sehat")

EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-m3")
EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "1024"))
EMBED_BATCH_SIZE = int(os.getenv("EMBED_BATCH_SIZE", "16"))
MAX_SEQ_LENGTH = int(os.getenv("MAX_SEQ_LENGTH", "1024"))

MAX_CHUNK_WORDS = int(os.getenv("MAX_CHUNK_WORDS", "300"))
PARSE_BATCH_PAGES = int(os.getenv("PARSE_BATCH_PAGES", "20"))
OCR_GARBLED_PAGES = os.getenv("OCR_GARBLED_PAGES", "true").lower() == "true"
# Add back text-layer lines that Docling leaves out (boxes, figure labels); see parse.recover_dropped_text
RECOVER_DROPPED_TEXT = os.getenv("RECOVER_DROPPED_TEXT", "true").lower() == "true"
OCR_LANGS = [x.strip() for x in os.getenv("OCR_LANGS", "en").split(",") if x.strip()]

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").lower()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "60"))
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "600"))
LLM_RETRIES = int(os.getenv("LLM_RETRIES", "2"))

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

TOP_K = int(os.getenv("TOP_K", "8"))
MIN_SCORE = float(os.getenv("MIN_SCORE", "0.35"))
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")

HISTORY_DAYS = int(os.getenv("HISTORY_DAYS", "7"))              # chat history shown to the patient
FOLLOWUP_WINDOW_MIN = int(os.getenv("FOLLOWUP_WINDOW_MIN", "30"))  # earlier turns count as context only this long
FOLLOWUP_TURNS = 3

STATIC_DIR = Path(__file__).parent / "static"

# Deployment (2026-12-23). FEATURES=rx runs the prescription product only (pilot): no document pipeline, chat or
# BGE-M3 model is imported (app/main_rx.py); FEATURES=all is the full POC (app/main.py). app/asgi.py picks one.
FEATURES = os.getenv("FEATURES", "all").lower()
RAG_ENABLED = FEATURES != "rx"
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
