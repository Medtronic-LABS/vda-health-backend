"""Local report OCR. Ported from src/reports/report-ocr.service.ts. No report bytes or text leave the backend.

Engine mapping (plan: pytesseract, pypdf, Pillow; pypdfium2 added to render scanned PDF pages):
  tesseract.js worker (eng+hin, 4.0.0_best_int, LSTM)  -> pytesseract with the same model files (app/data/tessdata)
  sharp rotate/resize/sharpen/greyscale                -> Pillow (EXIF transpose, lossless 90° turns, LANCZOS,
                                                          sharp's default 3x3 sharpen kernel, L conversion)
  pdf-parse getInfo/getText/getScreenshot              -> pypdf (page count, text layer), pypdfium2 (render)
Line confidence is the mean of the line's word confidences (what Tesseract's line iterator reports, before rounding).
OCR text can still differ slightly from the Node engine; see docs/known-quirks.md.
"""

from __future__ import annotations

import asyncio
import gzip
import io
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_PAGES = 5
MIN_LINE_CONFIDENCE = 85
MAX_RESCUE_ATTEMPTS = 8
MAX_INPUT_PIXELS = 25_000_000
DEADLINE_SECONDS = 120
_TESSDATA_SRC = Path(__file__).resolve().parents[2] / "data" / "tessdata"


class OcrError(Exception):
    pass


@dataclass
class Word:
    text: str
    confidence: float


@dataclass
class RawLine:
    text: str
    confidence: float
    bbox: dict[str, int]
    words: list[Word] = field(default_factory=list)


def normalized(text: str) -> str:
    from app.core.jstext import collapse_ws, js_trim

    return collapse_ws(js_trim(text))


def suspected_reading(line: RawLine) -> bool:
    text = normalized(line.text)
    return (
        len(text) <= 160
        and re.match(r"^[^\W\d_]", text) is not None
        and not re.match(
            r"^(?:interpretation|comments?|notes?|patient|age|pid|date|reported|collected|reference)\b",
            text,
            re.I | re.A,
        )
        and re.search(r"\d", text, re.A) is not None
        and re.search(
            r"(?:mg\s*/|g\s*/|mmol\s*/|mEq\s*/|IU\s*/|U\s*/|/\s*(?:uL|µL)|%|\d\s*[-–]\s*\d)", text, re.I | re.A
        )
        is not None
    )


def strong_line(line: RawLine) -> bool:
    return line.confidence >= MIN_LINE_CONFIDENCE and all(
        w.confidence >= 85 for w in line.words if re.match(r"^\d", w.text, re.A)
    )


def partial_table_measurement(line: RawLine) -> dict[str, Any] | None:
    text = normalized(line.text)
    m = re.match(
        r"^((?:glucose,\s*fasting,?(?:\s*plasma,?)?|fasting blood glucose))\s+(\d+(?:\.\d+)?)"
        r"\s+(?:(?:very\s+)?high|low|normal)"
        r"\s+\d+(?:\.\d+)?\s*[-–]\s*\d+(?:\.\d+)?\s+(mg\s*/\s*dL)$",
        text,
        re.I | re.A,
    )
    if not m:
        return None
    name_words = len(m.group(1).split())
    words = line.words
    value_word = words[name_words] if len(words) > name_words else None
    unit_word = words[-1] if words else None
    if (
        not all(w.confidence >= MIN_LINE_CONFIDENCE for w in words[:name_words])
        or value_word is None
        or value_word.text != m.group(2)
        or value_word.confidence < MIN_LINE_CONFIDENCE
        or unit_word is None
        or unit_word.text != m.group(3)
        or unit_word.confidence < MIN_LINE_CONFIDENCE
    ):
        return None
    return {
        "evidence": f"{m.group(1)} {m.group(2)}",
        "name": re.sub(r",\s*$", "", m.group(1)),
        "value": m.group(2),
        "unit": m.group(3),
        "referenceRange": None,
    }


_NUMBERS = re.compile(r"(?<![^\W\d_])[0-9]+(?:\.[0-9]+)?(?![^\W\d_])")


def _js_round(x: float) -> int:
    import math

    return math.floor(x + 0.5)


class Deadline:
    def __init__(self, seconds: float) -> None:
        self.at = time.monotonic() + seconds

    def check(self) -> None:
        if time.monotonic() > self.at:
            raise OcrError("REPORT_OCR_TIMEOUT")


_tessdata_dir: Path | None = None


def tessdata_dir() -> Path:
    """Decompress the bundled models once into a private temp directory (the old languagePath())."""
    global _tessdata_dir
    if _tessdata_dir is None:
        target = Path(tempfile.gettempdir()) / "vda-report-ocr-models-v1-py"
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        for lang in ("eng", "hin"):
            dest = target / f"{lang}.traineddata"
            if not dest.exists():
                with gzip.open(_TESSDATA_SRC / f"{lang}.traineddata.gz") as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
        _tessdata_dir = target
    return _tessdata_dir


