"""Check every recorded golden response against the contract (catches a schema stricter than reality).

Usage: uv run --with jsonschema python tools/check_contract.py
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    doc = json.loads((ROOT / "contract/openapi.v1.json").read_text())
    ops = []
    for p, item in doc["paths"].items():
        rx = re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", p) + "$")
        for m, op in item.items():
            ops.append((m.upper(), rx, p, op, p.count("{")))
    ops.sort(key=lambda t: t[4])  # static paths first
    checked, problems, unmatched = 0, [], Counter()
    for f in sorted((ROOT / "golden").glob("*/*.json")):
        if f.parent.name == "ai_cassettes":
            continue
        rec = json.loads(f.read_text())
        if rec.get("error") or not rec["response"]["status"]:
            continue
        path = rec["request"]["path"].split("?")[0]
        match = next(((p, op) for m, rx, p, op, _ in ops if m == rec["request"]["method"] and rx.match(path)), None)
        if not match:
            unmatched[path] += 1
            continue
        p, op = match
        status = str(rec["response"]["status"])
        resp = op["responses"].get(status)
        if resp is None:
            problems.append(f"{f.relative_to(ROOT)}: status {status} not documented for {rec['request']['method']} {p}")
            continue
        media = next(iter(resp.get("content", {}).values()), None)
        body = rec["response"]["body"]
        if not media or (isinstance(body, dict) and body.get("__binary__")):
            continue
        schema = dict(media["schema"])
        schema["components"] = doc["components"]
        errs = sorted(Draft202012Validator(schema).iter_errors(body), key=lambda e: list(e.path))
        checked += 1
        for e in errs[:3]:
            problems.append(f"{f.relative_to(ROOT)}: {'/'.join(map(str, e.path)) or '$'}: {e.message[:160]}")
    print(f"responses checked={checked} problems={len(problems)} unmatched_paths={sum(unmatched.values())}")
    for pr in problems[:60]:
        print("  " + pr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
