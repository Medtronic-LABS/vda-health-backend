"""Parity check 5: re-embed stored knowledge chunks in Python and compare with the vectors the old backend stored.

  uv run python tools/check_embeddings.py [--database vda] [--limit N]
Pass bar (docs/migration-guide.md §7): cosine >= 0.999 for every chunk.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--database", default=None)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    if args.database:
        os.environ["DB_DATABASE"] = args.database
    import numpy as np
    from sqlalchemy import text

    from app.core.config import get_settings
    from app.core.db import init_engine, sessionmaker
    from app.integrations.embeddings import local_embeddings

    init_engine(get_settings())
    async with sessionmaker()() as db:
        q = (
            "SELECT c.id, c.content, e.embedding::text FROM knowledge_embeddings e "
            'JOIN knowledge_chunks c ON c.id = e."chunkId" ORDER BY c.id'
        )
        rows = (await db.execute(text(q + (f" LIMIT {args.limit}" if args.limit else "")))).all()
    if not rows:
        print("no stored chunks with embeddings")
        return 1
    stored = np.array([json.loads(r[2]) for r in rows], dtype=np.float32)
    fresh = np.array(local_embeddings.embed_sync([r[1] for r in rows]), dtype=np.float32)
    cos = (stored * fresh).sum(axis=1) / (np.linalg.norm(stored, axis=1) * np.linalg.norm(fresh, axis=1))
    worst = np.argsort(cos)[:3]
    print(f"chunks={len(rows)} min_cosine={cos.min():.6f} mean={cos.mean():.6f} below_0.999={(cos < 0.999).sum()}")
    for i in worst:
        print(f"  {rows[i][0]} cos={cos[i]:.6f} max_abs_diff={np.abs(stored[i] - fresh[i]).max():.2e}")
    return 0 if cos.min() >= 0.999 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
