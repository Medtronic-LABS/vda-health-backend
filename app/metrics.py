"""Read-only aggregates for the admin Metrics tab. Reads existing tables only (messages, documents,
chunks, jobs). Test-run messages (patient ids starting "eval-") are left out unless asked for."""
from datetime import datetime, timedelta, timezone

STATUSES = ("ok", "not_covered", "bp_value", "emergency", "fallback")


def _where(days: int, include_eval: bool) -> tuple[str, list]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    sql, params = "created_at >= %s", [since]
    if not include_eval:
        sql += " AND patient_id NOT LIKE 'eval-%%'"
    return sql, params


def usage(conn, days: int, include_eval: bool) -> dict:
    where, p = _where(days, include_eval)
    total, patients, med, p95 = conn.execute(
        f"""SELECT count(*), count(DISTINCT patient_id),
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms),
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)
              FROM messages WHERE {where}""", p).fetchone()
    by_status = dict(conn.execute(f"SELECT status, count(*) FROM messages WHERE {where} GROUP BY status", p).fetchall())

    per_day = {}
    for day, status, n in conn.execute(
            f"""SELECT to_char(created_at AT TIME ZONE 'Asia/Kolkata', 'YYYY-MM-DD'), status, count(*)
                  FROM messages WHERE {where} GROUP BY 1, 2 ORDER BY 1""", p).fetchall():
        per_day.setdefault(day, {s: 0 for s in STATUSES})[status] = n
    start = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date() - timedelta(days=days - 1)
    days_list = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    series = [{"day": d, **per_day.get(d, {s: 0 for s in STATUSES})} for d in days_list]

    steps = {}
    for key in ("rewrite_ms", "search_ms", "llm_ms"):
        n, med_s, p95_s = conn.execute(
            f"""SELECT count(*), percentile_cont(0.5) WITHIN GROUP (ORDER BY (trace->>%s)::int),
                       percentile_cont(0.95) WITHIN GROUP (ORDER BY (trace->>%s)::int)
                  FROM messages WHERE {where} AND trace ? %s""", [key, key, *p, key]).fetchone()
        steps[key.replace("_ms", "")] = {"count": n, "median": _r(med_s), "p95": _r(p95_s)}

    languages = dict(conn.execute(f"SELECT language, count(*) FROM messages WHERE {where} GROUP BY 1", p).fetchall())
    rewrites = dict(conn.execute(
        f"""SELECT trace->>'rewrite', count(*) FROM messages WHERE {where} AND trace ? 'rewrite' GROUP BY 1""",
        p).fetchall())
    top_score = conn.execute(
        f"""SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY (trace->>'top_score')::float)
              FROM messages WHERE {where} AND trace->>'top_score' IS NOT NULL""", p).fetchone()[0]

    docs = conn.execute(
        f"""SELECT c->>'title', count(*),
                   (SELECT d.topic FROM documents d WHERE d.title = c->>'title' ORDER BY d.version DESC LIMIT 1)
              FROM messages m, jsonb_array_elements(m.citations) c
             WHERE {where.replace('created_at', 'm.created_at').replace('patient_id', 'm.patient_id')}
             GROUP BY 1, 3 ORDER BY 2 DESC LIMIT 8""", p).fetchall()
    not_covered = conn.execute(
        f"""SELECT created_at, language, COALESCE(understood_as, question), (trace->>'top_score')::float
              FROM messages WHERE {where} AND status = 'not_covered' ORDER BY created_at DESC LIMIT 25""",
        p).fetchall()
    errors = conn.execute(
        f"""SELECT created_at, trace->'llm_http', trace->>'rejected' FROM messages
             WHERE {where} AND status = 'fallback' ORDER BY created_at DESC LIMIT 25""", p).fetchall()

    return {
        "days": days, "include_eval": include_eval,
        "tiles": {"questions": total, "patients": patients, "latency_median": _r(med), "latency_p95": _r(p95),
                  **{s: by_status.get(s, 0) for s in STATUSES}},
        "per_day": series, "steps": steps, "languages": languages, "rewrites": rewrites,
        "median_top_score": round(top_score, 3) if top_score is not None else None,
        "top_documents": [{"title": t, "citations": n, "topic": tp} for t, n, tp in docs],
        "not_covered": [{"at": a.isoformat(), "language": l, "question": q, "top_score": s} for a, l, q, s in not_covered],
        "errors": [{"at": a.isoformat(), "http": h, "reason": r} for a, h, r in errors],
    }


def knowledge(conn) -> dict:
    docs = dict(conn.execute("SELECT status, count(*) FROM documents GROUP BY 1").fetchall())
    chunks = dict(conn.execute(
        """SELECT c.status, count(*) FROM chunks c JOIN documents d ON d.id = c.document_id
            WHERE d.status NOT IN ('superseded', 'retired', 'rejected') GROUP BY 1""").fetchall())
    flags = dict(conn.execute(
        """SELECT f, count(*) FROM chunks c JOIN documents d ON d.id = c.document_id, unnest(c.flags) f
            WHERE d.status NOT IN ('superseded', 'retired', 'rejected') GROUP BY 1""").fetchall())
    jobs = dict(conn.execute("SELECT status, count(*) FROM jobs GROUP BY 1").fetchall())
    proc = conn.execute(
        """SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - started_at))
             FROM jobs WHERE kind = 'process' AND status = 'done'""").fetchone()[0]
    return {"documents": docs, "passages": chunks, "excluded_by_reason": flags, "jobs": jobs,
            "median_processing_seconds": _r(proc)}


def _r(x):
    return round(float(x)) if x is not None else None


def prescriptions(conn, days: int) -> dict:
    """Prescription photos in the period: uploads, masking, reading time, and how often the ANM/MO corrected the
    AI's reading of a medicine name (lines on prescriptions verified in the period, so every line was checked)."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    up, sent, not_sent, failed, read_med = conn.execute(
        """SELECT count(*), count(*) FILTER (WHERE mask->>'decision' = 'send'),
                  count(*) FILTER (WHERE status = 'not_sent'), count(*) FILTER (WHERE status = 'failed'),
                  percentile_cont(0.5) WITHIN GROUP (ORDER BY (reading->'_meta'->>'seconds')::float)
             FROM prescriptions WHERE uploaded_at >= %s""", (since,)).fetchone()
    verified, ai_lines, corrected = conn.execute(
        """SELECT count(DISTINCT p.id), count(l.id) FILTER (WHERE l.source = 'ai'),
                  count(l.id) FILTER (WHERE l.source = 'ai' AND l.name_corrected_by IS NOT NULL)
             FROM prescriptions p LEFT JOIN rx_lines l ON l.prescription_id = p.id
            WHERE p.status = 'verified' AND p.decided_at >= %s""", (since,)).fetchone()
    corrected_any = conn.execute(
        """SELECT count(*) FROM rx_lines l JOIN prescriptions p ON p.id = l.prescription_id
            WHERE l.name_corrected_at >= %s""", (since,)).fetchone()[0]
    reports = conn.execute("SELECT count(*) FROM masking_reports WHERE at >= %s", (since,)).fetchone()[0]
    return {"uploaded": up, "sent_to_ai": sent, "not_sent": not_sent, "failed": failed,
            "reading_seconds_median": _r(read_med), "verified": verified, "ai_lines_verified": ai_lines,
            "names_corrected_verified": corrected, "names_corrected_any": corrected_any, "masking_reports": reports}
