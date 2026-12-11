"""Sentence-aware chunking. Ported from src/knowledge/ingestion/document-chunker.service.ts."""

from __future__ import annotations

import logging
import re
from typing import Any

from app.core.jstext import js_trim

logger = logging.getLogger("DocumentChunkerService")
# JS: text.split(/(?<=[.!?।\n])\s+/) — \s is Unicode whitespace in JS.
_SPLIT = re.compile(r"(?<=[.!?।\n])[\t\n\x0b\x0c\r    -     　﻿]+")


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def _utf16_slices(text: str, size: int) -> list[str]:
    """text.substring(i, i + size) for i in steps of size, counted in UTF-16 code units."""
    units = text.encode("utf-16-le")
    out = []
    for i in range(0, len(units), size * 2):
        out.append(units[i : i + size * 2].decode("utf-16-le", errors="surrogatepass"))
    return out


def build_chunk_payload(doc: dict[str, Any], content: str, chunk_index: int) -> dict[str, Any]:
    return {
        "chunkIndex": chunk_index,
        "content": content,
        "language": doc.get("language"),
        "domain": doc.get("domain"),
        "category": doc.get("category"),
        "role": doc.get("role"),
        "state": doc.get("state"),
        "district": doc.get("district"),
        "source": doc.get("source"),
        "documentVersion": doc.get("version"),
        "metadata": {"documentId": doc.get("id"), "documentTitle": doc.get("title"), "chunkIndex": chunk_index},
    }


def chunk_document(doc: dict[str, Any], max_chunk_length: int = 1200) -> list[dict[str, Any]]:
    """`doc` carries the entity fields under their JSON names plus `content`."""
    text = doc.get("content") or doc.get("description") or ""
    if not js_trim(text):
        return []
    sentences = [js_trim(s) for s in _SPLIT.split(text)]
    sentences = [s for s in sentences if _utf16_len(s) > 0]
    chunks: list[dict[str, Any]] = []
    current = ""
    index = 0
    for sentence in sentences:
        if _utf16_len(current + " " + sentence) > max_chunk_length:
            if _utf16_len(js_trim(current)) > 0:
                chunks.append(build_chunk_payload(doc, js_trim(current), index))
                index += 1
                current = sentence
            else:
                for sub in _utf16_slices(sentence, max_chunk_length):
                    chunks.append(build_chunk_payload(doc, js_trim(sub), index))
                    index += 1
                current = ""
        else:
            current = f"{current} {sentence}" if current else sentence
    if _utf16_len(js_trim(current)) > 0:
        chunks.append(build_chunk_payload(doc, js_trim(current), index))
    logger.info("Document [%s] split into %s chunks (maxLen=%s)", doc.get("title"), len(chunks), max_chunk_length)
    return chunks
