"""Build a Word document for a Hindi reader to check the Kruti Dev -> Unicode conversion.

Each sample page: the original PDF page as an image (left) and the converted text (right); words the
automatic check finds suspicious are highlighted. Pages: a spread across the document plus pages with
suspicious words.
Usage: python tools/hindi_review.py <out.docx> <pdf> [<pdf> ...]   (converted JSON next to the PDFs in converted/)
"""
import io
import json
import os
import re
import sys

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
import pypdfium2 as pdfium

sys.path.insert(0, os.path.dirname(__file__))
import krutidev  # noqa: E402

PER_DOC = 10
HINDI_FONT = "Nirmala UI"  # standard Hindi font on Windows; Word falls back to Mangal / Kokila


def suspicious(word: str) -> bool:
    core = word.strip(".,;:!?()[]{}'\"‘’“”।-•")
    if not re.search("[ऀ-ॿ]", core):
        return False
    cleaned = re.sub("[ािीुूृॅेैॉोौ][ंँ]", "", core.replace("़", ""))
    return bool(krutidev.SUSPICIOUS.search(" " + cleaned))


def pick_pages(pages: list[dict]) -> list[int]:
    content = [p["page"] for p in pages if len(re.findall("[ऀ-ॿ]", p["text"])) > 400]
    flagged = [p["page"] for p in pages if any(suspicious(w) for w in p["text"].split())]
    chosen = flagged[:4]
    step = max(1, len(content) // (PER_DOC - len(chosen) + 1))
    for pg in content[step // 2::step]:
        if len(chosen) >= PER_DOC:
            break
        if pg not in chosen:
            chosen.append(pg)
    return sorted(chosen)


def hindi_run(par, text, size=10.5, highlight=False, bold=False):
    run = par.add_run(text)
    run.font.size = Pt(size)
    run.bold = bold
    rpr = run._r.get_or_add_rPr()
    fonts = rpr.get_or_add_rFonts()
    for attr in ("w:ascii", "w:hAnsi", "w:cs"):
        fonts.set(qn(attr), HINDI_FONT)
    sz_cs = rpr.makeelement(qn("w:szCs"), {qn("w:val"): str(int(size * 2))})
    rpr.append(sz_cs)
    if highlight:
        run.font.highlight_color = WD_COLOR_INDEX.YELLOW
    return run


def main(out, pdfs):
    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = Cm(29.7), Cm(21.0)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Cm(1.5))
    doc.styles["Normal"].font.name = "Arial"
    doc.styles["Normal"].font.size = Pt(11)

    h = doc.add_heading("Hindi documents: conversion check", 0)
    p = doc.add_paragraph()
    p.add_run("For: Dr. Garima.  Time needed: about 20–30 minutes.").bold = True
    doc.add_paragraph(
        "The Hindi ASHA NCD module and the Hindi MPW NCD module are in an old Hindi font (Kruti Dev). "
        "Computers cannot read that text as Hindi, so the assistant cannot search it. We converted both "
        "documents to standard Hindi text. This document shows sample pages so you can check that the "
        "converted words are the same as the original.")
    doc.add_heading("How to check each page", 2)
    for line in [
        "Left: the original page. Right: our converted text.",
        "Read the converted text and compare the words with the original. Words in yellow are the ones "
        "our automatic check thinks may be wrong: please look at them first.",
        "Mark any word that is different (a Word comment, or circle it on paper). If the page is correct, "
        "tick the box at the top of the page.",
        "Please check only the words. The order of boxes, tables and page headers may differ from the "
        "original layout; that does not matter.",
        "You do not need to check medical content: these are the official modules.",
    ]:
        doc.add_paragraph(line, style="List Bullet")

    for pdf_path in pdfs:
        name = os.path.splitext(os.path.basename(pdf_path))[0]
        conv = os.path.join(os.path.dirname(pdf_path), "converted", name + ".json")
        pages = json.load(open(conv, encoding="utf-8"))
        by_no = {p["page"]: p for p in pages}
        pdf = pdfium.PdfDocument(pdf_path)
        for pg in pick_pages(pages):
            doc.add_page_break()
            title = doc.add_paragraph()
            r = title.add_run(f"{name}  ·  PDF page {pg} of {len(pages)}")
            r.bold, r.font.size, r.font.color.rgb = True, Pt(12), RGBColor(0x1F, 0x3A, 0x5F)
            title.add_run("      ☐ Correct    ☐ Some words differ (marked)").font.size = Pt(10)
            table = doc.add_table(rows=1, cols=2)
            table.style = "Table Grid"
            left, right = table.rows[0].cells
            left.width, right.width = Cm(12.5), Cm(14.0)
            img = pdf[pg - 1].render(scale=1.4).to_pil()
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            buf.seek(0)
            left.paragraphs[0].add_run().add_picture(buf, width=Cm(12.0))
            text = re.sub(r"\n{3,}", "\n\n", by_no[pg]["text"]).strip()
            par = right.paragraphs[0]
            par.paragraph_format.space_after = Pt(0)
            for i, line in enumerate(text.split("\n")):
                if i:
                    par = right.add_paragraph()
                    par.paragraph_format.space_after = Pt(0)
                for j, word in enumerate(line.split(" ")):
                    hindi_run(par, (" " if j else "") + word, size=9.5, highlight=suspicious(word))
        pdf.close()
    doc.save(out)
    print("saved", out)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
