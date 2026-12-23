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

# Privacy gateway (prescription photos): RapidOCR comes with the requirements; it needs onnxruntime to run, and the
# Devanagari model is downloaded here once, so masking works offline. RapidOCR loads a recognition model only when it
# reads text, so both engines read a small drawn image; the last line checks the model file is there.
RUN pip install "onnxruntime==1.32.0"  && python -c "import numpy as np, cv2; from rapidocr import RapidOCR, LangRec, OCRVersion, ModelType; img = np.full((120, 600, 3), 255, np.uint8); cv2.putText(img, 'Name Address 2026', (10, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3); RapidOCR()(img); RapidOCR(params={'Rec.lang_type': LangRec.DEVANAGARI, 'Rec.ocr_version': OCRVersion.PPOCRV5, 'Rec.model_type': ModelType.MOBILE})(img)"  && ls /usr/local/lib/python3.11/site-packages/rapidocr/models/ | grep -q devanagari_PP-OCRv5_rec_mobile.onnx

COPY app/ app/
COPY config/ config/

CMD ["uvicorn", "app.asgi:app", "--host", "0.0.0.0", "--port", "8000"]
