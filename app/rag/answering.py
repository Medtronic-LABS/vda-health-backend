"""Question -> safety checks -> standalone question(s) -> retrieval per question -> LLM -> validation (JSON,
citations, no doses) -> answer.

A message with two or three separate questions is split (one LLM call, which also resolves follow-ups and
Hinglish), each part is searched over all approved content with a fair share of passages, and each part is
answered with its own citations; a part the documents do not cover says so. After a BP-value reply, any other
question in the same message is still answered. An emergency stops everything.
Anything that fails validation becomes a fixed fallback message."""
import re
import time
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from .. import config
from ..util import log
from . import llm, prompts, retrieval, safety

FALLBACK = {  # drafts: need Dr. Garima's sign-off
    "not_covered": {
        "en": "I don't have approved information about this. Please ask your ANM or doctor at the health centre.",
        "hi": "इसके बारे में मेरे पास स्वीकृत जानकारी नहीं है। कृपया स्वास्थ्य केंद्र पर अपनी एएनएम या डॉक्टर से पूछें।",
    },
    "fallback": {
        "en": "Sorry, I can't answer right now. Please try again in a little while.",
        "hi": "माफ़ कीजिए, अभी जवाब नहीं दे पा रही हूँ। कृपया थोड़ी देर बाद फिर से कोशिश करें।",  # female voice (user, 2026-12-08)
    },
}
PART_NOT_COVERED = {  # drafts: need Dr. Garima's sign-off
    "en": 'About "{q}": I don\'t have approved information about this. Please ask your ANM or doctor at the health centre.',
    "hi": '"{q}" के बारे में मेरे पास स्वीकृत जानकारी नहीं है। कृपया स्वास्थ्य केंद्र पर अपनी एएनएम या डॉक्टर से पूछें।',
}
MAX_PARTS = 3
_QW_EN = (r"what|how|does|do|is|are|can|could|should|which|when|where|why|will|kya|kaise|kitna|kitni|kitne|kab|"
          r"kahan|kaun|kyun|kyon")
MULTI_RES = [
    re.compile(r"\b(?:and|also|aur|plus)\s+(?:\S+\s+){0,4}?(?:" + _QW_EN + r")\b", re.IGNORECASE),
    re.compile(r"(?:और|तथा|साथ ही)\s+(?:\S+\s+){0,4}?(?:क्या|कैसे|कितना|कितनी|कितने|कब|कहाँ|कहां|कौन|क्यों)"),
]
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
LATIN = re.compile(r"[A-Za-z]")
MAX_Q = 500


def _is_latin_hindi(q: str, language: str) -> bool:
    if language != "hi":
        return False
    latin, deva = len(LATIN.findall(q)), len(DEVANAGARI.findall(q))
    return latin >= 3 and deva < 0.3 * (latin + deva)


def _llm_question(system: str, user: str, trace: dict) -> str | None:
    try:
        q = (llm.parse_json(llm.generate(system, user, trace)).get("question") or "").strip()
        return q[:MAX_Q] if len(q) >= 2 else None
    except (llm.LLMError, ValueError, AttributeError) as exc:
        log.warning("rewrite failed: %s", exc)
        return None


def _recent_turns(conn, patient_id: str) -> list[dict]:
    """Earlier turns count as context only within FOLLOWUP_WINDOW_MIN (one sitting)."""
    since = datetime.now(timezone.utc) - timedelta(minutes=config.FOLLOWUP_WINDOW_MIN)
    rows = conn.execute(
        """SELECT COALESCE(understood_as, question), answer FROM messages
            WHERE patient_id = %s AND created_at >= %s AND status = 'ok'
            ORDER BY created_at DESC LIMIT %s""", (patient_id, since, config.FOLLOWUP_TURNS)).fetchall()
    return [{"question": q, "answer": a} for q, a in reversed(rows)]


def looks_multi(question: str) -> bool:
    """Cheap test for "two or more questions in one message"; only then is the split LLM call made."""
    return question.count("?") >= 2 or any(r.search(question) for r in MULTI_RES)


def more_than_bp(question: str) -> bool:
    """A BP-value message that may also ask something else (two sentences, or looks multi-part)."""
    parts = [p for p in re.split(r"[.?!।\n]+", question) if len(p.split()) >= 3]
    return len(parts) >= 2 or looks_multi(question)