def _recognize(image: Any, psm: int) -> tuple[list[RawLine], float]:
    """worker.recognize(image, {}, {blocks: true}) -> lines in block/paragraph/line order, plus page confidence."""
    import pytesseract

    config = f"--oem 1 --psm {psm} -c user_defined_dpi=300 --tessdata-dir {tessdata_dir()}"
    data = pytesseract.image_to_data(image, lang="eng+hin", config=config, output_type=pytesseract.Output.DICT)
    lines: dict[tuple[int, int, int], RawLine] = {}
    order: list[tuple[int, int, int]] = []
    confs: list[float] = []
    for i, level in enumerate(data["level"]):
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        if level == 4:
            left, top, width, height = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
            lines[key] = RawLine("", 0.0, {"x0": left, "y0": top, "x1": left + width, "y1": top + height})
            order.append(key)
        elif level == 5:
            text = data["text"][i] or ""
            conf = float(data["conf"][i])
            if not text.strip() or conf < 0:
                continue
            lines[key].words.append(Word(text, conf))
            confs.append(conf)
    out = []
    for key in order:
        line = lines[key]
        if not line.words:
            continue
        line.text = " ".join(w.text for w in line.words)
        line.confidence = sum(w.confidence for w in line.words) / len(line.words)
        out.append(line)
    page_conf = float(int(sum(confs) / len(confs))) if confs else 0.0
    return out, page_conf


def _png(image: Any) -> Any:
    from PIL import Image

    buf = io.BytesIO()
    image.save(buf, format="PNG")
    buf.seek(0)
    return Image.open(buf)


def _sharpen(image: Any) -> Any:
    """sharp().sharpen() with no options: vips conv with [-1 -1 -1; -1 32 -1; -1 -1 -1] / 24."""
    from PIL import ImageFilter

    base = image.convert("RGBA" if "A" in image.mode else "RGB") if image.mode not in ("RGB", "RGBA", "L") else image
    return base.filter(ImageFilter.Kernel((3, 3), [-1, -1, -1, -1, 32, -1, -1, -1, -1], scale=24))


