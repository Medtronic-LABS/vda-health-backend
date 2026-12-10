"""Shared helpers: hashing, JSON files, text normalisation (same for documents and questions)."""
import hashlib
import json
import logging
import re
import unicodedata
from pathlib import Path

log = logging.getLogger("sehat")

HI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")  # Devanagari digits -> 0-9


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def write_jsonl(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def normalize_text(text: str, keep_newlines: bool = False) -> str:
    """Unicode NFC, ASCII digits, tidy whitespace. Applied to passages AND questions so they match."""
    text = unicodedata.normalize("NFC", text)
    text = text.replace("﻿", "").replace("­", "").replace(" ", " ").translate(HI_DIGITS)
    if keep_newlines:
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
        return "\n".join(line for line in lines if line)
    return re.sub(r"\s+", " ", text).strip()


def word_count(text: str) -> int:
    return len(text.split())


def parse_page_ranges(spec: str) -> set[int]:
    """"1-18, 62-64, 71" -> {1..18, 62, 63, 64, 71}. Raises ValueError on bad input."""
    pages = set()
    for part in (spec or "").replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a, b = int(a), int(b)
            if a < 1 or b < a:
                raise ValueError(f"bad page range '{part}'")
            pages.update(range(a, b + 1))
        else:
            if int(part) < 1:
                raise ValueError(f"bad page '{part}'")
            pages.add(int(part))
    return pages
