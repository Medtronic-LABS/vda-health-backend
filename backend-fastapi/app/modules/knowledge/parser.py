"""Document parsing, ported from src/knowledge/ingestion/multi-format-parser.service.ts.

Known difference (tracked for parity check 5): PDF text comes from pypdf here and from pdf-parse (pdf.js) in the old
backend; their whitespace and line breaks differ, so chunk text can differ even when the words are the same.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
from typing import Any

from app.core.errors import bad_request
from app.core.jsjson import js_stringify

logger = logging.getLogger("MultiFormatParserService")
MAX_BYTES = 20 * 1024 * 1024
_PRINTABLE = re.compile(r"[^\x20-\x7E\n\r\tऀ-ॿ]")


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception:
        raw = data[:100000].decode("utf-8", "replace")
        matches = re.findall(r"\(([^()]+)\)", raw)
        if matches:
            return " ".join(matches)
        printable = _PRINTABLE.sub(" ", raw)
        if len(printable.strip()) > 20:
            return printable
        raise


def _docx_text(data: bytes) -> str:
    try:
        import mammoth

        return str(mammoth.extract_raw_text(io.BytesIO(data)).value)
    except Exception:
        raw = data.decode("utf-8", "replace")
        matches = re.findall(r"<w:t[^>]*>(.*?)</w:t>", raw)
        if matches:
            return " ".join(re.sub(r"<[^>]+>", "", m) for m in matches)
        printable = _PRINTABLE.sub(" ", raw)
        if len(printable.strip()) > 20:
            return printable
        raise


def _json_text(data: bytes) -> str:
    parsed = json.loads(data.decode("utf-8"))
    if isinstance(parsed, str):
        return parsed
    if isinstance(parsed, list):
        return "\n".join(js_stringify(i) if isinstance(i, dict | list) or i is None else str(i) for i in parsed)
    return json.dumps(parsed, indent=2, ensure_ascii=False)


def _csv_text(data: bytes) -> str:
    lines = re.split(r"\r?\n", data.decode("utf-8", "replace"))
    return "\n".join(" | ".join(line.split(",")) for line in lines if " | ".join(line.split(",")).strip())


def parse_document(data: bytes, filename: str, mime_type: str | None = None) -> dict[str, Any]:
    if not data:
        raise bad_request("Empty document buffer provided.")
    if len(data) > MAX_BYTES:
        raise bad_request("Knowledge document exceeds the 20 MB upload limit.")
    checksum = hashlib.sha256(data).hexdigest()
    ext = (filename.split(".")[-1] if "." in filename else filename).lower()
    file_type = ext
    try:
        if ext == "pdf" or mime_type == "application/pdf":
            file_type, content = "pdf", _pdf_text(data)
        elif ext == "docx" or mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            file_type, content = "docx", _docx_text(data)
        elif ext in ("txt", "text"):
            file_type, content = "txt", data.decode("utf-8", "replace")
        elif ext in ("md", "markdown"):
            file_type, content = "markdown", data.decode("utf-8", "replace")
        elif ext == "json" or mime_type == "application/json":
            file_type, content = "json", _json_text(data)
        elif ext == "csv" or mime_type == "text/csv":
            file_type, content = "csv", _csv_text(data)
        else:
            raise bad_request(f"Unsupported knowledge document type: {ext or mime_type or 'unknown'}")
    except Exception as exc:
        msg = exc.message if hasattr(exc, "message") else str(exc)
        logger.error("Failed to parse document %s: %s", filename, msg)
        raise bad_request(f"Document parsing failed: {msg}") from None
    clean = content.strip()
    if not clean:
        raise bad_request(f"No readable text content extracted from {filename}")
    title = re.sub(r"[-_]", " ", re.sub(r"\.[^/.]+$", "", filename))
    return {
        "title": title,
        "content": clean,
        "checksum": checksum,
        "fileType": file_type,
        "metadata": {"originalFilename": filename, "byteSize": len(data), "extractedLength": len(clean)},
    }
