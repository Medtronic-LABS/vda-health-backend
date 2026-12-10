"""Clean parsed blocks: drop page furniture, running headers/footers and page numbers; fix bullet
glyphs that extract as letters; rejoin paragraphs split by a page break; flag garbled text."""
import re
from collections import Counter, defaultdict

from ..util import normalize_text
from .garbled import flag_blocks

TERMINAL = tuple(".!?।:;)")
PAGE_NUMBER_RE = re.compile(r"^(page\s*)?\d{1,4}(\s*(of|/)\s*\d{1,4})?$", re.IGNORECASE)
# Running footers/headers with a page number on one side: "30 | Module for ASHA on ...", "Hypertension | 33"
RUNNING_LINE_RE = re.compile(r"^(\d{1,4}\s*\|\s*.{3,90}|.{3,90}\s*\|\s*\d{1,4})$")
# Bullet symbols from symbol fonts extract as letters ("l Stop the use of tobacco", "y Create awareness").
BULLET_GLYPH_RE = re.compile(r"^[lyn➢•▪●○❖✓]\s+(?=[A-Z0-9(\"'])")


def _running_label(text: str) -> str | None:
    """'Hypertension | 33' -> 'Hypertension'; '30 | Module for ASHA ...' -> 'Module for ASHA ...'."""
    text = normalize_text(text)
    if not RUNNING_LINE_RE.match(text):
        return None
    parts = [p.strip() for p in text.split("|")]
    words = [p for p in parts if p and not p.isdigit()]
    return " | ".join(words) or None


def page_chapters(blocks: list[dict]) -> dict[int, str]:
    """Chapter name per page, read from running headers/footers before they are removed.
    Labels on most pages (the document title) are ignored; the rest name the chapter."""
    labels = defaultdict(set)
    for b in blocks:
        if b.get("page") is not None and b["type"] in ("furniture", "text"):
            label = _running_label(b["text"])
            if label:
                labels[label].add(b["page"])
    if not labels:
        return {}
    all_pages = {b["page"] for b in blocks if b.get("page") is not None}
    chapter_of = {}
    for label, pages in labels.items():
        if len(pages) > 0.4 * len(all_pages):  # the document title, repeated on every other page
            continue
        for p in pages:
            chapter_of[p] = label
    if not chapter_of:
        return {}
    # Pages without their own label (even pages often carry only the document title) belong to the
    # chapter of the nearest earlier labelled page (printed chapters start on a right-hand page);
    # pages before the first label take the first label.
    out, known = {}, sorted(chapter_of)
    for p in sorted(all_pages):
        earlier = [k for k in known if k <= p]
        out[p] = chapter_of[earlier[-1]] if earlier else chapter_of[known[0]]
    return out


def clean_blocks(blocks: list[dict]) -> tuple[list[dict], dict]:
    stats = Counter()
    chapters = page_chapters(blocks)
    if chapters:
        stats["chapters_from_footers"] = len(set(chapters.values()))
    kept = []
    for b in blocks:
        if b["type"] == "furniture":
            stats["headers_footers_removed"] += 1
            continue
        if chapters and b.get("page") in chapters:
            b = {**b, "chapter": chapters[b["page"]]}
        text = normalize_text(b["text"], keep_newlines=(b["type"] == "table"))
        if b["type"] in ("list_item", "text"):
            fixed = BULLET_GLYPH_RE.sub("", text)
            if fixed != text:
                stats["bullet_glyphs_fixed"] += 1
                text = fixed
        if not text:
            continue
        if b["type"] != "table" and (PAGE_NUMBER_RE.match(text) or RUNNING_LINE_RE.match(text)):
            stats["page_numbers_and_running_lines_removed"] += 1
            continue
        kept.append({**b, "text": text})

    # Short lines repeated on many pages are running headers Docling missed.
    pages = {b["page"] for b in kept if b.get("page") is not None}
    if len(pages) >= 4:
        seen_on = defaultdict(set)
        for b in kept:
            if b["type"] != "table" and len(b["text"]) <= 80 and b.get("page") is not None:
                seen_on[b["text"]].add(b["page"])
        repeated = {t for t, ps in seen_on.items() if len(ps) >= 3 and len(ps) >= 0.3 * len(pages)}
        if repeated:
            before = len(kept)
            kept = [b for b in kept if b["type"] == "table" or b["text"] not in repeated]
            stats["repeated_lines_removed"] += before - len(kept)

    merged = []
    for b in kept:
        prev = merged[-1] if merged else None
        if (prev and prev["type"] == "text" and b["type"] == "text"
                and not prev.get("recovered") and not b.get("recovered")
                and prev.get("page_end", prev.get("page")) != b.get("page")
                and not prev["text"].endswith(TERMINAL)):
            prev["text"] = f"{prev['text']} {b['text']}"
            prev["page_end"] = b.get("page")
            stats["paragraphs_merged_across_pages"] += 1
            continue
        merged.append(dict(b))

    for i, reason in flag_blocks(merged).items():
        merged[i]["garbled"] = reason
        stats["garbled_blocks"] += 1
    return merged, dict(stats)
