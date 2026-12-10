"""Structure-aware chunking.

* Split only at headings and block boundaries, never inside a paragraph.
* A list stays with the sentence that introduces it ("... as follows:"); a table is its own chunk.
* Every chunk starts with its heading path, e.g. "Hypertension › What is Hypertension?".
* Numbered sections ("2.1:", "2.2.1.", "3.2 Scope") nest by depth; other headings sit under the
  current numbered section. When the chapter (from the page footer) changes, the path starts afresh,
  so an unnumbered chapter such as "Hypertension" never ends up under "2.4 Overweight".
* Size limit: oversize tables are split by rows (header repeated), long lists by items (intro repeated).
"""
import hashlib
import re

from ..util import word_count

NUMBERED_RE = re.compile(r"^\s*(\d+(?:\.\d+)*)[.):]?\s+\S")
LIST_MARKER_RE = re.compile(r"^(\(?[0-9a-zA-Z]{1,3}[.)]|[-•*–▪●○])\s*")
GLUE_ENDINGS = (":", "：")


def heading_level(text: str) -> tuple[int | None, bool]:
    m = NUMBERED_RE.match(text)
    if m:
        return min(len(m.group(1).split(".")), 4), True
    return None, False


def make_units(blocks: list[dict]) -> list[dict]:
    units, i = [], 0
    while i < len(blocks):
        b = blocks[i]
        if b["type"] == "table":
            units.append({"kind": "table", "blocks": [b]})
            i += 1
        elif b["type"] == "list_item":
            group = []
            while i < len(blocks) and blocks[i]["type"] == "list_item":
                group.append(blocks[i])
                i += 1
            prev = units[-1] if units else None
            if prev and prev["kind"] == "text" and prev["blocks"][-1]["text"].rstrip().endswith(GLUE_ENDINGS):
                prev["blocks"].extend(group)
                prev["kind"] = "list"
            else:
                units.append({"kind": "list", "blocks": group})
        else:
            unit = {"kind": "text", "blocks": [b]}
            if b.get("recovered"):
                unit["standalone"] = True   # text Docling dropped (a box, a label): its own chunk, so it is found
            units.append(unit)
            i += 1
    return units


def render_unit(unit: dict) -> str:
    lines = []
    for b in unit["blocks"]:
        text = b["text"]
        if b["type"] == "list_item" and not LIST_MARKER_RE.match(text):
            text = f"- {text}"
        lines.append(text)
    return "\n".join(lines)


def _split_oversize(unit: dict, max_words: int) -> list[dict]:
    """Split a big table by rows (header repeated) or a long list by items (intro repeated)."""
    if word_count(render_unit(unit)) <= max_words * 1.5:
        return [unit]
    if unit["kind"] == "table":
        b = unit["blocks"][0]
        lines = b["text"].split("\n")
        if len(lines) < 4:
            return [unit]
        header, rows = lines[:2], lines[2:]
        parts, current = [], []
        for row in rows:
            if current and word_count("\n".join(header + current + [row])) > max_words:
                parts.append(current)
                current = []
            current.append(row)
        if current:
            parts.append(current)
        return [{"kind": "table", "blocks": [{**b, "text": "\n".join(header + p)}]} for p in parts]
    if unit["kind"] == "list":
        intro = [x for x in unit["blocks"] if x["type"] != "list_item"]
        items = [x for x in unit["blocks"] if x["type"] == "list_item"]
        if len(items) < 2:
            return [unit]
        parts, current = [], []
        for it in items:
            if current and word_count(render_unit({"blocks": intro + current + [it]})) > max_words:
                parts.append(current)
                current = []
            current.append(it)
        if current:
            parts.append(current)
        return [{"kind": "list", "blocks": intro + p} for p in parts]
    return [unit]


