"""Build config/medicine_names_official.txt from OFFICIAL Indian government medicine lists (2026-12-22).

The public GitHub "Indian Medicine Dataset" may not be used (user's decision); only government sources:
  NLEM 2022 (Health Ministry / NHSRC)          data/catalogue/official/nlem2022-nhsrc.pdf
  Jan Aushadhi: 2110 generics under PMBJP      data/catalogue/official/janaushadhi-2110-generics-pib-2026-02.pdf (PIB annexure)
  NPPA ceiling-price list (4 Nov 2025)          data/catalogue/official/nppa-price-list-2025-11-04-kerala.pdf (Kerala govt copy)
  CDSCO new drugs + fixed-dose combinations     data/catalogue/official/cdsco/*.pdf (84 lists, 1961-2026)
Sources and dates: data/catalogue/official/SOURCES.md.

Output lines "g<TAB>name": every medicine name as listed (e.g. "aceclofenac and paracetamol") and every single drug
word in it ("aceclofenac", "paracetamol"), so a reading of one component is found. All are generic names: the
official lists have no brand names (NPPA lists formulations by generic name, not brands).

docker run --rm --network none -v "$PWD":/w --entrypoint python sehat-saathi-rag-poc-app /w/tools/build_official_names.py
(run in sehat-saathi-rag-poc/)
"""
import glob
import os
import re
from collections import Counter

import pypdfium2 as pdfium

ROOT = "/w"
SRC = f"{ROOT}/data/catalogue/official"
OUT = f"{ROOT}/config/medicine_names_official.txt"

FORMS = (r"tablets?|capsules?|injections?|oral|liquid|solution|suspension|syrup|cream|ointment|gel|drops?|powder|"
         r"suppositor(?:y|ies)|retention|enema|inhalers?|inhalation|respules?|rotacaps?|nasal|spray|eye|ear|lotion|"
         r"vaginal|rectal|sachets?|granules|infusion|concentrate|emulsion|gargles?|mouth ?wash|paste|lozenges?|"
         r"patch|pessary|bulk|vials?|ampoules?|prefilled|pens?|syringes?|kit|dispersible|chewable|film|coated|"
         r"extended|release|prolonged|modified|sustained|delayed|enteric|effervescent|dry|for|of|with|and|in|the|"
         r"medicine|medicines|level|healthcare|dosage|forms?|strengths?|unit|size|item|generic|name|indicated|"
         r"treatment|adults?|patients?|years?|age|older|ml|mg|mcg|iu|units?|each|contains?|per|equivalent|usp|ip|bp")
STOP = set(FORMS.split("|")) | {
    "hydrochloride", "sodium", "potassium", "sulphate", "sulfate", "phosphate", "acetate", "citrate", "maleate",
    "besylate", "besilate", "mesylate", "tartrate", "succinate", "fumarate", "bromide", "chloride", "monohydrate",
    "dihydrate", "trihydrate", "anhydrous", "hydrobromide", "dipropionate", "propionate", "valerate", "lactate",
    "gluconate", "carbonate", "oxide", "hydroxide", "magnesium", "zinc", "disodium", "tromethamine", "base",
    "bitartrate", "furoate", "xinafoate", "trometamol", "palmitate", "decanoate", "hemihydrate", "pentahydrate",
    "solution", "formulation", "combination", "fixed", "dose", "approved", "drug", "drugs", "list", "new", "date",
    "issue", "indication", "permission", "manufacture", "market", "import", "additional", "strength", "pack",
    "only", "use", "under", "supervision", "health", "care", "from", "till", "annexure", "page", "total", "price",
    "ceiling", "ward", "label", "pmbjp", "code", "therapeutic", "category", "section", "note", "also", "listed",
    "covid", "management", "specified", "facility", "prescription", "hospital", "plus", "film-coated"}
# salts are dropped as single words, but kept inside full names; "calcium", "iron", "insulin" etc. stay drug words


def pages(path):
    d = pdfium.PdfDocument(path)
    for i in range(len(d)):
        yield d[i].get_textpage().get_text_range()


def clean(name):
    n = re.sub(r"\(.*?\)", " ", name.lower())
    n = re.split(r"\d", n, maxsplit=1)[0]                        # name ends where the strength starts
    n = re.sub(rf"\b({FORMS})\b", " ", n)
    n = re.sub(r"[^a-z+\-/ ]", " ", n)
    n = re.sub(r"\s+", " ", n).strip(" -+/")
    return n if 4 <= len(n) <= 120 else None


def words(name):
    return [w for w in re.findall(r"[a-z]{4,}", name) if w not in STOP]


def nlem():
    out = []
    for t in pages(f"{SRC}/nlem2022-nhsrc.pdf"):
        for m in re.finditer(r"\b\d{1,2}\.\d{1,2}(?:\.\d{1,2}){0,3}\s+([A-Za-z][A-Za-z ,()'\-+/\n]{2,90}?)\s+(?:P,S,T|S,T|P,S|P|S|T)\b", t):
            out.append(m.group(1).replace("\n", " "))
    return out


def janaushadhi():
    out = []
    for t in pages(f"{SRC}/janaushadhi-2110-generics-pib-2026-02.pdf"):
        for ln in t.splitlines():
            m = re.match(r"\s*\d+\s+\d+\s+(.+)", ln)
            if m:
                out.append(m.group(1))
    return out


def nppa():
    out = []
    for t in pages(f"{SRC}/nppa-price-list-2025-11-04-kerala.pdf"):
        for m in re.finditer(r"(?m)^\s*\d{1,4}\.\s+([A-Za-z0-9][^\n]{2,80})", t):
            out.append(m.group(1))
    return out


def cdsco():
    out = []
    for f in sorted(glob.glob(f"{SRC}/cdsco/*.pdf")):
        try:
            for t in pages(f):
                for m in re.finditer(r"(?m)^\s*\d{1,4}\.?\s*\n?\s*([A-Za-z][^\n]{3,120})", t):
                    out.append(m.group(1))
        except Exception as e:  # noqa: BLE001 - a broken PDF is skipped and counted
            print("skip", os.path.basename(f), type(e).__name__)
    return out


def main():
    full, comp, per_src = set(), Counter(), {}
    for src, fn in (("nlem", nlem), ("janaushadhi", janaushadhi), ("nppa", nppa), ("cdsco", cdsco)):
        names = [c for c in (clean(x) for x in fn()) if c]
        per_src[src] = len(set(names))
        for n in names:
            full.add(n)
            for w in words(n):
                comp[w] += 1
    # a single word must come from a medicine name at least twice, or from NLEM / Jan Aushadhi / NPPA
    trusted = set()
    for src, fn in (("nlem", nlem), ("janaushadhi", janaushadhi), ("nppa", nppa)):
        for x in fn():
            c = clean(x)
            if c:
                trusted.update(words(c))
    singles = {w for w, n in comp.items() if n >= 2 or w in trusted}
    with open(OUT, "w") as f:
        f.write("# Built by tools/build_official_names.py from official Indian government lists only (NLEM 2022, "
                "Jan Aushadhi 2110 generics, NPPA price list 4 Nov 2025, CDSCO new drugs + FDC lists). g = generic\n")
        for n in sorted(full | singles):
            f.write(f"g\t{n}\n")
    print("per source (unique names):", per_src)
    print("full names:", len(full), "single drug words:", len(singles), "lines:", len(full | singles))


if __name__ == "__main__":
    main()
