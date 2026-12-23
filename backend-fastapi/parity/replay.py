"""Parity check 2: replay the recorded scenarios against the NEW backend and diff with golden/.

Usage:
    parity/reset_env.sh && uv run python -m parity.replay --base http://localhost:8000 --only health,staff_auth,patient_auth

Both runs start from the same database snapshot, so the same steps should produce the same responses once
generated values are normalised (ids, tokens, timestamps, correlation ids). parity/normalise.py lists every rule and
why it exists; parity/expected_differences.yaml lists approved differences. Anything else is a failure.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx
import yaml

from app.core.errors import PATIENT_SAFE_MESSAGES
from parity.harness import ROOT, load_env, run_scenario
from parity.normalise import normalise
from parity.scenarios import ALL


def load_expected() -> dict[str, dict[str, Any]]:
    path = ROOT / "parity" / "expected_differences.yaml"
    if not path.exists():
        return {}
    items = yaml.safe_load(path.read_text()) or []
    return {f"{i['scenario']}/{i['step']}": i for i in items}


def diff(a: Any, b: Any, path: str = "$") -> list[str]:
    if type(a) is not type(b) and not (isinstance(a, int | float) and isinstance(b, int | float)):
        return [f"{path}: type {type(a).__name__} != {type(b).__name__} ({json.dumps(a)[:80]} vs {json.dumps(b)[:80]})"]
    if isinstance(a, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"{path}.{k}: missing in golden (new has {json.dumps(b[k], ensure_ascii=False)[:80]})")
            elif k not in b:
                out.append(f"{path}.{k}: missing in new (golden has {json.dumps(a[k], ensure_ascii=False)[:80]})")
            else:
                out += diff(a[k], b[k], f"{path}.{k}")
        return out
    if isinstance(a, list):
        if len(a) != len(b):
            return [f"{path}: length {len(a)} != {len(b)}"]
        out = []
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            out += diff(x, y, f"{path}[{i}]")
        return out
    return (
        []
        if a == b
        else [f"{path}: {json.dumps(a, ensure_ascii=False)[:100]} != {json.dumps(b, ensure_ascii=False)[:100]}"]
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--golden", default=str(ROOT / "golden"))
    ap.add_argument("--only", default="")
    ap.add_argument("--report", default=str(ROOT / "parity" / "last_report.json"))
    args = ap.parse_args()
    only = {s for s in args.only.split(",") if s}
    expected = load_expected()
    env = load_env()
    total = passed = approved = 0
    failures: list[dict[str, Any]] = []
    with httpx.Client(base_url=args.base, timeout=120) as client:
        for scenario in ALL:
            if only and scenario.name not in only:
                continue
            results = run_scenario(client, scenario, env)
            # Numeric order: file names are "<index>-<step>.json" and a lexical sort misplaces index 100+.
            golden_files = sorted(
                (Path(args.golden) / scenario.name).glob("*.json"), key=lambda p: int(p.name.split("-", 1)[0])
            )
            for i, r in enumerate(results):
                total += 1
                gold = json.loads(golden_files[i].read_text()) if i < len(golden_files) else None
                key = f"{scenario.name}/{r.step.id}"
                if gold is None or gold["step"] != r.step.id:
                    failures.append({"step": key, "problems": ["no matching golden record (re-record?)"]})
                    continue
                g_resp = gold["response"]
                exp = expected.get(key)
                if exp and exp.get("kind") == "error_code":
                    # Rewrite the golden error to the approved code, then require everything else to match.
                    g_resp = json.loads(json.dumps(g_resp))
                    err = g_resp["body"]["error"]
                    assert err["code"] == exp["old_code"], f"{key}: golden code {err['code']} != {exp['old_code']}"
                    safe = PATIENT_SAFE_MESSAGES[exp["new_code"]]
                    err.update(code=exp["new_code"], message=safe["en"], patient_safe_message=safe)
                problems = []
                if r.error or gold.get("error"):
                    if (r.error is None) != (gold.get("error") is None):
                        problems.append(f"skip mismatch: golden={gold.get('error')} new={r.error}")
                else:
                    if r.status != g_resp["status"]:
                        problems.append(f"status {g_resp['status']} != {r.status}")
                    if (g_resp["content_type"] or "").split(";")[0] != (r.content_type or "").split(";")[0]:
                        problems.append(f"content-type {g_resp['content_type']} != {r.content_type}")
                    tags = set(r.step.tags)
                    if not tags & {"nondeterministic", "binary"}:
                        from parity.harness import run_today

                        problems += diff(normalise(g_resp["body"], gold.get("today")), normalise(r.body, run_today()))
                if exp and exp.get("kind") == "float_tolerance":
                    # Numbers at the listed paths may differ by at most `tolerance` (float rounding between runtimes).
                    allowed = re.compile(exp["path_regex"])

                    def within(p: str, rule: dict[str, Any] = exp, rx: re.Pattern[str] = allowed) -> bool:
                        path, _, rest = p.partition(": ")
                        nums = rest.split(" != ")
                        try:
                            return bool(rx.match(path)) and abs(float(nums[0]) - float(nums[1])) <= float(
                                rule["tolerance"]
                            )
                        except (ValueError, IndexError):
                            return False

                    problems = [p for p in problems if not within(p)]
                if exp and exp.get("kind") == "field_value":
                    # Only the listed JSON paths may differ (e.g. OCR confidence); every other difference still fails.
                    allowed = re.compile(exp["path_regex"])
                    problems = [p for p in problems if not allowed.match(p.split(":", 1)[0])]
                if not problems and exp:
                    approved += 1
                elif not problems:
                    passed += 1
                else:
                    failures.append({"step": key, "problems": problems[:12]})
    Path(args.report).write_text(
        json.dumps(
            {"total": total, "passed": passed, "approved": approved, "failed": len(failures), "failures": failures},
            indent=2,
            ensure_ascii=False,
        )
    )
    print(f"steps={total} passed={passed} approved_differences={approved} failed={len(failures)}")
    for f in failures[:40]:
        print(f"  FAIL {f['step']}")
        for p in f["problems"][:6]:
            print(f"       {p}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
