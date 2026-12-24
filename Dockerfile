# VDA backend (FastAPI). Same role, port and layout as the earlier NestJS image: build with `docker compose up -d --build app`.

# Base Build Stage: install the Python dependencies into a virtual environment
FROM python:3.12-slim-trixie AS builder

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv

WORKDIR /srv

COPY backend-fastapi/pyproject.toml backend-fastapi/uv.lock ./

RUN uv sync --frozen --no-dev --no-group parity --no-install-project

# Production Stage
FROM python:3.12-slim-trixie

# Report and prescription OCR: Tesseract 5 (Debian trixie ships 5.5, the version parity was measured with). The
# eng/hin models are bundled in app/data/tessdata, so no tesseract-ocr-<lang> packages are needed.
# libglib2.0-0: OpenCV (headless) for the prescription module's privacy gateway.
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/srv/.venv/bin:$PATH"

WORKDIR /srv

COPY --from=builder /srv/.venv ./.venv
COPY backend-fastapi/app ./app
COPY backend-fastapi/alembic ./alembic
COPY backend-fastapi/alembic.ini ./

# Prescription module (app/modules/rx): download both OCR models (English and Devanagari) now, so masking patient
# details never needs the internet at run time; the last part checks the Devanagari model is there.
RUN python -c "import numpy as np, cv2; from rapidocr import RapidOCR, LangRec, OCRVersion, ModelType; img = np.full((120, 600, 3), 255, np.uint8); cv2.putText(img, 'Name Address 2026', (10, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3); RapidOCR()(img); RapidOCR(params={'Rec.lang_type': LangRec.DEVANAGARI, 'Rec.ocr_version': OCRVersion.PPOCRV5, 'Rec.model_type': ModelType.MOBILE})(img)" \
    && ls /srv/.venv/lib/python3.12/site-packages/rapidocr/models/ | grep -q devanagari_PP-OCRv5_rec_mobile.onnx

RUN useradd --system --uid 10001 vda && chown -R vda /srv
# Commit shown by GET /api/v1/health/version; passed by docker-compose.yml from the GIT_COMMIT variable.
ARG GIT_COMMIT=unknown
ENV GIT_COMMIT=$GIT_COMMIT
USER vda

EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/api/v1/health/liveness' % os.environ.get('PORT', '3000')).status==200 else 1)"

# PORT from .env, 3000 by default (as the NestJS backend).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-3000}\" --no-access-log"]