def _rescue_line(image: Any, line: RawLine, page: int, angle: int, deadline: Deadline) -> dict[str, Any] | None:
    from PIL import Image

    deadline.check()
    width_px, height_px = image.size
    left = max(0, int(line.bbox["x0"] - 15))
    top = max(0, int(line.bbox["y0"] - 10))
    width = min(width_px - left, int(-(-(line.bbox["x1"] - left + 15) // 1)))
    height = min(height_px - top, int(-(-(line.bbox["y1"] - top + 10) // 1)))
    if width <= 0 or height <= 0 or width * height > 2_000_000:
        return None
    region = image.crop((left, top, left + width, top + height))
    crop = _png(_sharpen(region.resize((width * 2, round(height * 2)), Image.Resampling.LANCZOS)))

    def recognize(img: Any) -> RawLine | None:
        deadline.check()
        lines, _ = _recognize(img, 7)
        return lines[0] if lines else None

    def safe(c: RawLine | None) -> bool:
        return (
            c is not None
            and strong_line(c)
            and not any(re.search(r"[^\W_]", w.text) and w.confidence < 85 for w in c.words)
        )

    original_numbers = _NUMBERS.findall(normalized(line.text))

    def result_line(c: RawLine) -> dict[str, Any]:
        return {
            "text": normalized(c.text),
            "page": page,
            "confidence": _js_round(c.confidence),
            "bbox": line.bbox,
            "rotationDegrees": angle,
        }

    first = recognize(crop)
    if first is not None and safe(first) and normalized(first.text) == normalized(line.text):
        return result_line(first)
    contrast = _png(_sharpen(region.resize((width * 3, round(height * 3)), Image.Resampling.LANCZOS).convert("L")))
    second = recognize(contrast)
    if second is not None and safe(second) and normalized(second.text) == normalized(line.text):
        return result_line(second)
    if (
        first is not None
        and second is not None
        and safe(first)
        and safe(second)
        and normalized(first.text) == normalized(second.text)
        and original_numbers == _NUMBERS.findall(normalized(first.text))
    ):
        return result_line(first)
    recognized = first or second
    if recognized is None or normalized(recognized.text) != normalized(line.text):
        return None
    partial = partial_table_measurement(recognized)
    if not partial:
        return None
    name_words = len(partial["name"].split())
    confidence = _js_round(
        min([w.confidence for w in recognized.words[: name_words + 1]] + [recognized.words[-1].confidence])
    )
    return {
        "text": partial["evidence"],
        "page": page,
        "confidence": confidence,
        "bbox": line.bbox,
        "rotationDegrees": angle,
        "measurement": {
            "name": partial["name"],
            "value": partial["value"],
            "unit": partial["unit"],
            "referenceRange": None,
        },
    }


def pdf_page_count(data: bytes) -> int:
    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(data)).pages)


def assert_pdf_page_limit(data: bytes) -> None:
    if pdf_page_count(data) > MAX_PAGES:
        raise OcrError("REPORT_PDF_PAGE_LIMIT")


def read_pdf_text_layer(data: bytes) -> str:
    """Only a real text layer; never infer evidence from raw PDF bytes. Pages are joined like pdf-parse's getText()
    ("\\n\\n-- N of M --\\n\\n" separators, which the caller strips)."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    total = len(reader.pages)
    if total > MAX_PAGES:
        raise OcrError("REPORT_PDF_PAGE_LIMIT")
    text = ""
    for index, page in enumerate(reader.pages, start=1):
        page_text = page.extract_text() or ""
        text += f"{page_text}\n\n-- {index} of {total} --\n\n" if page_text else f"\n\n-- {index} of {total} --\n\n"
    return text


def _images(data: bytes, mime_type: str, deadline: Deadline) -> Iterator[tuple[int, Any]]:
    from PIL import Image, ImageOps

    if mime_type != "application/pdf":
        Image.MAX_IMAGE_PIXELS = None
        img = Image.open(io.BytesIO(data))
        if img.size[0] * img.size[1] > MAX_INPUT_PIXELS:
            raise OcrError("Input image exceeds pixel limit")
        yield 1, _png(ImageOps.exif_transpose(img))
        return
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        if len(pdf) > MAX_PAGES:
            raise OcrError("REPORT_PDF_PAGE_LIMIT")
        for index in range(len(pdf)):
            deadline.check()
            page = pdf[index]
            scale = 2200 / page.get_width()
            yield index + 1, _png(page.render(scale=scale).to_pil())
    finally:
        pdf.close()


_TURNS = {90: "ROTATE_270", 180: "ROTATE_180", 270: "ROTATE_90"}  # sharp rotate(n) turns clockwise


def _read_sync(data: bytes, mime_type: str) -> dict[str, Any]:
    from PIL import Image

    deadline = Deadline(DEADLINE_SECONDS)
    accepted: list[dict[str, Any]] = []
    has_uncertain = False
    rescue_attempts = MAX_RESCUE_ATTEMPTS
    for page_no, page_image in _images(data, mime_type, deadline):
        candidates: list[dict[str, Any]] = []
        for angle in (0, 90, 180, 270):
            if angle and candidates and candidates[0]["score"] >= 180:
                break
            deadline.check()
            image = page_image if not angle else _png(page_image.transpose(getattr(Image.Transpose, _TURNS[angle])))
            raw_lines, page_conf = _recognize(image, 6)
            strong: list[dict[str, Any]] = [
                {
                    "text": normalized(ln.text),
                    "page": page_no,
                    "confidence": _js_round(ln.confidence),
                    "bbox": ln.bbox,
                    "rotationDegrees": angle,
                }
                for ln in raw_lines
                if strong_line(ln)
            ]
            weak = [ln for ln in raw_lines if suspected_reading(ln) and not strong_line(ln)]
            for ln in weak:
                if rescue_attempts <= 0:
                    break
                rescue_attempts -= 1
                rescued = _rescue_line(image, ln, page_no, angle, deadline)
                if rescued and not any(normalized(s["text"]) == rescued["text"] for s in strong):
                    strong.append(rescued)
            uncertain = any(not any(s["text"] == normalized(ln.text) for s in strong) for ln in weak)
            measurable = [s for s in strong if re.search(r"\d", s["text"], re.A) and re.search("[A-Za-zऀ-ॿ]", s["text"])]
            candidates.append(
                {
                    "score": len(measurable) * 100 + (page_conf if measurable else 0),
                    "lines": strong,
                    "uncertain": uncertain,
                }
            )
        candidates.sort(key=lambda c: -c["score"])
        accepted.extend(candidates[0]["lines"] if candidates else [])
        has_uncertain = has_uncertain or (candidates[0]["uncertain"] if candidates else False)
    return {"lines": accepted[:250], "hasUncertainRows": has_uncertain}


_active_reads = 0


async def read(data: bytes, mime_type: str) -> dict[str, Any]:
    """One OCR read at a time per process (maxConcurrentReads = 1); a second caller gets REPORT_OCR_BUSY."""
    global _active_reads
    if _active_reads >= 1:
        raise OcrError("REPORT_OCR_BUSY")
    _active_reads += 1
    try:
        return await asyncio.wait_for(asyncio.to_thread(_read_sync, data, mime_type), DEADLINE_SECONDS + 5)
    except TimeoutError:
        raise OcrError("REPORT_OCR_TIMEOUT") from None
    finally:
        _active_reads -= 1
