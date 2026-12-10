FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app \
    DATA_DIR=/app/data \
    CONFIG_DIR=/app/config

# System libraries Docling's PDF/image stack needs
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Exact versions come from requirements.lock, so documents are parsed the same way on every machine.
# CPU-only PyTorch first, at the locked version: avoids several GB of CUDA libraries.
COPY requirements.txt requirements.lock ./
RUN pip install $(grep -E '^(torch|torchvision)==' requirements.lock) --index-url https://download.pytorch.org/whl/cpu
RUN pip install -r requirements.txt -c requirements.lock

COPY app/ app/
COPY config/ config/

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
