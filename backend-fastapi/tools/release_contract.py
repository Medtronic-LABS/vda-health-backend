"""Publish a contract version after the freeze: previous frozen file + approved errata, nothing else.

After v1.0.0 was frozen, the contract is no longer rebuilt from recordings (a rebuild would also pick up new test
noise). Each approved errata becomes a function in tools/contract_corrections.py and is applied here.

  uv run python tools/release_contract.py 1.0.1
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract_corrections import apply_v1_0_1

ROOT = Path(__file__).resolve().parents[1]
RELEASES = {"1.0.1": ("1.0.0", apply_v1_0_1)}


def main(version: str) -> None:
    previous, errata = RELEASES[version]
    doc = json.loads((ROOT / f"contract/openapi.v{previous}.frozen.json").read_text())
    for line in errata(doc):
        print(line)
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    (ROOT / f"contract/openapi.v{version}.frozen.json").write_text(text)
    (ROOT / "contract/openapi.v1.json").write_text(text)
    print(f"contract/openapi.v{version}.frozen.json written; contract/openapi.v1.json now points at it")


if __name__ == "__main__":
    main(sys.argv[1])
