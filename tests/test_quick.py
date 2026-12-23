"""Quick checks run in CI (no database, no network, no AI): python tests/test_quick.py
1. Prescriptions-only mode imports no document-pipeline libraries and exposes only the prescription routes.
2. Reminder rules agreed with Dr. Garima give the expected schedule for a few typical lines."""
import os
import sys

os.environ.setdefault("FEATURES", "rx")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app.asgi  # noqa: E402
from app.rx import rules  # noqa: E402

heavy = [m for m in ("torch", "docling", "sentence_transformers", "transformers") if m in sys.modules]
assert not heavy, f"rx mode loaded {heavy}"
paths = {r.path for r in app.asgi.app.routes if hasattr(r, "path")}
for p in ("/verify", "/healthz", "/api/rx", "/api/today", "/admin/api/rx/{rx_id}/approve"):
    assert p in paths, f"missing route {p}"
assert "/api/ask" not in paths and "/admin" not in paths, "chat / document routes must be off in rx mode"

CASES = [
    ("T. Metformin 500mg BD x 1 month", "tablet", {"kind": "home", "slots": {"morning": 1, "night": 1}, "days": 30}),
    ("T. PCM 500mg SOS", "tablet", {"kind": "as_needed", "slots": {}}),
    ("Inj Diclofenac 75mg IM stat", "injection", {"kind": "clinic", "slots": {}}),
    ("Syp Bevon 5ml OD x 1 month", "syrup", {"kind": "home", "slots": {"any": 5}, "days": 30, "dose_unit": "ml"}),
    ("T. Amlodipine 5mg ODHS x 1 month", "tablet", {"kind": "home", "slots": {"night": 1}, "days": 30}),
]
for written, form, want in CASES:
    got = rules.rules(written, form)
    for k, v in want.items():
        assert got.get(k) == v, f"{written!r}: {k} = {got.get(k)!r}, expected {v!r}"
print(f"ok: rx mode clean, {len(CASES)} rule cases")
