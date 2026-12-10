"""Parse a PDF with Docling into a flat list of blocks (heading, text, list_item, table, note, furniture).

Large PDFs are parsed a few pages at a time to keep memory low; pages whose text layer is garbled
(broken font encoding) are re-read with full-page OCR. Pages listed in skip_pages are left out.
"""
import gc
import re

from .. import config
from ..util import log
from .garbled import garbled_pages

LABEL_MAP = {
    "title": "heading", "section_header": "heading", "list_item": "list_item", "text": "text",
    "paragraph": "text", "formula": "text", "caption": "note", "footnote": "note",
    "page_header": "furniture", "page_footer": "furniture", "document_index": "furniture",
}


def _converter(full_page_ocr: bool = False):
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    opts = PdfPipelineOptions()
    opts.do_ocr = full_page_ocr
    opts.do_table_structure = True
    if full_page_ocr:
        opts.ocr_options.force_full_page_ocr = True
        try:
            opts.ocr_options.lang = config.OCR_LANGS
        except AttributeError:
            pass
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})


def _label(item) -> str:
    label = getattr(item, "label", "")
    return str(getattr(label, "value", label)).lower()


def _blocks(doc) -> list[dict]:
    out = []
    for item, _depth in doc.iterate_items():
        label = _label(item)
        prov = getattr(item, "prov", None) or []
        page = prov[0].page_no if prov else None
        if label == "table":
            try:
                md = item.export_to_markdown(doc=doc)
            except TypeError:
                md = item.export_to_markdown()
            if (md or "").strip():
                out.append({"type": "table", "text": md.strip(), "page": page})
            continue
        btype = LABEL_MAP.get(label)
        text = (getattr(item, "text", "") or "").strip()
        if btype and text:
            block = {"type": btype, "text": text, "page": page}
            if btype == "heading":
                block["level"] = 0 if label == "title" else int(getattr(item, "level", 1) or 1)
            out.append(block)
    return out


def _ranges(pages: list[int], size: int) -> list[tuple[int, int]]:
    """Consecutive runs of the wanted pages, at most `size` pages each."""
    runs, start, prev = [], None, None
    for p in pages:
        if start is None:
            start = prev = p
        elif p == prev + 1 and p - start < size:
            prev = p
        else:
            runs.append((start, prev))
            start = prev = p
    if start is not None:
        runs.append((start, prev))
    return runs


def edge_lines(path, pages: list[int]) -> list[dict]:
    """First and last two lines of each page, straight from the PDF text layer. Docling drops page
    headers/footers, but they name the chapter ("Hypertension | 33"); clean.py reads them and removes them."""
    import pypdfium2 as pdfium
    out = []
    pdf = pdfium.PdfDocument(str(path))
    try:
        for p in pages:
            lines = [l.strip() for l in pdf[p - 1].get_textpage().get_text_range().replace("\r", "").split("\n")
                     if l.strip()]
            for line in dict.fromkeys(lines[:2] + lines[-2:]):
                out.append({"type": "furniture", "text": line, "page": p})
    finally:
        pdf.close()
    return out


TERMINAL = tuple("।.?!:;")
BULLET_START = ("•", "▪", "●", "➢", "-")
HEADING_MAX_WORDS, HEADING_MAX_CHARS = 8, 70
WRAP_SHARE = 0.5          # a line at least half as long as the page's longest line was wrapped
# A heading may start with a dotted section number ("4.3", "1.2.3."), not with a quantity ("80 सेंटीमीटर",
# "25 mg") or a single list number ("2. उच्च रक्तचाप के लिए दवाएं" is a numbered list item).
SECTION_NUMBER_RE = re.compile(r"^\d{1,2}(\.\d{1,2})+\.?\s")
LEADING_NUMBER_RE = re.compile(r"^\d")
# Chapters and annexes start a new heading path (the chunker's "chapter"): "अध्याय 4 ...", "अनुलग्नक 1ः ...".
CHAPTER_RE = re.compile(r"^(अध्याय|अनुलग्नक|संलग्नक|chapter|annex(ure)?)\b", re.IGNORECASE)
ROMAN_PAGE_RE = re.compile(r"^[ivxlc]{1,6}$", re.IGNORECASE)


