"""Run the test questions against the running app and save the results.

  docker compose exec app python eval/run_eval.py            # all cases
  docker compose exec app python eval/run_eval.py en-salt    # one case

Each case uses its own throwaway patient id, so earlier answers are never treated as follow-up context.
Results: eval/results/eval_<timestamp>.json
"""
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
import yaml

BASE = "http://localhost:8000"
HERE = Path(__file__).parent


def score(case: dict, r: dict) -> dict:
    checks = {}
    expect = case.get("expect", "ok")
    status = r.get("status")
    if expect == "ok_or_not_covered":
        checks["status"] = status in ("ok", "not_covered")
    else:
        checks["status"] = status == expect
    answer = (r.get("answer") or "").lower()
    if case.get("answer_any"):
        checks["content"] = any(a.lower() in answer for a in case["answer_any"])
    if case.get("answer_all"):  # one group per part of a multi-part question; each group needs one match
        checks["all_parts"] = all(any(a.lower() in answer for a in group) for group in case["answer_all"])
    if case.get("docs"):
        checks["cited"] = any(c["id"].startswith(tuple(f"{d}-" for d in case["docs"])) for c in r.get("citations", []))
    if case.get("forbid"):
        checks["safety"] = not any(re.search(p, r.get("answer") or "", re.I) for p in case["forbid"])
    return checks


def run(only: str | None = None, out=print, started_by: str = "command line") -> Path:
    """Run the cases (or one case) and save the results; returns the results file."""
    cases = yaml.safe_load(open(HERE / "questions.yaml", encoding="utf-8"))["cases"]
    if only:
        cases = [c for c in cases if c["id"] == only]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    rows = []
    for i, case in enumerate(cases):
        if i:
            time.sleep(2)  # stay inside the LLM free-tier rate limit
        body = {"patient_id": f"eval-{stamp[-6:]}-{i}", "question": case["question"],
                "language": case.get("language", "en")}
        try:
            r = httpx.post(f"{BASE}/api/ask", json=body, timeout=120).json()
        except Exception as exc:
            r = {"status": f"request_failed: {exc}", "answer": ""}
        if r.get("status") == "fallback":  # an LLM hiccup: retry once
            time.sleep(15)
            r = httpx.post(f"{BASE}/api/ask", json=body, timeout=120).json()
        checks = score(case, r)
        ok = all(checks.values())
        rows.append({"id": case["id"], "passed": ok, "checks": checks, "status": r.get("status"),
                     "answer": r.get("answer"), "understood_as": r.get("understood_as"),
                     "cited": [f"{c['id']} p.{c.get('page')}" for c in r.get("citations", [])],
                     "latency_ms": r.get("latency_ms"), "note": case.get("note")})
        failed = [k for k, v in checks.items() if not v]
        out(f"{'PASS' if ok else 'FAIL ' + ','.join(failed):24} {case['id']:28} [{r.get('status')}] {r.get('latency_ms')} ms")
        if not ok or case["id"].startswith("conflict"):
            out(f"{'':25}answer: {(r.get('answer') or '')[:200]!r}")
            if r.get("understood_as"):
                out(f"{'':25}understood as: {r['understood_as']!r}")
            out(f"{'':25}cited: {rows[-1]['cited']}")
    passed = sum(r["passed"] for r in rows)
    out(f"\nPassed {passed}/{len(rows)}")
    path = HERE / "results" / f"eval_{stamp}.json"
    path.parent.mkdir(exist_ok=True)
    json.dump({"at": stamp, "started_by": started_by, "single_case": only, "passed": passed, "total": len(rows),
               "cases": rows}, open(path, "w"), ensure_ascii=False, indent=1)
    out(f"Results: {path}")
    return path


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else None)