def _llm_questions(system: str, user: str, trace: dict) -> list[str] | None:
    try:
        qs = llm.parse_json(llm.generate(system, user, trace)).get("questions")
    except (llm.LLMError, ValueError, AttributeError) as exc:
        log.warning("split failed: %s", exc)
        return None
    if not isinstance(qs, list):
        return None
    return [q.strip()[:MAX_Q] for q in qs if isinstance(q, str) and len(q.strip()) >= 2][:MAX_PARTS]


def understand(conn, patient_id: str, question: str, language: str, trace: dict, bp: bool = False) -> list[str]:
    """The question(s) to answer. bp=True: what is left after the BP reading (possibly nothing)."""
    if bp and (not llm.available() or not more_than_bp(question)):
        return []
    if not llm.available():
        return [question]
    if bp or looks_multi(question):
        t0 = time.time()
        qs = _llm_questions(*prompts.build_split(question, _recent_turns(conn, patient_id), language, bp), trace)
        trace["rewrite_ms"] = round((time.time() - t0) * 1000)
        if bp:
            trace["rewrite"] = "bp_rest" if qs else ("bp_only" if qs is not None else "bp_rest_failed")
            return qs or []
        if qs:
            trace["rewrite"] = "split" if len(qs) > 1 else "split_one"
            if _is_latin_hindi(question, language):
                trace["rewrite"] += "+hinglish"
            return qs
        trace.pop("rewrite_ms", None)
    return [standalone(conn, patient_id, question, language, trace)]


def standalone(conn, patient_id: str, question: str, language: str, trace: dict) -> str:
    if not llm.available():
        return question
    history = _recent_turns(conn, patient_id)
    t0 = time.time()
    rewritten = None
    if history:
        rewritten = _llm_question(*prompts.build_rewrite(question, history, language), trace)
        trace["rewrite"] = "followup" if rewritten else "followup_failed"
    base = rewritten or question
    if _is_latin_hindi(base, language):
        hindi = _llm_question(*prompts.build_to_hindi(base), trace)
        trace["rewrite"] = trace.get("rewrite", "") + ("+hinglish" if hindi else "+hinglish_failed")
        base = hindi or base
    if base != question:
        trace["rewrite_ms"] = round((time.time() - t0) * 1000)
    return base


def _citation(h: dict) -> dict:
    return {"id": h["id"], "title": h["title"], "page": h["page"], "heading": h["heading_path"],
            "audience": h["audience"], "topic": h.get("topic"), "score": round(float(h["score"]), 3)}


def answer(conn, patient_id: str, question: str, language: str) -> dict:
    started = time.time()
    trace = {"prompt_version": prompts.PROMPT_VERSION}
    question = question.strip()[:MAX_Q]
    result = safety.check(question, language)
    understood = None
    if result is None:
        parts = understand(conn, patient_id, question, language, trace)
        understood = " | ".join(parts)
        result = _rag(conn, parts[0], language, trace) if len(parts) == 1 else _rag_parts(conn, parts, language, trace)
    elif result["status"] == "bp_value":
        rest = understand(conn, patient_id, question, language, trace, bp=True)
        if rest:
            understood = " | ".join(rest)
            more = _rag(conn, rest[0], language, trace) if len(rest) == 1 else _rag_parts(conn, rest, language, trace)
            if more["status"] == "ok":
                result = {**result, "answer": result["answer"] + "\n\n" + more["answer"],
                          "citations": more["citations"], "referral": more.get("referral", False)}
            elif more["status"] == "not_covered":
                result = {**result, "answer": result["answer"] + "\n\n" + "\n".join(
                    PART_NOT_COVERED[language].format(q=q) for q in rest)}
            # a failure (fallback) for the rest leaves the BP reply on its own
    if understood == question:
        understood = None
    result["understood_as"] = understood
    latency = round((time.time() - started) * 1000)
    row = conn.execute(
        """INSERT INTO messages (patient_id, language, question, understood_as, status, answer, citations,
                                 latency_ms, trace)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, created_at""",
        (patient_id, language, question, understood, result["status"], result["answer"],
         Jsonb(result.get("citations", [])), latency, Jsonb(trace))).fetchone()
    log.info("answered message=%s status=%s ms=%s", row[0], result["status"], latency)  # no patient text
    return {**result, "id": row[0], "created_at": row[1].isoformat(), "question": question,
            "language": language, "latency_ms": latency}