def load_text_pages(path) -> list[dict]:
    """Converted text, one entry per PDF page: [{"page": 1, "text": "..."}, ...] (e.g. a Hindi module in
    an old font, converted to Unicode by tools/hindi_extract.py and checked by a reviewer)."""
    return load_text_pages_bytes(path.read_bytes())


def load_text_pages_bytes(data: bytes) -> list[dict]:
    import json
    try:
        pages = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"not a UTF-8 JSON file ({exc})")
    if not pages or not isinstance(pages, list) or not all(
            isinstance(p, dict) and isinstance(p.get("page"), int) and isinstance(p.get("text"), str) for p in pages):
        raise ValueError('expected a list of {"page": <number>, "text": "..."}')
    return pages


def _is_heading(line: str, nxt: str | None, width: int) -> bool:
    """A short line without sentence punctuation, followed by real text (a paragraph, a sentence or a list).
    Runs of short lines are table cells or figure labels, not headings."""
    if len(line.split()) > HEADING_MAX_WORDS or len(line) > HEADING_MAX_CHARS or line.endswith(tuple("।.,;:")):
        return False
    if LEADING_NUMBER_RE.match(line) and not SECTION_NUMBER_RE.match(line):
        return False
    if not re.search(r"[A-Za-zऀ-ॿ]{2,}", line) or nxt is None:
        return False
    if CHAPTER_RE.match(line):
        return True
    return nxt.startswith(BULLET_START) or len(nxt) >= WRAP_SHARE * width or nxt.endswith(TERMINAL)


def text_blocks(page: int, text: str) -> list[dict]:
    """Lines of one page -> blocks. PDF text wraps every line, so lines are joined into paragraphs until
    one ends a sentence; a line starting with a bullet starts a list item; a short line without sentence
    punctuation after a finished paragraph is a heading. Running headers ("Hypertension | 33") and page
    numbers stay single lines, so clean.py can read the chapter name from them and remove them."""
    from .clean import PAGE_NUMBER_RE, RUNNING_LINE_RE
    lines = [l.strip() for l in text.replace("\r", "").split("\n") if l.strip()]
    width = max((len(l) for l in lines), default=0)
    blocks, open_block, prev_len = [], None, 0
    for i, line in enumerate(lines):
        wrapped = prev_len >= WRAP_SHARE * width   # the previous line ran to the margin, so the text goes on
        prev_len = len(line)
        if ROMAN_PAGE_RE.match(line):          # front-matter page number ("xi")
            continue
        standalone = PAGE_NUMBER_RE.match(line) or RUNNING_LINE_RE.match(line)
        if standalone:
            blocks.append({"type": "text", "text": line, "page": page})
            open_block = None
            continue
        if line.startswith(BULLET_START):
            open_block = {"type": "list_item", "text": line.lstrip("".join(BULLET_START)).strip(), "page": page}
            blocks.append(open_block)
        elif open_block is not None and wrapped and not open_block["text"].endswith(TERMINAL):
            open_block["text"] += " " + line       # the paragraph or list item continues on this line
        elif _is_heading(line, lines[i + 1] if i + 1 < len(lines) else None, width):
            block = {"type": "heading", "text": line, "page": page, "level": 1}
            if CHAPTER_RE.match(line):
                nxt = lines[i + 1] if i + 1 < len(lines) else ""
                if len(line.split()) <= 2 and nxt and len(nxt.split()) <= HEADING_MAX_WORDS and not nxt.endswith(TERMINAL):
                    line = f"{line}: {nxt}"          # "अध्याय 3" + its title on the next line
                block["starts_chapter"] = line
            blocks.append(block)
            open_block = None
        else:
            open_block = {"type": "text", "text": line, "page": page}
            blocks.append(open_block)
    return blocks


