"""Grounded NCD education from the published ASHA module only. Ported from src/ai/education/asha-education.service.ts.

The route opens only for general education questions (never clinical or personal ones), only when an ACTIVE or
PUBLISHED ASHA NCD document is fully embedded, and only with a Gemini answer that cites the retrieved chunks, keeps
every number from the source, avoids medicine/diagnosis wording and passes the answer judge.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import sessionmaker
from app.core.jsjson import js_stringify
from app.core.jsregex import js_re, js_test
from app.core.jstext import js_trim
from app.core.security.identity import HostIdentity
from app.integrations.ai import GenerateOptions, ai_provider
from app.integrations.gemini_prompts import ASHA_PROMPT_LANGUAGE, ASHA_PROMPT_PARTS, ASHA_QUERY_PREFIX
from app.modules.audit.service import log_event
from app.modules.chat import verification
from app.modules.knowledge.retrieval import retrieve

logger = logging.getLogger("AshaEducationService")

NO_RELIABLE_ANSWER_HI = (
    "माफ़ कीजिए, मेरे पास अभी इस सवाल का जवाब देने के लिए पूरी जानकारी उपलब्ध नहीं है। कृपया अपने क्षेत्र की आशा "
    "स्वास्थ्य कर्मी या नज़दीकी स्वास्थ्य केंद्र से संपर्क करें।"
)
NO_RELIABLE_ANSWER_EN = (
    "Sorry, I do not have enough information to answer this yet. Please contact the ASHA worker in your area or "
    "your nearest health centre."
)

EDUCATIONAL = r"\b(?:what is|what are|what should i|explain|tell me about|keep in mind|why|how|control|manage|preven(?:t|tion)|screening|avoid|benefits?|harms?|diet|food|precautions?|tips|kya (?:hai|hota|karna|karein|khaye|khana|dhyan)|kaise|kyun|kyo|bachav|bachne|savdhani|dhyan|zaroori|nuksan|samjha|samjhao|samjhaiye|batao|bataiye)\b|क्या\s*(?:है|होता|करें|करना|खाएं|खाना|ध्यान)|क्यों|कैसे|बचाव|बचने|सावधानी|ध्यान|ज़रूरी|जरूरी|नुकसान|समझा|बताओ|उपाय|नियंत्रण|नियंत्रित|कंट्रोल"  # noqa: E501
TOPIC = r"\b(?:diabetes|diabetic|blood pressure|high bp|bp|hypertension|sugar|non.communicable|ncd|asha|exercise|physical activity|tobacco|smoking|cigarette|bidi|gutkha|alcohol|screening|diet|food|khana)\b|मधुमेह|डायबिटीज|डायबिटीज़|रक्तचाप|हाइपरटेंशन|शुगर|बीपी|आशा|व्यायाम|कसरत|एक्सरसाइ[जज़]|तंबाकू|तम्बाकू|टोबैको|धूम्रपान|स्मोकिंग|सिगरेट|बीड़ी|बीडी|गुटखा|शराब|स्क्रीनिंग|डाइट|खाना|भोजन|आहार"  # noqa: E501
STRICT_CLINICAL = r"\b(?:dose|tablet|medicine|medication|treat|diagnos|symptom|result|report|blood sugar level|bp reading|emergency|hospital|scheme|insurance|chest pain|severe pain|suicide|self.harm)\b|दवा|खुराक|इलाज|लक्षण|रिपोर्ट|अस्पताल|योजना|सीने में दर्द|आत्महत्या"  # noqa: E501
LIFESTYLE = r"\b(?:control|manage|diet|food|eat|khane|peene|nutrition|exercise|physical activity|preven(?:t|tion)|lifestyle|keep in mind|dhyan|savdhani|upay)\b|उपाय|सावधानी|ध्यान|नियंत्रण|कंट्रोल|खान|भोजन|आहार|बचाव"  # noqa: E501
MEDICINE_OR_DIAGNOSIS = r"(?<!\bif\s|\bwhen\s)\b(?:you have|take (?:your )?(?:medicine|tablet|pill)|stop (?:your )?(?:medicine|medication)|start (?:your )?(?:medicine|medication)|increase (?:your )?dose|decrease (?:your )?dose)\b|आपको बीमारी|दवा लें|खुराक बदल"  # noqa: E501

QUERY_SCHEMA = {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}, "required": ["query"]}
ANSWER_SCHEMA = {
    "type": "OBJECT",
    "properties": {"answer": {"type": "STRING"}, "usedChunkIds": {"type": "ARRAY", "items": {"type": "STRING"}}},
    "required": ["answer", "usedChunkIds"],
}

DISCOVERY_SQL = text(
    """SELECT d.id, d.title, d.version, d.source,
              count(DISTINCT c.id)::text AS chunks, count(DISTINCT e."chunkId")::text AS embeddings
       FROM knowledge_documents d
       LEFT JOIN knowledge_chunks c ON c."documentId" = d.id AND c."tenantId" = d."tenantId"
       LEFT JOIN knowledge_embeddings e ON e."chunkId" = c.id
       WHERE d."tenantId" = :tenant AND d.status IN ('ACTIVE', 'PUBLISHED')
         AND (d.title || ' ' || d.source) ~* 'asha|आशा'
         AND (d.title || ' ' || d.source) ~* 'ncd|non.communicable|npcdcs|एनसीडी'
       GROUP BY d.id ORDER BY d."createdAt" DESC LIMIT 1"""
)


def classify(question: str) -> dict[str, bool]:
    explicit = js_test(r"\basha\b|\bncd\b|आशा|एनसीडी", "i", question)
    educational = js_test(EDUCATIONAL, "i", question)
    topic = js_test(TOPIC, "i", question)
    strict = js_test(STRICT_CLINICAL, "i", question)
    lifestyle = js_test(LIFESTYLE, "i", question)
    pronoun = not lifestyle and js_test(r"\b(?:my|mine|i have|i am|should i)\b|मेरी|मेरा", "i", question)
    return {"explicit": explicit, "educational": educational and topic, "clinical": strict or pronoun}


def unavailable(hindi: bool) -> dict[str, Any]:
    summary = NO_RELIABLE_ANSWER_HI if hindi else NO_RELIABLE_ANSWER_EN
    return {
        "responseType": "text",
        "content": {"summary": summary, "hi" if hindi else "en": summary},
        "intent": "ASHA_EDUCATION",
        "selectedAgent": "asha-education",
        "safetyStatus": "SAFE",
    }


def needs_english_retrieval_query(question: str) -> bool:
    return js_test(r"[ऀ-ॿ]", "u", question) or js_test(
        r"\b(kya|kaise|kyun|mein|main|nahi|nahin|nhi|nai|hai|hain|hota|hoti|samjha|batao|bare|ke|ki)\b", "i", question
    )


def _numbers(value: str) -> list[str]:
    return js_re(r"\d+(?:[.,]\d+)*", "g").findall(value)


async def english_retrieval_query(question: str) -> str | None:
    try:
        provider = ai_provider()
        if (await provider.health_check()).status != "AVAILABLE":
            return None
        generated = await provider.generate(
            ASHA_QUERY_PREFIX + js_stringify(question),
            GenerateOptions(
                response_format="json",
                temperature=0,
                max_tokens=320,
                thinking_level="MINIMAL",
                telemetry_label="ASHA_ENGLISH_RETRIEVAL_QUERY",
                json_schema=QUERY_SCHEMA,
            ),
        )
        query = (generated.json or {}).get("query")
        if (
            not isinstance(query, str)
            or not js_trim(query)
            or len(query.encode("utf-16-le")) // 2 > 240
            or js_test(r"[ऀ-ॿ]", "u", query)
        ):
            return None
        if _numbers(question) != _numbers(query):
            return None
        named = js_re(r"\b[A-Z][a-z][A-Za-z0-9-]{2,}\b|\b[A-Za-z]+\d+[A-Za-z0-9]*\b", "g").findall(question)
        skip = r"^(What|When|Where|Why|How|Main|Mein|Mujhe|Meri|Asha|Sugar|Diabetes|Tobacco|Roz|High|Blood)$"
        if any(not js_test(skip, "i", term) and term.lower() not in query.lower() for term in named):
            return None
        if js_test(r"\b(not|no|without|never|nahi|nahin|nhi|nai|mat)\b|नहीं|नही|मत", "i", question) and not js_test(
            r"\b(not|no|without|never)\b", "i", query
        ):
            return None
        return js_trim(query)
    except Exception:  # the old code returns null on any failure
        return None


def evidence_search_variant(question: str) -> str | None:
    if js_test(
        r"\d|\b(?:not|no|without|never|nahi|nahin|nhi|nai|mat|dose|medicine|tablet|metformin)\b|नहीं|नही|मत|दवा|खुराक",
        "i",
        question,
    ):
        return None
    if js_test(r"\b(?:sugar|diabetes|diabetic)\b|मधुमेह|डायबिटीज|डायबिटीज़|शुगर", "i", question):
        if js_test(r"\b(?:diet|food|eat|khane|peene|nutrition)\b|खान|भोजन|आहार", "i", question):
            return "diabetes healthy diet nutrition"
        if js_test(r"\b(?:prevent|prevention|bachav)\b|बचाव", "i", question):
            return "diabetes prevention risk reduction"
        if js_test(r"\b(?:explain|what is|samjha\w*|kya hai|baare|bare)\b|समझा|क्या है|बारे में", "i", question):
            return "what is diabetes high blood sugar insulin"
    if js_test(r"\b(?:bp|blood pressure|hypertension)\b|रक्तचाप|बीपी", "i", question) and js_test(
        r"\b(?:screen(?:ing)?|test|check|control|savdhani|precaution)\b|स्क्रीन|जाँच|जांच|नियंत्रण|सावधानी|कंट्रोल|उपाय",
        "i",
        question,
    ):
        return "ASHA high blood pressure screening management reduce salt physical activity healthy diet avoid tobacco"
    if js_test(r"\b(?:exercise|physical activity)\b|व्यायाम|कसरत", "i", question):
        return "physical activity exercise health benefits"
    if js_test(r"\b(?:tobacco|smoking)\b|तंबाकू|तम्बाकू|धूम्रपान", "i", question):
        return "tobacco smoking health risks"
    return None


def _rejection_reason(answer: Any, used: Any, hindi: bool, allowed: list[str]) -> str | None:
    if not isinstance(answer, str) or not js_trim(answer):
        return "empty"
    if len(answer.encode("utf-16-le")) // 2 > 1200:
        return "too_long"
    if hindi and not js_test(r"[ऀ-ॿ]", "u", answer):
        return "not_devanagari"
    if not isinstance(used, list) or not used:
        return "no_citation"
    if any(_js_string(i) not in allowed for i in used):
        return "unknown_citation"
    if js_test(MEDICINE_OR_DIAGNOSIS, "i", answer):
        return "medicine_or_diagnosis_wording"
    return None


def _js_string(value: Any) -> str:
    from app.core.jstext import js_str

    return js_str(value)


async def maybe_answer(
    db: AsyncSession | None, question: str, identity: HostIdentity, correlation_id: str, selected_language: str | None
) -> dict[str, Any] | None:
    intent = classify(question)
    if not intent["explicit"] and not intent["educational"]:
        return None
    if intent["clinical"]:
        return None
    hindi = bool(selected_language and selected_language.startswith("hi")) or (
        not selected_language
        and (
            js_test(r"[ऀ-ॿ]", "u", question)
            or js_test(r"\b(kya|samjha|batao|hai)\b", "i", question)
            or identity.preferred_language == "hi"
        )
    )
    if db is None:
        return unavailable(hindi)
    try:
        rows = (await db.execute(DISCOVERY_SQL, {"tenant": uuid.UUID(identity.tenant_id)})).mappings().all()
    except Exception:
        return unavailable(hindi)
    module = rows[0] if rows else None
    if not module or int(module["chunks"]) == 0 or int(module["embeddings"]) != int(module["chunks"]):
        return unavailable(hindi)
    retrieval_query = await english_retrieval_query(question) if needs_english_retrieval_query(question) else question
    if not retrieval_query:
        logger.warning("ASHA answer validation rejected: reason=search_query_not_made")
        return unavailable(hindi)
    options: dict[str, Any] = {
        "tenant_id": identity.tenant_id,
        "document_id": str(module["id"]),
        "max_results": 3,
        "min_relevance_score": 0.55,
        "max_context_length": 3200,
        "intent": "ASHA_EDUCATION",
        "language": "hi" if hindi else "en",
    }
    try:
        result = await retrieve(db, retrieval_query, **options)
        variant = evidence_search_variant(question)
        bp_section = bool(variant and variant.startswith("ASHA high blood pressure screening management"))
        if variant and variant.lower() != retrieval_query.lower() and (bp_section or not result["matchedChunks"]):
            section = await retrieve(db, variant, **options)
            if section["matchedChunks"]:
                result = section
    except Exception:
        return unavailable(hindi)
    if not result["matchedChunks"]:
        logger.warning("ASHA answer validation rejected: reason=no_matching_passage")
        return unavailable(hindi)
    provider = ai_provider()
    if (await provider.health_check()).status != "AVAILABLE":
        return unavailable(hindi)
    try:
        chunks = result["matchedChunks"]
        allowed = [c["chunkId"] for c in chunks]
        passages = "\n".join(f"[{c['chunkId']}] {c['content']}" for c in chunks)
        prompt = (
            ASHA_PROMPT_PARTS[0] + question + ASHA_PROMPT_PARTS[1] + passages + ASHA_PROMPT_PARTS[2]
            + ASHA_PROMPT_LANGUAGE["hi" if hindi else "en"] + ASHA_PROMPT_PARTS[3]
        )  # fmt: skip
        gen_options = GenerateOptions(
            response_format="json",
            temperature=0,
            max_tokens=640,
            thinking_level="MINIMAL",
            telemetry_label="ASHA_GROUNDED_EDUCATION",
            json_schema=ANSWER_SCHEMA,
        )
        generated = await provider.generate(prompt, gen_options)
        answer = (generated.json or {}).get("answer")
        used = (generated.json or {}).get("usedChunkIds")
        if hindi and isinstance(answer, str) and not js_test(r"[ऀ-ॿ]", "u", answer):
            generated = await provider.generate(
                f"{prompt}\nYour previous answer used Latin script. Respond in Devanagari Hindi only.", gen_options
            )
            answer = (generated.json or {}).get("answer")
            used = (generated.json or {}).get("usedChunkIds")
        reason = _rejection_reason(answer, used, hindi, allowed)
        if reason or not isinstance(answer, str) or not isinstance(used, list):
            logger.warning(
                "ASHA answer validation rejected: reason=%s answerLength=%s usedIds=%s",
                reason,
                len(answer) if isinstance(answer, str) else 0,
                len(used) if isinstance(used, list) else 0,
            )
            return unavailable(hindi)
        claims = js_re(r"\b\d+(?:\.\d+)?\b", "g").findall(js_re(r"(?:^|\s)[1-9][.)]\s+", "gu").sub(" ", answer))
        if any(claim not in passages for claim in claims):
            logger.warning("ASHA answer validation rejected: reason=number_not_in_source")
            return unavailable(hindi)
        checked = await verification.evaluate_turn(question, answer, [c["content"] for c in chunks], correlation_id)
        if not checked["passed"] or checked["clinicalViolationDetected"] or checked["unsupportedClaims"]:
            logger.warning(
                "ASHA answer validation rejected: reason=verification passed=%s clinicalViolation=%s "
                "unsupportedClaims=%s",
                str(checked["passed"]).lower(),
                str(checked["clinicalViolationDetected"]).lower(),
                len(checked["unsupportedClaims"]),
            )
            return unavailable(hindi)
        citations = [
            {
                "documentId": c["documentId"],
                "chunkId": c["chunkId"],
                "version": c.get("documentVersion"),
                "page": (c.get("metadata") or {}).get("page"),
                "section": (c.get("metadata") or {}).get("section"),
            }
            for c in chunks
            if c["chunkId"] in used
        ]
        async with sessionmaker()() as audit_db:
            await log_event(
                audit_db,
                tenant_id=identity.tenant_id,
                subject_abha_ref=identity.external_id,
                acting_principal=identity.external_id,
                correlation_id=correlation_id,
                action="asha_education_answered",
                entity_name="knowledge_document",
                entity_id=str(module["id"]),
                details={"citations": citations},
            )
        summary = js_trim(answer)
        summary = js_re(r"^नमस्ते[!।]?\s*", "u").sub("", summary, count=1)
        summary = js_re(r"\*\*", "gu").sub("", summary)
        summary = js_re(r"(?:^|\s)[1-9][.)]\s+", "gu").sub("\n• ", summary)
        summary = js_re(r"^\s*[-•]\s*", "gmu").sub("• ", summary)
        return {
            "responseType": "text",
            "content": {"summary": summary, "hi" if hindi else "en": summary},
            "intent": "ASHA_EDUCATION",
            "selectedAgent": "asha-education",
            "safetyStatus": "SAFE",
        }
    except Exception:
        return unavailable(hindi)
