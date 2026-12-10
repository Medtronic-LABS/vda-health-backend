"""Extract Unicode Hindi from a Kruti Dev PDF, page by page.

Only characters printed in a Kruti Dev font are converted (tools/krutidev.py); Wingdings glyphs are
bullets; text in any other font (English words, URLs, numbers) is kept exactly as printed.
Usage: python tools/hindi_extract.py <pdf> <out.json>
"""
import ctypes
import json
import re
import sys

import pypdfium2 as pdfium
import pypdfium2.raw as raw

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import krutidev  # noqa: E402


def _font(textpage, i: int) -> str:
    n = raw.FPDFText_GetFontInfo(textpage, i, None, 0, None)
    if n <= 0:
        return ""
    buf = ctypes.create_string_buffer(n)
    raw.FPDFText_GetFontInfo(textpage, i, buf, n, ctypes.byref(ctypes.c_int()))
    return buf.value.decode("utf-8", "replace")


def page_text(page) -> str:
    tp = page.get_textpage()
    runs, kind, buf = [], None, []
    for i in range(tp.count_chars()):
        ch = tp.get_text_range(i, 1)
        f = _font(tp.raw, i)
        k = "kruti" if "kruti" in f.lower() else "bullet" if "wingding" in f.lower() else (kind if not f else "other")
        if k != kind and buf:
            runs.append((kind, "".join(buf)))
            buf = []
        kind = k
        buf.append(ch)
    if buf:
        runs.append((kind, "".join(buf)))
    out = []
    for k, text in runs:
        if k == "kruti":
            out.append(krutidev.convert(text))
        elif k == "bullet":
            out.append(re.sub(r"\S", "•", text))
        else:
            out.append(text)
    text = "".join(out).replace("\r", "")
    return re.sub(r"[ \t]+\n", "\n", text)


def extract(pdf_path: str) -> list[dict]:
    pdf = pdfium.PdfDocument(pdf_path)
    try:
        return [{"page": i + 1, "text": page_text(pdf[i])} for i in range(len(pdf))]
    finally:
        pdf.close()


if __name__ == "__main__":
    pages = extract(sys.argv[1])
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump(pages, f, ensure_ascii=False, indent=1)
    print(f"{len(pages)} pages -> {sys.argv[2]}")