def pack_section(units: list[dict], max_words: int) -> list[list[dict]]:
    expanded = [u2 for u in units for u2 in _split_oversize(u, max_words)]
    groups, current, current_words = [], [], 0

    def flush():
        nonlocal current, current_words
        if current:
            groups.append(current)
        current, current_words = [], 0

    for unit in expanded:
        n = word_count(render_unit(unit))
        if unit.get("standalone"):
            flush()
            groups.append([unit])
            continue
        glued = bool(current) and render_unit(current[-1]).rstrip().endswith(GLUE_ENDINGS)
        if unit["kind"] == "table":
            intro = current.pop() if glued else None
            flush()
            groups.append([intro, unit] if intro else [unit])
            continue
        if current and current_words + n > max_words and not glued:
            flush()
        current.append(unit)
        current_words += n
    flush()
    return groups


def _pages(group: list[dict]) -> list[int]:
    return [b[k] for u in group for b in u["blocks"] for k in ("page", "page_end") if b.get(k) is not None]


def chunk_blocks(blocks: list[dict], title: str, max_words: int) -> list[dict]:
    stack: list[tuple[int, str]] = []        # (level, heading text)
    chapter: str | None = None
    section: list[dict] = []
    out: list[dict] = []

    def path() -> list[str]:
        parts = [chapter] if chapter else []
        for _, text in stack:
            if not parts or text.lower() != parts[-1].lower():
                parts.append(text)
        return parts or [title]

    def flush_section():
        if not section:
            return
        for group in pack_section(make_units(section), max_words):
            body = "\n".join(render_unit(u) for u in group).strip()
            if not body:
                continue
            kinds = {u["kind"] for u in group}
            pages = _pages(group)
            out.append({
                "heading_path": " › ".join(path()),
                "body": body,
                "kind": kinds.pop() if len(kinds) == 1 else "mixed",
                "page_start": min(pages) if pages else None,
                "page_end": max(pages) if pages else None,
                "garbled": any(b.get("garbled") for u in group for b in u["blocks"]),
                "recovered": all(b.get("recovered") for u in group for b in u["blocks"]),
            })
        section.clear()

    # Chapter names come from page footers. A heading with the same text switches the chapter exactly
    # where it starts; chapters whose title never appears as a heading switch at the page instead.
    norm = lambda s: re.sub(r"\W+", " ", s).strip().lower()
    chapter_names = {norm(b["chapter"]): b["chapter"] for b in blocks if b.get("chapter")}
    headed = {norm(b["text"]) for b in blocks if b["type"] == "heading"} & set(chapter_names)

    for b in blocks:
        if b["type"] == "heading" and norm(b["text"]) in chapter_names:
            flush_section()
            chapter = chapter_names[norm(b["text"])]
            stack.clear()
            continue
        if b.get("chapter") and b["chapter"] != chapter and norm(b["chapter"]) not in headed:
            flush_section()
            chapter = b["chapter"]
            stack.clear()
        if b["type"] == "heading":
            flush_section()
            # Numbered sections are levels 1-4 by depth. Unnumbered headings are all level 5: siblings of
            # each other, below the numbered section that is open (a new numbered section closes them).
            level, _numbered = heading_level(b["text"])
            if level is None:
                level = 5
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, b["text"]))
        else:
            section.append(b)
    flush_section()
    return out


def build_records(raw: list[dict], doc_code: str, checksum: str, version: int = 1) -> list[dict]:
    """Stable IDs: same document file + version + heading path + text = same ID. The version is part of the
    ID (since 2026-12-08), so a new version of the same PDF (e.g. other pages skipped) gets its own chunks
    instead of colliding with the live version's; version 1 IDs are unchanged."""
    records, used = [], set()
    for seq, c in enumerate(raw, start=1):
        key = f"{checksum}|{c['heading_path']}|{c['body']}" if version == 1 else f"{checksum}|v{version}|{c['heading_path']}|{c['body']}"
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
        cid, n = f"{doc_code}-{digest}", 2
        while cid in used:
            cid, n = f"{doc_code}-{digest}-{n}", n + 1
        used.add(cid)
        text = f"{c['heading_path']}\n{c['body']}"
        records.append({**c, "id": cid, "seq": seq, "text": text, "word_count": word_count(text)})
    return records
