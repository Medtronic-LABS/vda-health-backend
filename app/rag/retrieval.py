"""Vector search over approved passages of live documents only. Every question searches ALL of them:
document labels (audience, topic) are returned for citations and metrics but never narrow the search."""
from .. import config
from ..embeddings import embed_query

SQL = """
SELECT c.id, c.heading_path, c.text, c.page_start, d.title, d.audience, d.topic, d.doc_code,
       1 - (c.embedding <=> %(vec)s) AS score
  FROM chunks c JOIN documents d ON d.id = c.document_id
 WHERE c.status = 'approved' AND d.status = 'live' AND c.embedding IS NOT NULL
 ORDER BY c.embedding <=> %(vec)s
 LIMIT %(k)s
"""
KEYS = ("id", "heading_path", "text", "page", "title", "audience", "topic", "doc_code", "score")


def retrieve(conn, question: str, trace: dict, k: int | None = None) -> list[dict]:
    vec = embed_query(question)
    rows = conn.execute(SQL, {"vec": vec, "k": k or config.TOP_K}).fetchall()
    hits = [dict(zip(KEYS, r)) for r in rows]
    hits = [h for h in hits if h["score"] >= config.MIN_SCORE]
    trace["hits"] = len(hits)
    trace["top_score"] = round(float(hits[0]["score"]), 3) if hits else None
    return hits