def _rag(conn, question: str, language: str, trace: dict) -> dict:
    t0 = time.time()
    hits = retrieval.retrieve(conn, question, trace)
    trace["search_ms"] = round((time.time() - t0) * 1000)
    if not hits:
        return {"status": "not_covered", "answer": FALLBACK["not_covered"][language], "citations": []}
    if not llm.available():  # retrieval-only mode: the best passage as it is
        top = hits[0]
        return {"status": "ok", "answer": top["text"].split("\n", 1)[-1][:500], "citations": [_citation(top)]}

    t1 = time.time()
    try:
        out = llm.parse_json(llm.generate(*prompts.build_answer(question, hits, language), trace))
    except (llm.LLMError, ValueError) as exc:
        log.warning("answer failed: %s", exc)
        return {"status": "fallback", "answer": FALLBACK["fallback"][language], "citations": []}
    finally:
        trace["llm_ms"] = round((time.time() - t1) * 1000)

    by_id = {h["id"]: h for h in hits}
    cited = [c for c in out.get("citations") or [] if isinstance(c, str)]
    text = (out.get("answer") or "").strip()
    if not out.get("answerable") or not text:
        return {"status": "not_covered", "answer": FALLBACK["not_covered"][language], "citations": []}
    if not cited or any(c not in by_id for c in cited):
        trace["rejected"] = "bad_citation"
        return {"status": "fallback", "answer": FALLBACK["fallback"][language], "citations": []}
    if safety.states_dose(text):  # last line of defence: patients never get a dose
        trace["rejected"] = "dose"
        return {"status": "not_covered", "answer": FALLBACK["not_covered"][language], "citations": []}
    return {"status": "ok", "answer": text, "referral": bool(out.get("referral")),
            "citations": [_citation(by_id[c]) for c in dict.fromkeys(cited)]}


def _rag_parts(conn, questions: list[str], language: str, trace: dict) -> dict:
    """Two or three questions: search each with a fair share of passages, answer each with its own citations."""
    t0 = time.time()
    k = max(4, config.TOP_K // len(questions) + 2)  # 6 each for 2 parts, 4 each for 3 (TOP_K 8)
    hits, seen, part_hits = [], set(), []
    for q in questions:
        found = retrieval.retrieve(conn, q, trace, k=k)
        part_hits.append(len(found))
        for h in found:
            if h["id"] not in seen:
                seen.add(h["id"])
                hits.append(h)
    trace.update(search_ms=round((time.time() - t0) * 1000), parts=len(questions), hits=len(hits),
                 part_hits=part_hits,
                 top_score=round(max(float(h["score"]) for h in hits), 3) if hits else None)
    if not hits:
        return {"status": "not_covered", "answer": FALLBACK["not_covered"][language], "citations": []}
    if not llm.available():
        return {"status": "ok", "answer": hits[0]["text"].split("\n", 1)[-1][:500], "citations": [_citation(hits[0])]}

    t1 = time.time()
    try:
        out = llm.parse_json(llm.generate(*prompts.build_answer_multi(questions, hits, language), trace))
        parts = out.get("parts") if isinstance(out, dict) else None
        if not isinstance(parts, list):
            raise ValueError("no parts list")
    except (llm.LLMError, ValueError) as exc:
        log.warning("answer failed: %s", exc)
        return {"status": "fallback", "answer": FALLBACK["fallback"][language], "citations": []}
    finally:
        trace["llm_ms"] = round((time.time() - t1) * 1000)

    by_id = {h["id"]: h for h in hits}
    texts, cited, referral, answered = [], [], False, 0
    for i, q in enumerate(questions):
        p = parts[i] if i < len(parts) and isinstance(parts[i], dict) else {}
        text = (p.get("answer") or "").strip()
        ids = [c for c in p.get("citations") or [] if isinstance(c, str)]
        if p.get("answerable") and text:
            if not ids or any(c not in by_id for c in ids):
                trace["rejected"] = "bad_citation"
                return {"status": "fallback", "answer": FALLBACK["fallback"][language], "citations": []}
            texts.append(text)
            cited += ids
            referral = referral or bool(p.get("referral"))
            answered += 1
        else:
            texts.append(PART_NOT_COVERED[language].format(q=q))
    trace["parts_answered"] = answered
    if not answered:
        return {"status": "not_covered", "answer": FALLBACK["not_covered"][language], "citations": []}
    answer = "\n\n".join(texts)
    if safety.states_dose(answer):
        trace["rejected"] = "dose"
        return {"status": "not_covered", "answer": FALLBACK["not_covered"][language], "citations": []}
    return {"status": "ok", "answer": answer, "referral": referral,
            "citations": [_citation(by_id[c]) for c in dict.fromkeys(cited)]}
