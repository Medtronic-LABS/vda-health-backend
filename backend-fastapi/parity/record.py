"""Record golden request/response pairs from the OLD NestJS backend (Phase 0, step 2).

Usage:
    parity/reset_env.sh
    uv run python -m parity.record --base http://localhost:3001 [--only patient_auth,sessions]

The old backend must be running against the parity database (see parity/README.md).
"""

from __future__ import annotations

import argparse
from collections import Counter

import httpx

from parity.harness import ROOT, load_env, run_scenario, save_results
from parity.scenarios import ALL


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:3001")
    ap.add_argument("--out", default=str(ROOT / "golden"))
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    only = {s for s in args.only.split(",") if s}
    env = load_env()
    from pathlib import Path

    with httpx.Client(base_url=args.base, timeout=120) as client:
        for scenario in ALL:
            if only and scenario.name not in only:
                continue
            results = run_scenario(client, scenario, env)
            save_results(Path(args.out), scenario, results)
            statuses = Counter(r.status for r in results)
            skipped = [r.step.id for r in results if r.error]
            print(
                f"{scenario.name:14} steps={len(results):3} statuses={dict(sorted(statuses.items()))}"
                + (f" skipped={skipped}" if skipped else "")
            )


if __name__ == "__main__":
    main()
