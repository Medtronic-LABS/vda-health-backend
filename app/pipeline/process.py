"""Process one uploaded document: parse -> clean -> chunk -> tag -> quality checks.

Runs in a separate process (see worker.py) so Docling's memory is released after each document.
Each stage writes to its own layer (data/parsed, cleaned, chunks, tagged, quality), file <doc_code>-v<version>.
"""
import time

from .. import config
from ..util import log, parse_page_ranges, write_json, write_jsonl
from . import chunk, clean, parse, quality, tag


def run(doc: dict, job_id: int | None = None) -> dict:
    from ..progress import Progress
    progress = Progress(job_id)
    started = time.time()
    path = config.RAW_DIR / doc["file_name"]
    name = f"{doc['doc_code']}-v{doc['version']}"
    skip = parse_page_ranges(doc.get("skip_pages") or "")

    text_path = config.RAW_DIR / doc["text_file"] if doc.get("text_file") else None   # converted text (optional)
    if text_path is not None:
        blocks, ocr_pages = parse.parse_text(text_path, skip, progress), []
    else:
        blocks, ocr_pages = parse.parse_pdf(path, doc["page_count"], skip, progress)
    write_json(config.PARSED_DIR / f"{name}.json",
               {"source": "converted_text" if text_path is not None else "pdf", "ocr_pages": ocr_pages, "blocks": blocks})

    progress("clean")
    cleaned, clean_stats = clean.clean_blocks(blocks)
    write_json(config.CLEANED_DIR / f"{name}.json", {"stats": clean_stats, "blocks": cleaned})

    progress("chunk")
    raw = chunk.chunk_blocks(cleaned, doc["title"], config.MAX_CHUNK_WORDS)
    records = chunk.build_records(raw, doc["doc_code"], doc["checksum"], doc["version"])
    write_jsonl(config.CHUNKS_DIR / f"{name}.jsonl", records)
    progress("tag")
    rules = tag.load_rules()
    for r in records:
        r["metadata"] = tag.tag(r, rules)
    progress("quality")
    records, report = quality.check(records, config.MAX_CHUNK_WORDS)
    report.update({
        "pages_total": doc["page_count"],
        "pages_skipped": len(skip),
        "pages_ocr": ocr_pages,
        "text_source": "converted_text" if text_path is not None else "pdf",
        "cleaning": clean_stats,
        "seconds": round(time.time() - started),
    })
    write_jsonl(config.TAGGED_DIR / f"{name}.jsonl", records)
    write_json(config.QUALITY_DIR / f"{name}.json", report)
    log.info("[process] %s v%s: %d passages (%d excluded) in %ss", doc["doc_code"], doc["version"],
             report["passages_total"], report["passages_excluded"], report["seconds"])
    return {"records": records, "report": report}