def parse_text(path, skip: set[int], progress=None) -> list[dict]:
    """The converted-text alternative to parse_pdf: same block format, no Docling or OCR."""
    progress = progress or (lambda *a: None)
    pages = [p for p in load_text_pages(path) if p["page"] not in skip]
    progress("read", 0, len(pages))
    blocks, chapter = [], None
    for i, p in enumerate(pages, start=1):
        for b in text_blocks(p["page"], p["text"]):
            chapter = b.pop("starts_chapter", chapter)
            if chapter:
                b["chapter"] = chapter   # clean.py replaces it when page footers name the chapter
            blocks.append(b)
        if i % 20 == 0 or i == len(pages):
            progress("read", i, len(pages))
    return blocks


def parse_pdf(path, page_count: int, skip: set[int], progress=None) -> tuple[list[dict], list[int]]:
    """Returns (blocks, pages re-read with OCR). Page header/footer lines are added as furniture blocks.
    progress(stage, done, total) is called after each page batch and each OCR page (admin progress bar)."""
    progress = progress or (lambda *a: None)
    wanted = [p for p in range(1, page_count + 1) if p not in skip]
    progress("read", 0, len(wanted))
    converter = _converter()
    blocks, read = [], 0
    for start, end in _ranges(wanted, max(config.PARSE_BATCH_PAGES, 1)):
        log.info("[parse] pages %d-%d of %d", start, end, page_count)
        batch = _blocks(converter.convert(str(path), page_range=(start, end)).document)
        if start > 1 and any(b["page"] is not None and b["page"] < start for b in batch):
            for b in batch:  # some Docling versions number each batch from 1
                if b["page"] is not None:
                    b["page"] += start - 1
        blocks.extend(batch)
        read += sum(1 for p in wanted if start <= p <= end)
        progress("read", read, len(wanted))
        gc.collect()

    ocr_pages = []
    if config.OCR_GARBLED_PAGES:
        ocr_pages = garbled_pages([b for b in blocks if b["type"] != "furniture"])
        if ocr_pages:
            log.info("[parse] garbled text on pages %s: re-reading them with OCR", ocr_pages)
            ocr = _converter(full_page_ocr=True)
            replacement = {}
            for i, p in enumerate(ocr_pages):
                progress("ocr", i, len(ocr_pages))
                page_blocks = _blocks(ocr.convert(str(path), page_range=(p, p)).document)
                for b in page_blocks:
                    b["page"] = p
                replacement[p] = page_blocks
            out, done = [], set()
            for b in blocks:
                p = b.get("page")
                if p in replacement:
                    if p not in done:
                        out.extend(replacement[p])
                        done.add(p)
                    continue
                out.append(b)
            blocks = out
    if config.RECOVER_DROPPED_TEXT:
        blocks, _stats = recover_dropped_text(path, blocks, [p for p in wanted if p not in ocr_pages])
    return edge_lines(path, wanted) + blocks, ocr_pages


# ---------------------------------------------------------------- text that Docling drops
# Docling treats some boxes and figure labels as pictures and leaves their text out, although the PDF's text
# layer has it (e.g. ASHA module p.33: "Less than or equal to 80 cm in women"). Each text-layer line is looked
# up in the text of Docling's blocks on the same page (letters and digits only, so spacing, bullets and table
# pipes do not matter). Consecutive lines that are not there are added back as one "text" block, marked
# recovered=True, after the block that holds the line before them. Pages re-read with OCR are left alone
# (their text layer is garbled).
RECOVER_MIN_LINE = 8      # shorter lines ("in men", "25") are too common to look up; they join a run instead
RECOVER_MIN_RUN = 15      # a recovered passage needs at least this many letters/digits


LIST_MARKER_RE = re.compile(r"^\s*(\(?[0-9]{1,3}[.)]|\(?[a-zA-Z][.)]|\(?[ivxl]{1,6}\)|[lyn•▪●○➢✓-])\s+")


def _alnum(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _line_key(line: str) -> str:
    """A text-layer line for lookup: without the list number or bullet glyph Docling leaves out."""
    return _alnum(LIST_MARKER_RE.sub("", line))


def recover_dropped_text(path, blocks: list[dict], pages: list[int]) -> tuple[list[dict], dict]:
    import pypdfium2 as pdfium
    from .clean import PAGE_NUMBER_RE, RUNNING_LINE_RE
    from .garbled import garbled_reason
    by_page: dict[int, list[int]] = {}
    for i, b in enumerate(blocks):
        if b.get("page") is not None:
            by_page.setdefault(b["page"], []).append(i)
    inserts: dict[int, list[dict]] = {}   # block index -> recovered blocks to add after it (-1-page: page start)
    stats = {"pages_checked": 0, "lines": 0, "lines_missing": 0, "passages_recovered": 0, "chars_recovered": 0}
    pdf = pdfium.PdfDocument(str(path))
    try:
        for p in pages:
            idx = by_page.get(p, [])
            norm = [_alnum(blocks[i]["text"]) for i in idx]
            # a paragraph running over a page break is filed by Docling under the page where it starts
            page_text = "".join(_alnum(blocks[i]["text"]) for q in (p - 1, p, p + 1) for i in by_page.get(q, []))
            lines = [l.strip() for l in pdf[p - 1].get_textpage().get_text_range().replace("\r", "").split("\n")]
            lines = [l for l in lines if l]
            edges = set(lines[:2] + lines[-2:])   # page header/footer: added as furniture by edge_lines
            stats["pages_checked"] += 1
            run, after, last_covered = [], None, None

            def flush():
                nonlocal run
                while run and len(_alnum(run[0])) < RECOVER_MIN_LINE:   # leading short lines belong elsewhere
                    run.pop(0)
                text = re.sub(r"\s+", " ", " ".join(run)).strip()
                run = []
                if (len(_alnum(text)) < RECOVER_MIN_RUN or PAGE_NUMBER_RE.match(text) or RUNNING_LINE_RE.match(text)
                        or garbled_reason(text) or text.endswith(":")):
                    return
                key = after if after is not None else -1 - p
                inserts.setdefault(key, []).append({"type": "text", "text": text, "page": p, "recovered": True})
                stats["passages_recovered"] += 1
                stats["chars_recovered"] += len(text)

            for line in lines:
                a = _line_key(line)
                if not a:
                    continue
                stats["lines"] += 1
                if len(a) < RECOVER_MIN_LINE:
                    if run or a not in page_text:
                        run.append(line)
                    continue
                if a in page_text or line in edges:
                    if run and any(len(_alnum(x)) >= RECOVER_MIN_LINE for x in run):
                        flush()
                    run = []
                    last_covered = a
                    after = next((i for i, n in zip(idx, norm) if a in n), after)
                else:
                    stats["lines_missing"] += 1
                    if not run:
                        after = next((i for i, n in zip(idx, norm) if last_covered and last_covered in n), after)
                    run.append(line)
            if run and any(len(_alnum(x)) >= RECOVER_MIN_LINE for x in run):
                flush()
    finally:
        pdf.close()
    if not inserts:
        return blocks, stats
    out = []
    first_of_page = {idx[0]: p for p, idx in by_page.items() if idx}
    for i, b in enumerate(blocks):
        if i in first_of_page:
            out.extend(inserts.get(-1 - first_of_page[i], []))
        out.append(b)
        out.extend(inserts.get(i, []))
    for p in pages:                       # pages where Docling found no block at all
        if p not in by_page:
            out.extend(inserts.get(-1 - p, []))
    return out, stats
