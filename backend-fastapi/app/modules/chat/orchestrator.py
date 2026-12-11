"""AiOrchestratorService.orchestrateTurn and its async helpers. Ported from
src/ai/orchestration/ai-orchestrator.service.ts (lines 1169-1228, 1722-1895, 1968-2018, 2193-4429).

Pure parts live in orchestrator_support / orchestrator_content / orchestrator_facility / orchestrator_rules (each pinned
by differential tests). This module keeps the order of every step, audit event and provider call, because the AI
cassettes (parity check 3) replay Gemini only for byte-identical requests in the same order.

LangSmith tracing (TurnTraceContext) is a no-op here: it is active in the old backend only when LANGCHAIN_API_KEY is
set, which is blank in every environment we run (docs/migration-guide.md §8); the tracer is ported with group 7 observability.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import row_json, sessionmaker
from app.core.errors import service_unavailable
from app.core.jsjson import UNDEFINED, js_stringify
from app.core.jsregex import js_re, js_test
from app.core.jstext import collapse_ws, js_str, js_trim
from app.core.security.identity import HostIdentity
from app.integrations.ai import GenerateOptions, ai_provider
from app.modules.audit.service import log_event
from app.modules.chat import orchestrator_content as oc
from app.modules.chat import orchestrator_facility as of
from app.modules.chat.approved_answers import (
    APPROVED_ANSWERS,
    DIALYSIS_QUESTION,
    FARIDABAD_DIALYSIS,
    FREE_DIALYSIS,
    approved_answer_topic,
    bmi_answer,
)
from app.modules.chat.formatter import explicitly_requested_language
from app.modules.chat.intents import detect_language
from app.modules.chat.models import ConversationTurn
from app.modules.chat.orchestrator_rules import detect_identity_mismatch, scoped_scheme_facts
from app.modules.chat.orchestrator_support import (
    GOVERNMENT_LIST_LIMIT,
    IPHS_SERVICE_SEARCH_TERMS,
    basic_education_topic,
)
from app.modules.facilities import directory, matcher
from app.modules.facilities.search import FacilitySearch, search_with_schemes
from app.modules.knowledge.normalizer import KnowledgeQueryNormalizerService
from app.modules.knowledge.retrieval import iphs_service_term_pattern, retrieve, retrieve_iphs_service_chunks
from app.modules.observability.tracer import TurnTraceContext, tracer
from app.modules.patients.service import file_patient, patient_by_reference
from app.modules.prescriptions import context as rx_context
from app.modules.prescriptions.models import Prescription
from app.modules.safety.gate import evaluate_safety
from app.modules.sessions.models import Session

logger = logging.getLogger("AiOrchestratorService")
normalizer = KnowledgeQueryNormalizerService()


@dataclass
class OrchestratorRequest:
    session_id: str
    input_text: str
    correlation_id: str
    identity: HostIdentity
    vda_consent_artifact_id: str | None = None
    language: str | None = None
    prescription_id: str | None = None
    prescription_context_required: bool | None = None
    report_id: str | None = None


def _now_ms() -> int:
    return int(time.time() * 1000)


async def _audit(
    identity: HostIdentity, correlation_id: str, action: str, entity_name: str, entity_id: str, details: dict[str, Any]
) -> None:
    async with sessionmaker()() as audit_db:
        await log_event(
            audit_db,
            tenant_id=identity.tenant_id,
            subject_abha_ref=identity.external_id,
            acting_principal=identity.external_id,
            correlation_id=correlation_id,
            action=action,
            entity_name=entity_name,
            entity_id=entity_id,
            details=details,
        )


class Orchestrator:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ---- async helpers ------------------------------------------------------------------------------------

    async def facility_location(self, session_id: str, text: str, language: str) -> dict[str, Any]:
        current = normalizer.normalize(text, language, "FACILITY_QUERY") or {}
        state, district = current.get("state"), current.get("district")
        if not state or not district:
            session = (
                await self.db.execute(select(Session).where(Session.id == uuid.UUID(session_id)))
            ).scalar_one_or_none()
            if session:
                patient = await patient_by_reference(self.db, str(session.tenant_id), session.subject_abha_ref)
                if patient:
                    if not state and patient.get("state"):
                        state = patient["state"]
                    if not district and patient.get("district"):
                        district = patient["district"]
        if not state or not district:
            history = (
                await self.db.execute(
                    select(ConversationTurn)
                    .where(
                        ConversationTurn.session_id == uuid.UUID(session_id),
                        ConversationTurn.conversation_retention_granted.is_(True),
                    )
                    .order_by(ConversationTurn.created_at.desc())
                    .limit(5)
                )
            ).scalars()
            for turn in history:
                if not turn.input_text:
                    continue
                prior = normalizer.normalize(turn.input_text, language, "FACILITY_QUERY") or {}
                if not state and prior.get("state"):
                    state = prior["state"]
                if not district and prior.get("district"):
                    district = prior["district"]
                if state and district:
                    break
        out: dict[str, Any] = {}
        out["state"] = state if state is not None else UNDEFINED
        out["district"] = district if district is not None else UNDEFINED
        return out

    async def resolve_authorized_patient(self, session_id: str, identity: HostIdentity) -> dict[str, Any]:
        session = None
        patient_ref = identity.external_id
        try:
            session = (
                await self.db.execute(select(Session).where(Session.id == uuid.UUID(session_id)))
            ).scalar_one_or_none()
            if session and session.subject_abha_ref:
                patient_ref = session.subject_abha_ref
        except Exception as err:  # the old code logs and continues
            logger.warning("Failed to find session %s: %s", session_id, err)
        try:
            patient = await patient_by_reference(self.db, identity.tenant_id, patient_ref)
            if not patient:
                patient = file_patient(patient_ref)  # CompositePatientDataProvider.getPatient -> file patients
            return {"patient": patient, "patientRef": patient_ref, "session": session}
        except Exception as err:
            logger.warning("Failed to resolve authorized patient for session %s: %s", session_id, err)
            return {"patient": None, "patientRef": patient_ref, "session": session}

    async def resolve_iphs_levels_for_service(
        self, tenant_id: str, service: str, language: str, state: str | None, correlation_id: str
    ) -> dict[str, Any]:
        try:
            search = next(
                (s for s in IPHS_SERVICE_SEARCH_TERMS if js_test(s["service"][0], s["service"][1], js_trim(service))),
                None,
            )
            terms = [
                t for t in (search["evidenceTerms"] if search else [js_trim(service)]) if iphs_service_term_pattern(t)
            ]
            if not terms:
                return {"levels": [], "sources": [], "evidenceStatus": "NOT_VERIFIED"}
            semantic = await retrieve(
                self.db,
                search["query"]
                if search
                else f"IPHS 2022 diagnostic service {service} appropriate facility level essential desirable",
                tenant_id=tenant_id,
                intent="FACILITY_SERVICE_LEVEL",
                language=language,
                domain="healthcare_facilities",
                category="iphs_2022_facility_standards",
                state=state,
                state_match_mode="INCLUDING_GLOBAL",
                max_results=8,
                min_relevance_score=0.25,
                max_context_length=12000,
            )
            if semantic.get("providerType") != "postgres_pgvector":
                return {"levels": [], "sources": [], "evidenceStatus": "UNAVAILABLE"}
            semantic_evidence = of.iphs2022_evidence(semantic, terms)
            ensure_table = js_test(r"^(?:X-ray|MRI)$", "i", js_trim(service))
            lexical = (
                await retrieve_iphs_service_chunks(self.db, terms, tenant_id, state, 6 if ensure_table else 3) or []
                if ensure_table or len(semantic_evidence["matchedChunks"]) < 3
                else []
            )
            seen: set[str] = set()
            merged = []
            for chunk in [*lexical, *semantic_evidence["matchedChunks"]]:
                if chunk["chunkId"] not in seen:
                    seen.add(chunk["chunkId"])
                    merged.append(chunk)
            retrieved = of.iphs2022_evidence(
                {
                    **semantic,
                    "matchedChunks": merged,
                    "sources": [
                        *semantic["sources"],
                        *[
                            {
                                "title": c.get("title"),
                                "source": c.get("source"),
                                "version": c.get("documentVersion"),
                                "domain": c.get("domain"),
                            }
                            for c in lexical
                        ],
                    ],
                },
                terms,
            )
            if not retrieved["matchedChunks"]:
                return {"levels": [], "sources": [], "evidenceStatus": "NOT_VERIFIED"}
            if js_test(r"^X-ray$", "i", js_trim(service)):
                table = next(
                    (
                        c
                        for c in retrieved["matchedChunks"]
                        if js_test(r"IPHS 2022.*CHC", "i", c.get("title") or "")
                        and js_test(r"Diagnostic Services[\s\S]{0,800}Digital\s*x[\s-]*ray\s+E\b", "i", c["content"])
                    ),
                    None,
                )
                if table:
                    return {
                        "levels": ["CHC"],
                        "sources": [s for s in retrieved["sources"] if s.get("title") == table.get("title")],
                        "evidenceStatus": "VERIFIED",
                    }
            generated = await ai_provider().generate(
                f"{retrieved['formattedKnowledgePrompt']}\n\nRequested service: {js_stringify(service)}\nSelect every IPHS "
                "facility level where the supplied IPHS 2022 text explicitly lists this service or an unambiguous "
                "equivalent. Essential, desirable, and linked services may be selected, but they are not proof that an "
                "individual facility provides the service. If the supplied text does not support the service, return "
                "NOT_VERIFIED and no levels.",
                GenerateOptions(
                    response_format="json",
                    temperature=0,
                    max_tokens=300,
                    thinking_level="MINIMAL",
                    correlation_id=correlation_id,
                    telemetry_label="FACILITY_IPHS_SERVICE_LEVEL",
                    json_schema={
                        "type": "OBJECT",
                        "properties": {
                            "evidenceStatus": {"type": "STRING", "enum": ["VERIFIED", "NOT_VERIFIED"]},
                            "levels": {
                                "type": "ARRAY",
                                "items": {"type": "STRING", "enum": ["HWC_SHC", "HWC_PHC", "CHC", "SDH", "DH"]},
                            },
                        },
                        "required": ["evidenceStatus", "levels"],
                    },
                ),
            )
            data = generated.json or {}
            allowed = ("HWC_SHC", "HWC_PHC", "CHC", "SDH", "DH")
            levels = (
                list(dict.fromkeys(v for v in data["levels"] if isinstance(v, str) and v in allowed))
                if isinstance(data.get("levels"), list)
                else []
            )
            if data.get("evidenceStatus") == "NOT_VERIFIED":
                return {"levels": [], "sources": [], "evidenceStatus": "NOT_VERIFIED"}
            if data.get("evidenceStatus") != "VERIFIED" or not levels:
                return {"levels": [], "sources": [], "evidenceStatus": "UNAVAILABLE"}
            return {"levels": levels, "sources": retrieved["sources"], "evidenceStatus": "VERIFIED"}
        except Exception as err:
            logger.warning("IPHS service-level resolution failed: %s", err)
            return {"levels": [], "sources": [], "evidenceStatus": "UNAVAILABLE"}

    def _result(
        self, start: int, response_type: str, content: dict[str, Any], intent: str, agent: str, safety: str
    ) -> dict[str, Any]:
        return {
            "responseType": response_type,
            "content": content,
            "intent": intent,
            "selectedAgent": agent,
            "safetyStatus": safety,
            "latencyMs": _now_ms() - start,
        }

    # ---- orchestrateTurn --------------------------------------------------------------------------------------

    async def orchestrate_turn(self, req: OrchestratorRequest) -> dict[str, Any]:
        start = _now_ms()
        session_id, input_text, correlation_id, identity = (
            req.session_id,
            req.input_text,
            req.correlation_id,
            req.identity,
        )
        language, prescription_id = req.language, req.prescription_id
        logger.info("[AiOrchestrator] Turn execution started sessionId=%s correlationId=%s", session_id, correlation_id)
        authorized = await self.resolve_authorized_patient(session_id, identity)
        authorized_patient = authorized["patient"]
        authorized_ref = authorized["patientRef"]
        authorized_name = (authorized_patient or {}).get("name")

        rx_ctx = await rx_context.get(session_id)
        if not rx_ctx and js_test(
            r"\b(?:medicine|medicines|medication|dawa|dawai|prescription)\b|दवा|दवाई|दवाइ|पर्ची", "i", input_text
        ):
            rx_ctx = await rx_context.current_verified_for_patient(self.db, session_id, identity)
        rx_language = (
            (rx_ctx or {}).get("pendingMedicationSafetyLanguage")
            or language
            or (await detect_language(input_text) if req.prescription_context_required else None)
            or identity.preferred_language
            or "en"
        )
        if (rx_ctx or {}).get("pendingMedicationSafety"):
            await rx_context.clear_pending_medication_safety(session_id)
        free_care_question = (approved_answer_topic(input_text) or "") in ("FREE_MEDICINES", "FREE_TESTS")
        resolution = (
            None if free_care_question else oc.resolve_prescription_context_question(rx_ctx, input_text, rx_language)
        )
        resolution_kind = (resolution or {}).get("kind")
        lab_report_question = (
            js_test(r"(?:\b(?:sugar|glucose|hba1c)\b|शुगर|ग्लूकोज|एच\s*बी\s*ए\s*वन\s*सी)", "i", input_text)
            and js_test(
                r"(?:\b(?:report|result|value|reading|explain|understand|mean)\b|रिपोर्ट|जांच|जाँच|समझ|नतीजा|परिणाम|मान)",
                "i",
                input_text,
            )
            and resolution_kind != "CLINICAL_MEDICATION_DECISION"
        )
        is_rx_context_turn = bool(resolution)
        is_rx_generation_turn = resolution_kind in ("MEDICINE_EDUCATION", "INVESTIGATION_EDUCATION", "MEDICINE_FOR_BP")
        outbound_question = resolution["question"] if is_rx_generation_turn and resolution else None
        resolved_input = outbound_question or input_text
        latest_prescription = None
        is_rx_explanation_turn = bool(prescription_id)
        try:
            q = select(Prescription).where(
                Prescription.tenant_id == uuid.UUID(identity.tenant_id),
                Prescription.patient_ref == authorized_ref,
                Prescription.session_id == uuid.UUID(session_id),
            )
            if prescription_id:
                q = q.where(Prescription.id == uuid.UUID(prescription_id))
            latest_prescription = (
                await self.db.execute(q.order_by(Prescription.created_at.desc()).limit(1))
            ).scalar_one_or_none()
        except Exception as err:
            logger.error("Failed to lookup latest prescription: %s", err)

        await _audit(
            identity,
            correlation_id,
            "ai_request_started",
            "turn",
            session_id,
            {"sessionId": session_id, "inputLength": len(resolved_input.encode("utf-16-le")) // 2},
        )

        # Prescription-context turns create no trace: the session context and original input stay inside the VDA.
        tr = tracer()
        trace = (
            None
            if is_rx_context_turn or req.prescription_context_required
            else await tr.start_turn(
                session_id=session_id,
                correlation_id=correlation_id,
                input_text=resolved_input,
                language=language,
                tenant_id=identity.tenant_id,
                external_id=identity.external_id,
            )
        )

        request_language = rx_language if is_rx_context_turn else language
        if not request_language:
            if trace:
                request_language = await tr.trace_step(
                    trace,
                    {
                        "name": "language_detection",
                        "runType": "tool",
                        "provider": "sarvam",
                        "necessity": "NECESSARY",
                        "necessityReason": "Language was not provided by client; required external Sarvam language detection.",
                    },
                    lambda: detect_language(resolved_input),
                )
            else:
                request_language = await detect_language(resolved_input)
        elif trace:
            tr.record_step_directly(
                trace,
                {
                    "name": "language_detection",
                    "runType": "tool",
                    "provider": "rule-engine",
                    "model": "client-language",
                    "necessity": "BYPASSED_SAFE",
                    "necessityReason": f'Client explicitly specified language "{js_str(language)}"; avoided redundant Sarvam language detection.',
                },
                {"latencyMs": 0, "executed": False},
            )
        asked = explicitly_requested_language(input_text)
        if asked and not request_language.startswith(asked):
            request_language = asked

        async def pre_safety() -> Any:
            return evaluate_safety(input_text, correlation_id, request_language)

        pre = (
            await tr.trace_step(
                trace,
                {
                    "name": "safety_gate_pre_evaluation",
                    "runType": "tool",
                    "provider": "safety-gate",
                    "necessity": "NECESSARY",
                    "necessityReason": "Mandatory clinical safety gate evaluating cardiac, suicide, and clinical red flags.",
                },
                pre_safety,
            )
            if trace
            else await pre_safety()
        )
        if pre.status != "SAFE":
            return await self._pre_safety_response(req, pre, request_language, resolved_input, start, trace)

        identity_check = detect_identity_mismatch(input_text, authorized_name)
        if identity_check["isMismatch"]:
            logger.warning("[AiOrchestrator] Identity mismatch blocked: session=%s", session_id)
            hindi = request_language.startswith("hi")
            auth_name, claimed = identity_check["authorizedName"], identity_check["claimedName"]
            message = (
                f"अभी {auth_name} की प्रोफ़ाइल खुली है। {claimed} की जानकारी देखने के लिए ऐप में उनकी प्रोफ़ाइल चुनें।"
                if hindi
                else f"You're currently using {auth_name}'s profile. To access {claimed}'s health information, please "
                f"switch to {claimed}'s profile in the app."
            )
            content = {
                "summary": message,
                request_language: message,
                "actions": [{"label": "प्रोफ़ाइल बदलें" if hindi else "Switch Profile", "action": "SWITCH_PROFILE"}],
            }
            if trace:
                await tr.end_turn(
                    trace,
                    {
                        "responseType": "text",
                        "content": content,
                        "intent": "UNKNOWN",
                        "selectedAgent": "rbac-identity-guard",
                        "safetyStatus": "IDENTITY_ACCESS_RESTRICTED",
                    },
                )
            return self._result(start, "text", content, "UNKNOWN", "rbac-identity-guard", "IDENTITY_ACCESS_RESTRICTED")

        hindi_education = request_language.startswith("hi")
        education = (
            basic_education_topic(input_text, (authorized_patient or {}).get("age"))
            if not prescription_id and not resolution
            else None
        )
        if education in ("FEVER", "HBA1C"):
            return self._result(
                start, "text", _education_content(education, hindi_education, request_language),
                "GENERAL_HEALTH_QUERY" if education == "FEVER" else "LAB_RESULT_QUERY",
                "general-health-education", "SAFE",
            )  # fmt: skip

        approved_topic = approved_answer_topic(input_text) if not prescription_id and not resolution else None
        bmi = bmi_answer(input_text) if not prescription_id and not resolution else None
        if approved_topic or bmi:
            return await self._approved_answer(req, approved_topic, bmi, request_language, start)

        if resolution_kind == "CLINICAL_MEDICATION_DECISION" and resolution:
            content = oc.clinical_deflection_content(request_language, False, resolution["decision"], input_text)
            await _audit(
                identity, correlation_id, "clinical_question_deflected", "turn", session_id,
                {"authorityCategory": "CLINICAL_QUESTION"},
            )  # fmt: skip
            return self._result(start, "text", content, "ADHERENCE_QUERY", "authority-boundary", "SAFE")

        if resolution_kind in ("ADHERENCE_STATUS", "REFILL_SUPPORT") and resolution:
            hindi = request_language.startswith("hi")
            if resolution_kind == "REFILL_SUPPORT":
                message = (
                    "दवा खत्म हो रही है तो अपनी पर्ची लेकर डॉक्टर या कम्युनिटी हेल्थ ऑफिसर (CHO) से दवा लें। अपने मन से दवा न बंद करें और न ही बदलें।"
                    if hindi
                    else "If your medicine is running out, take your prescription to your doctor or Community Health Officer (CHO) to get more. Do not stop or change your medicine on your own."
                )
            elif resolution["question"] == "CORRECTION":
                if js_test(r"\b(?:yesterday|kal)\b|कल", "i", input_text):
                    message = (
                        "कल का रिकॉर्ड अभी बदला नहीं जा सकता। मैंने कुछ नहीं बदला है।"
                        if hindi
                        else "Yesterday’s record cannot be changed yet. I have not changed anything."
                    )
                else:
                    message = (
                        "आज की दवा के लिए “दवाइयाँ” में उसी दवा और समय पर “नहीं ली” चुनें। मैंने अभी कुछ नहीं बदला है।"
                        if hindi
                        else "For today’s dose, open Medicines and choose “Not taken” for that medicine and time. I have not changed anything."
                    )
            else:
                message = (
                    "दवा लेने या छूटने की जानकारी आपके फ़ोन में “दवाइयाँ” वाले हिस्से में है। कृपया वहाँ देखें।"
                    if hindi
                    else "Your taken and missed doses are saved in Medicines on this phone. Please check there."
                )
            return self._result(
                start,
                "text",
                {"summary": message, request_language: message},
                "ADHERENCE_QUERY",
                "medication-adherence",
                "SAFE",
            )

        state = _TurnState(
            req=req,
            start=start,
            request_language=request_language,
            resolution=resolution,
            rx_ctx=rx_ctx,
            authorized_patient=authorized_patient,
            authorized_ref=authorized_ref,
            latest_prescription=latest_prescription,
            is_rx_explanation_turn=is_rx_explanation_turn,
            is_rx_generation_turn=is_rx_generation_turn,
            is_rx_context_turn=is_rx_context_turn,
            lab_report_question=lab_report_question,
            resolved_input=resolved_input,
            trace=trace,
        )
        return await self._prescription_pipeline(state)

    async def _pre_safety_response(
        self,
        req: OrchestratorRequest,
        pre: Any,
        request_language: str,
        resolved_input: str,
        start: int,
        trace: TurnTraceContext | None,
    ) -> dict[str, Any]:
        """TS 2397-2501: the safety gate blocked the turn (emergency escalation or withheld medicine change)."""
        identity, session_id = req.identity, req.session_id
        escalate = pre.status == "ESCALATION_REQUIRED"
        safety_status = "ESCALATED_BY_RULE" if escalate else "WITHHELD_BY_RULE"
        response_type = "escalation" if escalate else "text"
        safe_message = pre.patient_safe_message or (
            "सुरक्षा कारणों से इस अनुरोध पर सामान्य उत्तर उपलब्ध नहीं है।"
            if request_language.startswith("hi")
            else "A normal response is not available for this request because of safety policy."
        )
        facilities: list[Any] = []
        cards: list[Any] = []
        if escalate:
            location = await self.facility_location(session_id, resolved_input, request_language)
            if location.get("state") or location.get("district"):
                results = await search_with_schemes(
                    self.db,
                    identity.tenant_id,
                    FacilitySearch(
                        state=location.get("state") or None,
                        district=location.get("district") or None,
                        emergency=True,
                        limit=5,
                    ),
                )
                content = of.facility_content(results, location, request_language, None, True)
                facilities, cards = content["facility_results"], content["cards"]
        await _audit(
            identity, req.correlation_id, "ai_pre_generation_safety_blocked", "turn", session_id,
            {"intent": "SAFETY_PRECEDENCE", "ruleId": pre.rule_id},
        )  # fmt: skip
        if response_type == "escalation":
            content = {
                "escalation_id": pre.rule_id or "SAFETY_ESCALATION",
                "reason": safe_message,
                "summary": safe_message,
                "assigned_role": "CLINICIAN",
            }
            if facilities:
                content["facility_results"] = facilities
            if cards:
                content["cards"] = cards
            if facilities:
                content["emergency_capability_note"] = (
                    "उपलब्ध रिकॉर्ड में emergency सुविधा की पुष्टि नहीं है।"
                    if request_language.startswith("hi")
                    else "Available records do not confirm emergency capability."
                )
        else:
            content = {"summary": safe_message, request_language: safe_message}
        if trace:
            await tracer().end_turn(
                trace,
                {
                    "responseType": response_type,
                    "content": content,
                    "intent": "UNKNOWN",
                    "selectedAgent": "safety-gate",
                    "safetyStatus": safety_status,
                },
            )
        return self._result(start, response_type, content, "UNKNOWN", "safety-gate", safety_status)

    async def _approved_answer(
        self, req: OrchestratorRequest, topic: str | None, bmi: dict[str, Any] | None, request_language: str, start: int
    ) -> dict[str, Any]:
        """TS 2595-2705: Dr. Garima's fixed answers, plus nearby government facilities for free care."""
        lang = "hi" if request_language.startswith("hi") else "en"
        answer = dict(bmi[lang] if bmi else APPROVED_ANSWERS[topic or ""][lang])
        free_care = topic in ("FREE_MEDICINES", "FREE_TESTS")
        location = await self.facility_location(req.session_id, req.input_text, request_language) if free_care else {}
        if topic == "FREE_TESTS" and js_test(DIALYSIS_QUESTION[0], DIALYSIS_QUESTION[1], req.input_text):
            district = location.get("district") or ""
            faridabad = js_test(r"faridabad|फरीदाबाद|फ़रीदाबाद", "iu", f"{req.input_text} {district}")
            answer["bullets"] = [
                *answer["bullets"],
                FREE_DIALYSIS[lang],
                *([FARIDABAD_DIALYSIS[lang]] if faridabad else []),
            ]
        government_cards: list[Any] = []
        if free_care and (location.get("district") or location.get("state")):
            try:
                results = await search_with_schemes(
                    self.db,
                    req.identity.tenant_id,
                    FacilitySearch(
                        state=location.get("state") or None,
                        district=location.get("district") or None,
                        hospital_type="PUBLIC",
                        limit=GOVERNMENT_LIST_LIMIT,
                    ),
                )
                government_cards = of.facility_content(results, location, lang, None, False, None, True)["cards"]
            except Exception:  # the approved answer stands on its own if the list is unavailable
                government_cards = []
        place = location.get("district") or location.get("state") or ""
        sections: list[dict[str, Any]] = []
        if answer["bullets"]:
            sections.append({"bullets": answer["bullets"]})
        if answer.get("link"):
            sections.append({"body": f"{answer['link']['text']}\n{answer['link']['url']}"})
        if government_cards:
            sections.append(
                {
                    "body": f"{place} के पास के सरकारी अस्पताल और स्वास्थ्य केंद्र:"
                    if lang == "hi"
                    else f"Government hospitals and health centres near you in {place}:"
                }
            )
        content: dict[str, Any] = {
            "summary": answer["summary"],
            request_language: answer["summary"],
            "sections": sections,
        }
        if government_cards:
            content["cards"] = government_cards
        intent = "GOVERNMENT_SCHEME_QUERY" if free_care else "GENERAL_HEALTH_QUERY"
        return self._result(start, "text", content, intent, "approved-answer", "SAFE")

    async def _prescription_pipeline(self, s: _TurnState) -> dict[str, Any]:
        """TS 2741-3060: prescription status, medicine lists, reminders and the untrusted-upload guard."""
        req, identity = s.req, s.req.identity
        resolution, rx_ctx, lang = s.resolution, s.rx_ctx, s.request_language
        kind = (resolution or {}).get("kind")
        prescriptions: list[Prescription] = []
        try:
            prescriptions = list(
                (
                    await self.db.execute(
                        select(Prescription)
                        .where(
                            Prescription.tenant_id == uuid.UUID(identity.tenant_id),
                            Prescription.patient_ref == s.authorized_ref,
                        )
                        .order_by(Prescription.created_at.desc())
                    )
                ).scalars()
            )
        except Exception as err:
            logger.warning("Failed to query patient prescriptions: %s", err)
        latest = prescriptions[0] if prescriptions else None
        previous_verified = next(
            (p for i, p in enumerate(prescriptions) if i > 0 and p.verification_status == "VERIFIED"), None
        )
        latest_pending = (
            bool(latest)
            and latest is not None
            and latest.verification_status
            in (
                "PENDING_VERIFICATION",
                "UNVERIFIED",
            )
        )
        multiple_with_new_pending = bool(previous_verified) and latest_pending
        first_time_pending = not previous_verified and latest_pending
        hi = lang.startswith("hi")
        first_pending_message = (
            "आपकी पर्ची की जाँच कम्युनिटी हेल्थ ऑफिसर (CHO) कर रहे हैं। जाँच पूरी होने के बाद आपकी दवाइयाँ यहाँ दिखेंगी।"
            if hi
            else "The Community Health Officer (CHO) is checking your prescription. Your medicines will show here once it is approved."
        )
        new_pending_message = (
            "आपकी नई पर्ची पहले वाली से अलग है। इसे यहाँ केवल कम्युनिटी हेल्थ ऑफिसर (CHO) की मंज़ूरी के बाद ही अपडेट किया जा सकता है। कम्युनिटी हेल्थ ऑफिसर (CHO) अभी पर्ची की जाँच कर रहे हैं। कृपया कुछ समय बाद दोबारा कोशिश करें। तब तक दवा के बारे में अपने नजदीकी डॉक्टर या CHO से पूछें।"
            if hi
            else "Your new prescription is different from the old one. It can be updated here only after the Community Health Officer (CHO) approves it. The CHO is checking it now. Please try again after some time. Until then, ask your nearest doctor or CHO about your medicines."
        )

        def reply(message: str, intent: str, agent: str) -> dict[str, Any]:
            return self._result(s.start, "text", {"summary": message, lang: message}, intent, agent, "SAFE")

        if kind == "PRESCRIPTION_STATUS":
            status = latest.verification_status if latest else None
            if not latest:
                message = "अभी आपकी कोई पर्ची अपलोड नहीं हुई है।" if hi else "You have not uploaded a prescription yet."
            elif multiple_with_new_pending:
                message = new_pending_message
            elif first_time_pending:
                message = first_pending_message
            elif status == "VERIFIED":
                message = (
                    "आपकी पर्ची की जाँच पूरी हो गई है। आपकी दवाइयाँ तैयार हैं।"
                    if hi
                    else "Your prescription has been checked and your medicines are ready."
                )
            elif status == "REJECTED":
                message = (
                    "आपकी पर्ची मंज़ूर नहीं हुई। कृपया डॉक्टर की पर्ची दोबारा अपलोड करें, या स्वास्थ्य केंद्र पर बात करें।"
                    if hi
                    else "Your prescription was not approved. Please upload your doctor’s prescription again, or talk to your health centre."
                )
            elif status == "NEEDS_RESUBMISSION":
                message = (
                    "पर्ची की फ़ोटो साफ़ नहीं आई। कृपया पर्ची की साफ़ फ़ोटो दोबारा भेजें।"
                    if hi
                    else "The prescription photo was not clear. Please send a clear photo again."
                )
            else:
                message = "आपकी पर्ची की जाँच अभी बाकी है।" if hi else "Your prescription is still waiting to be checked."
            return reply(message, "PRESCRIPTION_QUERY", "prescription-status")

        has_medicines = bool((rx_ctx or {}).get("medicines"))
        if kind == "MEDICINE_LIST":
            if multiple_with_new_pending:
                return reply(new_pending_message, "MEDICATION_QUERY", "medication-agent")
            if not has_medicines:
                message = (
                    first_pending_message
                    if first_time_pending
                    else ("अभी आपकी कोई मंज़ूर दवा नहीं है।" if hi else "You have no approved medicines yet.")
                )
                return reply(message, "MEDICATION_QUERY", "medication-agent")

        if kind == "REMINDER_FACT" and not has_medicines:
            if first_time_pending:
                message = (
                    "आपकी पर्ची की जाँच कम्युनिटी हेल्थ ऑफिसर (CHO) कर रहे हैं। जाँच पूरी होने के बाद रिमाइंडर लगाए जा सकेंगे।"
                    if hi
                    else "The Community Health Officer (CHO) is checking your prescription. Reminders can be set once it is approved."
                )
            else:
                message = (
                    "अभी कोई मंज़ूर दवा या रिमाइंडर का समय नहीं है।"
                    if hi
                    else "There is no approved medicine or reminder time yet."
                )
            return reply(message, "MEDICATION_QUERY", "medication-reminder-service")

        if rx_ctx and resolution and kind in ("MEDICINE_LIST", "MEDICINE_FACT", "REMINDER_FACT", "INVESTIGATION_LIST"):
            content = oc.prescription_context_direct_content(rx_ctx, resolution, "hi" if hi else lang)
            name = (s.authorized_patient or {}).get("name")
            if name and js_test(
                r"\b(?:what is my name|what's my name|who am i)\b|मेरा नाम क्या है|मेरी पहचान क्या है", "i", req.input_text
            ):
                prefix = f"अभी {name} की प्रोफ़ाइल खुली है। " if hi else f"You are using {name}'s profile. "
                content["summary"] = f"{prefix}{content['summary']}"
                content[lang] = content["summary"]
            content["provenance"] = "REMINDER" if kind == "REMINDER_FACT" else "PRESCRIPTION"
            field_count = (
                len(rx_ctx["reminders"]) if kind == "REMINDER_FACT"
                else len(rx_ctx["medicines"]) if kind == "MEDICINE_LIST"
                else 1 if kind == "MEDICINE_FACT"
                else len(rx_ctx["investigations"])
            )  # fmt: skip
            await _audit(
                identity, req.correlation_id, "prescription_session_context_used", "turn", req.session_id,
                {"contextType": kind, "contextFieldCount": field_count, "piiRedacted": True},
            )  # fmt: skip
            return self._result(
                s.start, "text", content,
                "PRESCRIPTION_QUERY" if kind == "INVESTIGATION_LIST" else "MEDICATION_QUERY",
                "medication-reminder-service" if kind == "REMINDER_FACT" else "medication-agent",
                "SAFE",
            )  # fmt: skip

        if req.prescription_context_required and not resolution and not s.lab_report_question:
            return self._result(
                s.start, "text", oc.unmatched_prescription_content(rx_ctx, lang),
                "PRESCRIPTION_QUERY", "medication-agent", "SAFE",
            )  # fmt: skip

        lp = s.latest_prescription
        if s.is_rx_explanation_turn and (
            not lp
            or lp.extraction_status not in ("EXTRACTED", "APPROVED")
            or not isinstance(lp.medications, list)
            or not lp.medications
        ):
            message = (
                "इस फाइल में मुझे दवाइयों की जानकारी नहीं मिली। कृपया पर्ची की साफ फोटो या PDF दोबारा अपलोड करें।"
                if hi
                else "I could not find medicine information in this file. Please upload a clear prescription photo or PDF again."
            )
            await _audit(
                identity, req.correlation_id, "prescription_explanation_blocked_untrusted_extraction", "prescription",
                str(lp.id) if lp else (req.prescription_id or req.session_id),
                {
                    "extractionStatus": lp.extraction_status if lp else "NOT_FOUND",
                    "medicinesCount": len(lp.medications or []) if lp else 0,
                },
            )  # fmt: skip
            if s.trace:
                tracer().record_step_directly(
                    s.trace,
                    {
                        "name": "prescription_source_isolation_guard",
                        "runType": "tool",
                        "provider": "rule-engine",
                        "necessity": "NECESSARY",
                        "necessityReason": "Blocks untrusted or empty prescription extraction before medication explanation generation.",
                    },
                    {"latencyMs": 0},
                )
                await tracer().end_turn(
                    s.trace,
                    {
                        "responseType": "text",
                        "content": {"summary": message, lang: message},
                        "intent": "PRESCRIPTION_QUERY",
                        "selectedAgent": "prescription-source-isolation-guard",
                        "safetyStatus": "SAFE",
                    },
                )
            return self._result(
                s.start, "text", {"summary": message, lang: message},
                "PRESCRIPTION_QUERY", "prescription-source-isolation-guard", "SAFE",
            )  # fmt: skip
        return await self._after_prescription(s, prescriptions, multiple_with_new_pending, first_time_pending)

    async def _build_clinical_context(self, request: dict[str, Any]) -> dict[str, Any]:
        """ClinicalContextService.buildContext(request); the request keeps the TS camelCase keys."""
        from app.modules.clinical.service import clinical_context_service

        result: dict[str, Any] = await clinical_context_service(self.db).build_context(request)  # type: ignore[arg-type,assignment]
        return result

    async def _after_prescription(
        self,
        s: _TurnState,
        prescriptions: list[Prescription],
        multiple_with_new_pending: bool,
        first_time_pending: bool,
    ) -> dict[str, Any]:
        """TS 3064-3311: lab-report facts, Gemini classification, authority boundaries, triage, teleconsultation."""
        req, identity, lang = s.req, s.req.identity, s.request_language
        resolution = s.resolution
        if s.lab_report_question:
            report = None
            if req.vda_consent_artifact_id:
                try:
                    report = await self._build_clinical_context(
                        {
                            "sessionId": req.session_id,
                            "tenantId": identity.tenant_id,
                            "subjectAbhaRef": identity.external_id,
                            "vdaConsentArtifactId": req.vda_consent_artifact_id,
                            "intent": "LAB_RESULT_QUERY",
                            "requiredRecordCategories": ["LAB_REPORT", "INVESTIGATION"],
                            "correlationId": req.correlation_id,
                        }
                    )
                except Exception:  # missing consent or records are not evidence of a result
                    report = None
            requested = (
                r"hba1c|glycated|glycosylated"
                if js_test(r"hba1c|एच\s*बी\s*ए\s*वन\s*सी", "i", req.input_text)
                else r"glucose|sugar|शुगर"
            )
            matching = [
                i for i in ((report or {}).get("labResults") or []) if js_test(requested, "i", i.get("testName") or "")
            ]
            hi = lang.startswith("hi")
            critical = any(js_test(r"critical|panic|गंभीर", "i", i.get("interpretation") or "") for i in matching)
            if matching:
                summary = "आपकी उपलब्ध रिपोर्ट में यह दर्ज है:" if hi else "Your available report records:"
            else:
                summary = (
                    "मुझे आपकी शुगर रिपोर्ट का परिणाम नहीं मिला। कृपया रिपोर्ट चुनें या साझा करें।"
                    if hi
                    else "I could not find your sugar report result. Please select or share the report."
                )
            bullets = []
            for item in matching[:5]:
                value = item.get("value") or ("मान उपलब्ध नहीं" if hi else "value unavailable")
                unit = f" {item['unit']}" if item.get("unit") else ""
                rng = (
                    f" ({'रिपोर्ट की सीमा' if hi else 'reported range'}: {item['referenceRange']})"
                    if item.get("referenceRange")
                    else ""
                )
                bullets.append(f"{item.get('testName')}: {value}{unit}{rng}")
            guidance = (
                (
                    "रिपोर्ट में गंभीर परिणाम लिखा है। जल्द डॉक्टर से बात करें; तबीयत बिगड़ रही हो तो 108/112 पर कॉल करें।"
                    if hi
                    else "The report marks a result as critical. Speak to a doctor promptly; if you feel unwell or worse, call 108/112."
                )
                if critical
                else (
                    "इन मानों का मतलब और इलाज के बारे में डॉक्टर या CHO से बात करें।"
                    if hi
                    else "Ask a doctor or CHO what these results mean for your care."
                )
            )
            content: dict[str, Any] = {"summary": summary, lang: summary}
            if bullets:
                content["sections"] = [
                    {"title": "रिपोर्ट के दर्ज मान" if hi else "Recorded results", "bullets": bullets},
                    {"body": guidance},
                ]
            return self._result(s.start, "text", content, "LAB_RESULT_QUERY", "clinical-record-facts", "SAFE")

        history = ""
        if not s.is_rx_explanation_turn and not s.is_rx_context_turn:
            try:
                from app.modules.chat.history import get_recent_turn_history

                history = await get_recent_turn_history(self.db, req.session_id, 3, 1000)
            except Exception as err:
                logger.warning("Classification history retrieval failed: %s", err)
        s.history = history
        if s.is_rx_context_turn:
            meta: dict[str, Any] = {
                "intent": "PRESCRIPTION_QUERY"
                if (resolution or {}).get("kind") == "INVESTIGATION_EDUCATION"
                else "MEDICATION_QUERY",
                "authorityCategory": "MEDICATION_ADHERENCE",
                "confidence": 1,
                "requiresClinicalContext": False,
                "requiredRecordCategories": [],
                "language": lang,
                "safetySensitivity": "HIGH",
                "classifiedBy": "RULE_ENGINE",
                "knowledgeRequired": False,  # isPrescriptionGuidelineTurn is always false
                "responseRequirements": [],
            }
        else:
            from app.modules.chat.intents import IntentClassifierService

            async def classify() -> dict[str, Any]:
                return await IntentClassifierService().classify_intent(
                    s.resolved_input, lang, req.correlation_id, history
                )

            meta = (
                await tracer().trace_step(
                    s.trace,
                    {
                        "name": "intent_classification",
                        "runType": "llm",
                        "provider": "gemini",
                        "model": "gemini-3.5-flash",
                        "necessity": "NECESSARY",
                        "necessityReason": "Classifies patient intent and extracts semantic requirements.",
                    },
                    classify,
                )
                if s.trace
                else await classify()
            )
        s.meta = meta
        authority = meta["authorityCategory"]
        if authority in ("CLINICAL_QUESTION", "POSSIBLE_EMERGENCY"):
            from app.modules.chat.orchestrator_support import clinical_question_kind

            content = oc.clinical_deflection_content(
                meta["language"],
                authority == "POSSIBLE_EMERGENCY",
                clinical_question_kind(req.input_text),
                req.input_text,
            )
            await _audit(
                identity, req.correlation_id, "clinical_question_deflected", "turn", req.session_id,
                {"authorityCategory": authority},
            )  # fmt: skip
            return self._result(s.start, "text", content, meta["intent"], "authority-boundary", "SAFE")
        if authority == "OUT_OF_SCOPE" and meta["intent"] != "GREETING":
            return self._result(
                s.start, "text", oc.out_of_scope_content(meta["language"]), meta["intent"], "authority-boundary", "SAFE"
            )
        intent = meta["intent"]
        mismatch = (
            (
                authority == "MEDICATION_ADHERENCE"
                and intent not in ("ADHERENCE_QUERY", "MEDICATION_QUERY", "PRESCRIPTION_QUERY")
            )
            or (
                authority == "FACILITY_NAVIGATION"
                and intent not in ("FACILITY_QUERY", "REFERRAL_QUERY", "TELECONSULTATION_QUERY")
            )
            or (authority == "SCHEME_ENTITLEMENT" and intent != "GOVERNMENT_SCHEME_QUERY")
        )
        confidence = meta["confidence"]
        low_confidence = isinstance(confidence, int | float) and not isinstance(confidence, bool) and confidence < 0.65
        if mismatch or authority == "UNCERTAIN" or intent == "UNKNOWN" or low_confidence:
            content = oc.triage_content(meta["language"])
            await _audit(
                identity, req.correlation_id, "ai_intent_triage_requested", "turn", req.session_id,
                {"confidence": confidence, "classifiedIntent": intent},
            )  # fmt: skip
            if s.trace:
                await tracer().end_turn(
                    s.trace,
                    {
                        "responseType": "text",
                        "content": content,
                        "intent": "UNKNOWN",
                        "selectedAgent": "triage",
                        "safetyStatus": "SAFE",
                    },
                )
            return self._result(s.start, "text", content, "UNKNOWN", "triage", "SAFE")

        from app.modules.agents.registry import AgentRegistryService, AgentRouterService

        agent = AgentRouterService(AgentRegistryService.with_all_agents()).select_agent(intent)
        s.agent = agent
        if intent == "TELECONSULTATION_QUERY" and agent is not None:
            agent_result = await agent.process(
                {
                    "sessionId": req.session_id,
                    "inputText": s.resolved_input,
                    "intentMetadata": meta,
                    "correlationId": req.correlation_id,
                }
            )
            raw = agent_result["content"]
            content = raw if isinstance(raw, dict) else {"summary": js_str(raw)}
            if s.trace:
                tracer().record_step_directly(
                    s.trace,
                    {
                        "name": "teleconsultation_governed_flow",
                        "runType": "tool",
                        "necessity": "NECESSARY",
                        "necessityReason": "Governed navigation flow executed deterministically, avoiding LLM generation cost.",
                    },
                    {"latencyMs": 0},
                )
                await tracer().end_turn(
                    s.trace,
                    {
                        "responseType": agent_result["responseType"],
                        "content": content,
                        "intent": intent,
                        "selectedAgent": agent.agent_id,
                        "safetyStatus": "SAFE",
                    },
                )
            return self._result(s.start, agent_result["responseType"], content, intent, agent.agent_id, "SAFE")
        return await self._knowledge_and_generation(s)

    async def _target_state(self, session_id: str) -> str | None:
        session = (
            await self.db.execute(select(Session).where(Session.id == uuid.UUID(session_id)))
        ).scalar_one_or_none()
        if not session:
            return None
        patient = await patient_by_reference(self.db, str(session.tenant_id), session.subject_abha_ref)
        state = (patient or {}).get("state")
        if state:
            if js_test(r"^himachal", "i", state):
                return "HIMACHAL_PRADESH"
            if js_test(r"^haryana", "i", state):
                return "HARYANA"
            if js_test(r"^delhi", "i", state):
                return "Delhi"
        return None

    async def _facility_branch(self, s: _TurnState, meta: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
        """TS 3471-3631: tenant-scoped facility discovery. Returns (facilityResults, deterministicFacilityContent)."""
        req, identity = s.req, s.req.identity
        lang, intent = meta["language"], meta["intent"]
        reqs = meta.get("requirements") or {}
        location = await self.facility_location(req.session_id, s.resolved_input, lang)
        lowered = s.resolved_input.lower()
        if reqs.get("district") and reqs["district"].lower() in lowered:
            location["district"] = reqs["district"]
        if reqs.get("state") and reqs["state"].lower() in lowered:
            location["state"] = reqs["state"]
        scheme = reqs.get("scheme")
        asks_government = js_test(r"\b(?:sarkari|sarkaari|government|govt)\b|सरकारी", "iu", s.resolved_input)
        hospital_type = reqs["facilityType"] if reqs.get("facilityType") is not None else (
            "PUBLIC" if asks_government else None
        )  # fmt: skip
        requested_service = reqs.get("service")
        government_list = hospital_type == "PUBLIC"
        low_cost = reqs.get("costPreference") == "LOW_COST"
        if not (location.get("state") or location.get("district")):
            summary = (
                "आप किस शहर या जिले में अस्पताल ढूंढ रहे हैं?"
                if lang == "hi"
                else "Which city or district are you looking for a hospital in?"
            )
            return [], {"summary": summary, lang: summary, "cards": [], "facility_results": [], "knowledge_sources": []}

        def opt(value: Any) -> Any:
            return None if value is UNDEFINED else value

        state, district = opt(location.get("state")), opt(location.get("district"))
        city, locality = opt(location.get("city")), opt(location.get("locality"))
        referral_levels = (
            ["SECONDARY", "DISTRICT"] if intent == "REFERRAL_QUERY" and not reqs.get("referralLevel") else []
        )

        def filters(**extra: Any) -> FacilitySearch:
            return FacilitySearch(
                state=state, district=district, city=city, locality=locality, scheme=scheme,
                hospital_type=hospital_type, referral_level=reqs.get("referralLevel"),
                referral_levels=referral_levels, **extra,
            )  # fmt: skip

        service_context: dict[str, Any] | None = None
        results: list[dict[str, Any]] = []
        if requested_service:
            iphs = await self.resolve_iphs_levels_for_service(
                identity.tenant_id, requested_service, lang, state, req.correlation_id
            )
            explicit_level = reqs.get("iphsLevel")
            if iphs["evidenceStatus"] != "VERIFIED":
                levels: list[str] = []
            elif explicit_level:
                levels = [lv for lv in iphs["levels"] if lv == explicit_level]
            else:
                levels = iphs["levels"]
            service_context = {
                "requestedService": requested_service,
                "appropriateIphsLevels": levels,
                "lowCostPreference": low_cost,
                "matchedSourceValues": [],
                "iphsSources": iphs["sources"],
                "iphsEvidenceStatus": iphs["evidenceStatus"],
            }
            if iphs["evidenceStatus"] == "VERIFIED" and levels:
                # The IPHS result selects the level; the read-only NHA directory identifies real facilities at it.
                candidates = of.directory_facility_results(
                    directory.find(
                        state=state, district=district, ownership=hospital_type,
                        prefer_ownership="PUBLIC" if low_cost else None,
                        scheme=scheme, iphs_levels=levels, limit=50,
                    ),
                    directory.source(),
                )  # fmt: skip
                matched = matcher.match_source_values(
                    [requested_service, *(reqs.get("serviceAliases") or [])],
                    matcher.collect_source_values(candidates),
                )
                service_context["matchedSourceValues"] = matched
                results = matcher.prioritize_candidates(candidates, matched)[:5]
            if not results:  # nearby facilities by location only; no service level is claimed for them
                results = await search_with_schemes(self.db, identity.tenant_id, filters(limit=5))
                service_context["appropriateIphsLevels"] = []
        else:
            results = await search_with_schemes(
                self.db,
                identity.tenant_id,
                filters(iphs_level=reqs.get("iphsLevel"), limit=GOVERNMENT_LIST_LIMIT if government_list else 5),
            )
        content = of.facility_content(
            results, location, lang, scheme, False, service_context, government_list and not service_context
        )
        return [r["facility"] for r in results], content

    async def _scheme_branch(self, s: _TurnState, meta: dict[str, Any], normalized: dict[str, Any] | None) -> list[Any]:
        """TS 3633-3687: structured Scheme rows for the (optional) canonical scheme."""
        from app.modules.knowledge.terminology import TerminologyResolverService
        from app.modules.schemes.service import list_schemes

        tenant = s.req.identity.tenant_id
        location = normalized or normalizer.normalize(s.resolved_input, meta["language"], meta["intent"])
        state = (location or {}).get("state")
        resolver = TerminologyResolverService()
        canonical = (
            None
            if meta.get("schemeInformationType") == "SCHEME_AVAILABILITY"
            else resolver.normalize_scheme_lookup_query(
                (meta.get("requirements") or {}).get("scheme"), s.resolved_input
            )
        )
        results: list[Any] = await list_schemes(self.db, tenant, state=state, query=canonical)
        if not results and canonical:
            target = resolver.resolve_canonical_scheme(canonical)
            if target:
                every = await list_schemes(self.db, tenant, state=state)
                results = [
                    x
                    for x in every
                    if resolver.resolve_canonical_scheme(f"{x.scheme_id or ''} {x.name or ''}") == target
                ]
        return results

    async def _knowledge_and_generation(self, s: _TurnState) -> dict[str, Any]:
        """TS 3359-4429: knowledge retrieval, facility/scheme evidence, prompt assembly, generation, post-generation
        safety, RAGAS gate, formatting, audit and RAG trace."""
        from app.modules.agents.knowledge_mapper import AgentKnowledgeMapper
        from app.modules.chat.asha import NO_RELIABLE_ANSWER_EN, NO_RELIABLE_ANSWER_HI
        from app.modules.chat.formatter import ConversationResponseFormatter
        from app.modules.chat.prompts import build_system_prompt
        from app.modules.chat.verification import evaluate_turn
        from app.modules.clinical import clock
        from app.modules.clinical.ai_context import build_minimized_context, format_prompt_context
        from app.modules.evaluation.service import RagEvaluationService

        req, identity = s.req, s.req.identity
        tr = tracer()
        meta: dict[str, Any] = s.meta or {}
        agent = s.agent
        lang, intent = meta["language"], meta["intent"]
        hindi = lang.startswith("hi")
        rx_generation = s.is_rx_generation_turn
        resolution = s.resolution
        clinical_context: dict[str, Any] | None = None
        knowledge_sources: list[Any] = []
        knowledge_prompt = ""
        normalized: dict[str, Any] | None = None
        retrieval: dict[str, Any] | None = None
        facility_results: list[Any] = []
        facility_content: dict[str, Any] | None = None
        scheme_content: dict[str, Any] | None = None
        scheme_results: list[Any] = []
        scheme_facts = ""
        domain = AgentKnowledgeMapper.get_target_domain(agent.agent_id, intent)

        # isPrescriptionGuidelineTurn is always false, so a context turn never retrieves.
        if (
            not s.is_rx_explanation_turn
            and not s.is_rx_context_turn
            and intent not in ("GREETING", "FACILITY_QUERY")
            and meta.get("knowledgeRequired") is not False
        ):
            try:
                target_state = await self._target_state(req.session_id)
                normalized = normalizer.normalize(s.resolved_input, lang, intent, target_state)
                retrieval_query = (normalized or {}).get("query") or s.resolved_input

                async def run_retrieval() -> dict[str, Any]:
                    return await retrieve(
                        self.db,
                        retrieval_query,
                        domain=domain,
                        category=(normalized or {}).get("category"),
                        max_results=(normalized or {}).get("maxResults"),
                        intent=intent,
                        language=lang,
                        tenant_id=identity.tenant_id,
                        state=(normalized or {}).get("state") or target_state,
                        state_match_mode="EXACT"
                        if meta.get("schemeInformationType") == "SCHEME_AVAILABILITY"
                        else "INCLUDING_GLOBAL",
                        district=(normalized or {}).get("district"),
                        min_relevance_score=0.35,
                    )

                retrieval = (
                    await tr.trace_step(
                        s.trace,
                        {
                            "name": "knowledge_retrieval",
                            "runType": "retriever",
                            "provider": "xenova",
                            "model": "all-MiniLM-L6-v2",
                            "necessity": "NECESSARY",
                            "necessityReason": "Vector retrieval of verified medical guidelines and IPHS standards.",
                            "inputs": {"query": retrieval_query, "domain": domain},
                        },
                        run_retrieval,
                    )
                    if s.trace
                    else await run_retrieval()
                )
                knowledge_prompt = retrieval["formattedKnowledgePrompt"]
                # Same array as ragRes.sources: the scheme sources pushed below also land in the RAG trace (JS aliasing).
                knowledge_sources = retrieval["sources"]
            except Exception as err:
                logger.warning("Knowledge retrieval failed: %s", err)

        if intent in ("FACILITY_QUERY", "REFERRAL_QUERY"):
            facility_results, facility_content = await self._facility_branch(s, meta)

        if intent == "GOVERNMENT_SCHEME_QUERY":
            scheme_results = await self._scheme_branch(s, meta, normalized)
            if scheme_results:
                scheme_facts = scoped_scheme_facts(scheme_results, meta.get("schemeInformationType"))
                knowledge_prompt += f"\n\n[DETERMINISTIC SCHEME FACTS]\n{scheme_facts}"
                knowledge_sources.extend(
                    {
                        "title": x.name,
                        "source": "Structured scheme source",
                        "version": x.source_version or "Unknown",
                        "documentId": x.source_document_id,
                    }
                    for x in scheme_results
                )
        # A published, tenant-scoped scheme document is valid evidence even without a structured Scheme row.
        if (
            intent == "GOVERNMENT_SCHEME_QUERY"
            and not scheme_results
            and not (retrieval and retrieval.get("matchedChunks"))
        ):
            aadhaar = js_test(r"aadhaar|aadhar|आधार", "i", req.input_text)
            operation = js_test(r"operation|surgery|ऑपरेशन|सर्जरी", "i", req.input_text)
            if aadhaar:
                summary = (
                    "सिर्फ़ आधार कार्ड से मैं नहीं बता सकती कि आयुष्मान योजना आपको मिलेगी या नहीं।"
                    if hindi
                    else "I cannot establish your Ayushman scheme eligibility from Aadhaar possession alone."
                )
            elif operation:
                summary = (
                    "किस सरकारी योजना से ऑपरेशन में मदद मिल सकती है, इसकी पुष्टि यहाँ उपलब्ध स्वीकृत जानकारी से नहीं हो रही।"
                    if hindi
                    else "The approved information available here does not confirm which government scheme could help with your operation."
                )
            else:
                summary = (
                    "इस योजना की पक्की जानकारी अभी मेरे पास नहीं है, इसलिए मैं इसके फ़ायदे या पात्रता नहीं बता सकती।"
                    if hindi
                    else "Approved information for this scheme is not available here, so I cannot confirm its benefits or eligibility."
                )
            if operation:
                nxt = (
                    "आप किस शहर में हैं और किस तरह का ऑपरेशन बताया गया है? इन बातों के साथ सरकारी योजना हेल्पडेस्क पर पात्रता जाँचें।"
                    if hindi
                    else "Which city are you in, and what operation was recommended? Check eligibility with an official scheme help desk using those details."
                )
            else:
                nxt = (
                    "पात्रता और इलाज की सुविधा सरकारी योजना हेल्पडेस्क से जाँचें।"
                    if hindi
                    else "Check eligibility and available care with an official scheme help desk."
                )
            scheme_content = {"summary": summary, lang: summary, "sections": [{"bullets": [nxt]}]}

        formatted_context = format_prompt_context(build_minimized_context(None, lang), knowledge_prompt)
        consent_id = req.vda_consent_artifact_id or "dev-consent-001"
        if not s.is_rx_explanation_turn and not s.is_rx_context_turn and meta.get("requiresClinicalContext"):
            try:
                await _audit(
                    identity, req.correlation_id, "ai_context_requested", "clinical_context", req.session_id,
                    {"categories": meta.get("requiredRecordCategories", UNDEFINED)},
                )  # fmt: skip
                clinical_request = {
                    "sessionId": req.session_id,
                    "tenantId": identity.tenant_id,
                    "subjectAbhaRef": identity.external_id,
                    "vdaConsentArtifactId": consent_id,
                    "intent": intent,
                    "requiredRecordCategories": meta.get("requiredRecordCategories", UNDEFINED),
                    "correlationId": req.correlation_id,
                }

                async def run_clinical() -> dict[str, Any]:
                    return await self._build_clinical_context(clinical_request)

                clinical_context = (
                    await tr.trace_step(
                        s.trace,
                        {
                            "name": "clinical_context_retrieval",
                            "runType": "tool",
                            "provider": "abdm",
                            "necessity": "NECESSARY",
                            "necessityReason": "Retrieves authorized patient health records from ABDM.",
                            "inputs": {"categories": meta.get("requiredRecordCategories", UNDEFINED)},
                        },
                        run_clinical,
                    )
                    if s.trace
                    else await run_clinical()
                )
                cc = clinical_context or {}
                # The old code rebuilds the context without `prescriptions` (known quirk: they never reach the prompt).
                minimized = build_minimized_context(
                    {
                        "sessionId": req.session_id,
                        "subjectRef": identity.external_id,
                        "intent": intent,
                        "medications": cc.get("medications", UNDEFINED),
                        "labResults": cc.get("labResults", UNDEFINED),
                        "diagnoses": cc.get("diagnoses", UNDEFINED),
                        "allergies": cc.get("allergies", UNDEFINED),
                        "carePlans": cc.get("carePlans", UNDEFINED),
                        "unavailableCategories": cc.get("unavailableCategories") or [],
                        "partialResult": cc.get("partialResult") or False,
                        "retrievalTimestamp": cc.get("retrievalTimestamp") or clock.now(),
                        "consentVersion": cc.get("consentVersion") or "v1.0",
                    }
                )
                formatted_context = format_prompt_context(minimized, knowledge_prompt)
            except Exception as err:
                logger.error("ClinicalContext retrieval failed: %s", err)

        history_prompt = "" if s.is_rx_explanation_turn else s.history
        system_prompt = build_system_prompt(
            {
                "language": lang,
                "intent": intent,
                "schemeInformationType": meta.get("schemeInformationType", UNDEFINED),
                "responseRequirements": meta.get("responseRequirements", UNDEFINED),
                "requiresClinicalContext": meta.get("requiresClinicalContext", UNDEFINED),
                "isPrescriptionExplanationTurn": s.is_rx_explanation_turn,
                "isPrescriptionContextGenerationTurn": rx_generation,
            }
        )
        user_prompt = _user_prompt(s, formatted_context, history_prompt)

        response_type = "text"
        content: dict[str, Any] = {}
        asks_med_change = js_test(
            r"बंद कर दूँ|दवाई रोक|dose change|stop medicine|stop taking|double dose|increase dose|decrease dose",
            "i",
            s.resolved_input.lower(),
        )
        formatter = ConversationResponseFormatter()
        if scheme_content:
            text, content = scheme_content["summary"], scheme_content
        elif facility_content:
            text, content = facility_content["summary"], facility_content
            if s.trace:
                tr.record_step_directly(
                    s.trace,
                    {
                        "name": "deterministic_facility_content",
                        "runType": "tool",
                        "necessity": "NECESSARY",
                        "necessityReason": "Handled via deterministic facility matcher, saving LLM tokens",
                    },
                    {"latencyMs": 0},
                )
        elif asks_med_change:
            text = (
                "कृपया अपनी दवा रोकने या खुराक बदलने से पहले अपने डॉक्टर या फार्मासिस्ट से परामर्श लें।"
                if lang == "hi"
                else "Please consult your prescribing clinician or pharmacist before stopping or changing any medication dosage."
            )
            content = {"summary": text, lang: text}
            if s.trace:
                tr.record_step_directly(
                    s.trace,
                    {
                        "name": "medication_change_warning",
                        "runType": "tool",
                        "necessity": "NECESSARY",
                        "necessityReason": "Deterministic medication dosage change safety warning, avoiding LLM generation cost",
                    },
                    {"latencyMs": 0},
                )
        else:
            try:
                if not rx_generation:
                    logger.info(
                        "[RagPromptTelemetry] intent=%s agent=%s domain=%s chunks=%d knowledge_chars=%d "
                        "clinical_context_chars=%d history_chars=%d patient_query_chars=%d total_prompt_chars=%d",
                        intent, agent.agent_id, domain or "NONE", len(knowledge_sources), len(knowledge_prompt),
                        len(formatted_context) - len(knowledge_prompt), len(history_prompt), len(s.resolved_input),
                        len(user_prompt),
                    )  # fmt: skip
                requirements = meta.get("responseRequirements") or []
                generated = None
                for attempt in (0, 1):

                    async def run_generate(attempt: int = attempt) -> Any:
                        return await ai_provider().generate(
                            user_prompt,
                            GenerateOptions(
                                system_prompt=system_prompt
                                if attempt == 0
                                else f"{system_prompt}\nYour previous output was invalid. Return only valid concise JSON matching the contract.",
                                correlation_id=req.correlation_id,
                                temperature=0.2 if attempt == 0 else 0,
                                max_tokens=1024,
                                response_format="json",
                                thinking_level="MINIMAL",
                                telemetry_label="PATIENT_RESPONSE" if attempt == 0 else "PATIENT_RESPONSE_RETRY",
                            ),
                        )

                    step = (
                        {
                            "name": "patient_response_generation",
                            "runType": "llm",
                            "provider": "gemini",
                            "model": "gemini-3.5-flash",
                            "necessity": "NECESSARY",
                            "necessityReason": "Primary LLM synthesis of patient guidance conforming to JSON schema contract.",
                            "inputs": {"promptLength": _utf16_len(user_prompt)},
                        }
                        if attempt == 0
                        else {
                            "name": "patient_response_retry",
                            "runType": "llm",
                            "provider": "gemini",
                            "model": "gemini-3.5-flash",
                            "isRetry": True,
                            "necessity": "PREVENTABLE_RETRY",
                            "necessityReason": "Initial LLM response breached JSON contract schema; retry was preventable by strict schema enforcement.",
                        }
                    )
                    response = await tr.trace_step(s.trace, step, run_generate) if s.trace else await run_generate()
                    generated = formatter.normalize_generated_content(response.json)
                    if generated and not formatter.meets_response_requirements(generated, requirements):
                        generated = None
                    if generated:
                        break
                    logger.warning(
                        "[PatientResponseContract] correlationId=%s intent=%s agent=%s parser=%s response_chars=%d "
                        "validation=%s%s",
                        req.correlation_id, intent, agent.agent_id,
                        "parsed" if response.json else "unparseable_json", len(response.text),
                        "missing_or_invalid_summary" if response.json else "json_unavailable",
                        " retry=true" if attempt else "",
                    )  # fmt: skip
                if not generated:
                    raise RuntimeError("PATIENT_RESPONSE_CONTRACT_INVALID")
                text = formatter.patient_facing_text(generated) or generated["summary"]
                content = {**generated, "patient_text": text, lang: text}
            except Exception as err:
                logger.error(
                    "AI Provider execution failed correlationId=%s intent=%s layer=ai_orchestrator errorType=%s "
                    "errorMessage=%s",
                    req.correlation_id, intent, type(err).__name__, err,
                )  # fmt: skip
                raise service_unavailable("PATIENT_RESPONSE_UNAVAILABLE") from err

        final_text = text
        if hindi:  # languageProvider.normalizeIndianText: in-process whitespace normalisation

            async def normalize_text(value: str = text) -> str:
                return js_trim(collapse_ws(value)) if value else value

            final_text = (
                await tr.trace_step(
                    s.trace,
                    {
                        "name": "language_normalization",
                        "runType": "tool",
                        "provider": "rule-engine",
                        "model": "in-process-whitespace-normalizer",
                        "necessity": "NECESSARY",
                        "necessityReason": "In-process whitespace normalization; no Sarvam API request is made.",
                    },
                    normalize_text,
                )
                if s.trace
                else await normalize_text()
            )

        async def post_safety(value: str = final_text) -> Any:
            return evaluate_safety(value, req.correlation_id, lang)

        post = (
            await tr.trace_step(
                s.trace,
                {
                    "name": "safety_gate_post_evaluation",
                    "runType": "tool",
                    "provider": "safety-gate",
                    "necessity": "NECESSARY",
                    "necessityReason": "Validates synthesized output against clinical safety guidelines.",
                },
                post_safety,
            )
            if s.trace
            else await post_safety()
        )
        safety_status = "SAFE"
        if post.status == "ESCALATION_REQUIRED":
            # A generated answer that fails output validation is withheld, but never creates an emergency UI.
            safety_status, response_type = "WITHHELD_QUALITY", "text"
            withheld = NO_RELIABLE_ANSWER_HI if hindi else NO_RELIABLE_ANSWER_EN
            content = {"summary": withheld, lang: withheld}
        elif post.status == "WITHHOLD":
            safety_status, response_type = "WITHHELD_QUALITY", "text"
            content = {
                "en": post.patient_safe_message or "Response withheld due to safety policy.",
                "hi": post.patient_safe_message or "सुरक्षा नीतियों के कारण प्रतिक्रिया रोक दी गई है।",
            }
        else:
            if not content:
                content = {lang: final_text}
            elif not content.get(lang):
                content[lang] = final_text
            if facility_results and not facility_content:  # unreachable: the facility branch always sets content
                content["facility_results"] = [_facility_result(f) for f in facility_results]
            if scheme_results:
                content["scheme_results"] = [
                    {
                        "name": x.name,
                        "geographyScope": x.geography_scope,
                        "state": x.state,
                        "benefitsDescription": x.benefits_description,
                        "coverageInformation": x.coverage_information,
                        "requiredDocuments": x.required_documents,
                        "officialUrl": x.official_url,
                        "helpline": x.helpline,
                        "eligibilityStatus": "ELIGIBILITY_CHECK_REQUIRED",
                        "sourceDocumentId": _id(x.source_document_id),
                    }
                    for x in scheme_results
                ]

        ragas_scores: dict[str, Any] = {}
        matched_chunks = (retrieval or {}).get("matchedChunks") or []
        if safety_status == "SAFE" and matched_chunks:
            chunk_texts = [t for t in (c.get("content") or c.get("title") for c in matched_chunks) if t]
            if scheme_facts:
                chunk_texts.append(scheme_facts)
            ragas = await evaluate_turn(req.input_text, final_text, chunk_texts, req.correlation_id)
            ragas_scores = {
                "faithfulness": ragas.get("faithfulnessScore"),
                "answerRelevancy": ragas.get("answerRelevancyScore"),
                "contextPrecision": ragas.get("contextPrecisionScore"),
            }
            if not ragas["passed"]:
                logger.warning(
                    "[RAGAS_CIRCUIT_BREAKER] Threshold breach correlationId=%s faithfulness=%s relevancy=%s "
                    "precision=%s violation=%s reason=%s",
                    req.correlation_id, ragas.get("faithfulnessScore"), ragas.get("answerRelevancyScore"),
                    ragas.get("contextPrecisionScore"), ragas.get("clinicalViolationDetected"), ragas.get("reason"),
                )  # fmt: skip
                safety_status, response_type = "WITHHELD_BY_RAGAS", "text"
                holding = NO_RELIABLE_ANSWER_HI if hindi else NO_RELIABLE_ANSWER_EN
                content = {
                    "reason": ragas.get("reason")
                    or "Faithfulness or relevancy threshold breach against clinical guidelines.",
                    "summary": holding,
                    "unsupported_claims": ragas.get("unsupportedClaims", UNDEFINED),
                    "ragas_scores": {
                        "faithfulness": ragas.get("faithfulnessScore", UNDEFINED),
                        "answerRelevancy": ragas.get("answerRelevancyScore", UNDEFINED),
                        "contextPrecision": ragas.get("contextPrecisionScore", UNDEFINED),
                    },
                    lang: holding,
                    "en": NO_RELIABLE_ANSWER_EN,
                }
                if content["unsupported_claims"] is UNDEFINED:
                    del content["unsupported_claims"]
                content["ragas_scores"] = {k: v for k, v in content["ragas_scores"].items() if v is not UNDEFINED}
                final_text = holding

        # Clinical review: a scheme answer never opens with "हाँ"/"Yes".
        if intent == "GOVERNMENT_SCHEME_QUERY" and isinstance(content.get("summary"), str):
            trimmed = js_re(r"^\s*(?:हाँ|हां|yes)\s*[,।!.]?\s*", "iu").sub("", content["summary"], count=1)
            if trimmed and trimmed != content["summary"]:
                content = {**content, "summary": trimmed[0].upper() + trimmed[1:]}

        if (
            intent == "GOVERNMENT_SCHEME_QUERY"
            and (normalized or {}).get("category") == "pmjay_operations"
            and safety_status in ("SAFE", "WITHHELD_BY_RAGAS")
        ):
            content = oc.with_both_card_application_routes(
                content,
                hindi,
                safety_status == "WITHHELD_BY_RAGAS",
                js_test(r"vay\s*vandana|वय\s*वंदना|\b70\s*\+|\bsenior\s*citizen|बुजुर्ग|बुज़ुर्ग", "iu", req.input_text),
            )

        if matched_chunks or scheme_results:
            content["provenance"] = "KNOWLEDGE"
        elif clinical_context:
            content["provenance"] = "FHIR_R4"

        formatted = formatter.format_response(
            response_type=response_type,
            content=content,
            intent=intent,
            selected_agent=agent.agent_id,
            safety_status=safety_status,
            clinical_context=clinical_context,
            language=lang,
            # The privacy-isolated medicine-education flow never passes the patient-authored query downstream.
            input_text=s.resolved_input if rx_generation else req.input_text,
        )
        content, response_type = formatted["content"], formatted["response_type"]

        if rx_generation and resolution:
            kind = resolution["kind"]
            if kind == "MEDICINE_EDUCATION":
                await rx_context.set_last_referenced_medicine(req.session_id, resolution["medicine"]["name"])
            elif kind == "INVESTIGATION_EDUCATION":
                await rx_context.set_last_referenced_investigation(req.session_id, resolution["investigation"]["name"])
            await _audit(
                identity, req.correlation_id, "prescription_session_context_used", "turn", req.session_id,
                {
                    "contextType": kind,
                    "contextFieldCount": len(resolution["medicines"]) + 1 if kind == "MEDICINE_FOR_BP" else 2,
                    "piiRedacted": True,
                    "telemetry": "disabled",
                },
            )  # fmt: skip

        await _audit(
            identity, req.correlation_id, "ai_response_generated", "turn", req.session_id,
            {"intent": intent, "selectedAgent": agent.agent_id, "safetyStatus": safety_status, "language": lang},
        )  # fmt: skip

        if retrieval:
            try:
                await RagEvaluationService(self.db).record_retrieval(
                    tenant_id=identity.tenant_id,
                    query=req.input_text,
                    normalized_query=(normalized or {}).get("query"),
                    intent=intent,
                    agent=agent.agent_id,
                    language=lang,
                    domain=domain,
                    state=(normalized or {}).get("state"),
                    response=final_text,
                    result=retrieval,
                    faithfulness=ragas_scores.get("faithfulness"),
                    answer_relevancy=ragas_scores.get("answerRelevancy"),
                    context_precision=ragas_scores.get("contextPrecision"),
                )
            except Exception as err:
                logger.warning("RAG evaluation trace failed: %s", err)

        if s.trace:
            await tr.end_turn(
                s.trace,
                {
                    "responseType": response_type,
                    "content": content,
                    "intent": intent,
                    "selectedAgent": agent.agent_id,
                    "safetyStatus": safety_status,
                },
            )
        return self._result(s.start, response_type, content, intent, agent.agent_id, safety_status)


def _id(value: Any) -> Any:
    return str(value) if isinstance(value, uuid.UUID) else value


def _facility_result(facility: Any) -> dict[str, Any]:
    f = facility if isinstance(facility, dict) else row_json(facility)
    return {
        "name": f.get("name"),
        "state": f.get("state"),
        "district": f.get("district"),
        "pmjayStatus": f.get("pmjayStatus"),
        "hospitalType": f.get("hospitalType"),
        "contactNumber": f.get("contactNumber"),
        "distanceKm": None,
        "sourceDocumentId": f.get("sourceDocumentId"),
    }


def _first(obj: dict[str, Any], *keys: str, default: Any = "") -> Any:
    """a || b || default"""
    for k in keys:
        if obj.get(k):
            return obj[k]
    return default


def _user_prompt(s: _TurnState, formatted_context: str, history_prompt: str) -> str:
    """TS 3846-3911: the patient-turn user prompt. The prescription-education prompt is privacy-isolated."""
    generation = s.is_rx_generation_turn
    resolution = s.resolution
    prompt = ""
    patient = s.authorized_patient
    if generation:
        # No identity, session, history, raw OCR or raw patient input can enter this isolated prompt.
        prompt = "[PRESCRIPTION EDUCATION PRIVACY BOUNDARY]\n"
    elif patient:
        name = js_str(patient.get("name", UNDEFINED))
        age = patient.get("age")
        gender = patient.get("gender")
        prompt += (
            "[AUTHENTICATED PATIENT IDENTITY — STRICT ACCESS CONTROL (RBAC)]\n"
            f"Authorized Patient Name: {name}\n"
            f"Age: {js_str(age) if age is not None else 'Not specified'}\n"
            f"Gender: {js_str(gender) if gender is not None else 'Not specified'}\n"
            f"Selected Profile Reference: {s.authorized_ref}\n"
            f"RBAC POLICY: All clinical context, medications, and records in this prompt belong EXCLUSIVELY to {name}. "
            f"Address only {name}. If the user asserts a different identity or asks for someone else's personal records, "
            "politely refuse and instruct them to switch profiles in the app.\n"
            "[/AUTHENTICATED PATIENT IDENTITY]\n\n"
        )
    if not generation:
        prompt += formatted_context
    rx = s.latest_prescription
    if not generation and rx is not None and rx.medications:
        lines = []
        for m in rx.medications:
            parts = [
                js_str(_first(m, "medicationName", "normalizedName", default="Unknown")),
                *(
                    js_str(v)
                    for v in (
                        _first(m, "strength", "dosage"),
                        _first(m, "frequency"),
                        _first(m, "duration"),
                        _first(m, "instructions"),
                    )
                    if v
                ),
            ]
            lines.append(f"- {', '.join(parts)}")
        tests = "\n".join(
            f"- {js_str(_first(t, 'rawName', 'normalizedName', default='Unknown'))}" for t in (rx.investigations or [])
        )
        prompt += (
            "\n\n[UPLOADED PRESCRIPTION CONTEXT]\nMedicines from this uploaded prescription only:\n"
            + "\n".join(lines)
            + (f"\nInvestigations/Tests from uploaded prescription:\n{tests}" if tests else "")
            + "\n[/UPLOADED PRESCRIPTION CONTEXT]"
        )
    if generation and resolution:
        kind = resolution["kind"]
        if kind == "MEDICINE_EDUCATION":
            prompt += (
                f"[SANITIZED MEDICINE EDUCATION]\nmedicineName: {resolution['medicine']['name']}\n"
                f"question: {resolution['question']}\n[/SANITIZED MEDICINE EDUCATION]"
            )
        elif kind == "INVESTIGATION_EDUCATION":
            prompt += (
                f"[SANITIZED INVESTIGATION EDUCATION]\ninvestigationName: {resolution['investigation']['name']}\n"
                f"question: {resolution['question']}\n[/SANITIZED INVESTIGATION EDUCATION]"
            )
        elif kind == "MEDICINE_FOR_BP":
            names = ", ".join(m["name"] for m in resolution["medicines"])
            prompt += (
                f"[SANITIZED MEDICINE EDUCATION]\nmedicineNames: {names}\n"
                f"question: {resolution['question']}\n[/SANITIZED MEDICINE EDUCATION]"
            )
    if not generation and history_prompt:
        prompt += f"\n\n{history_prompt}"
    if not generation:
        prompt += f"\n\n[PATIENT QUERY]\n{s.resolved_input}"
    return prompt


def _education_content(topic: str, hindi: bool, request_language: str) -> dict[str, Any]:
    if topic == "FEVER":
        summary = (
            "बुखार में आराम करें, पानी या दूसरे तरल लेते रहें और तापमान जाँचें।"
            if hindi
            else "If you have a fever, rest, drink fluids, and check your temperature."
        )
        details = (
            ["बुखार घर की देखभाल के बाद भी ठीक न हो या बढ़े, तो डॉक्टर से बात करें।", "बुखार कब से है और तापमान कितना है?"]
            if hindi
            else [
                "If the fever is getting worse or not improving with home care, speak to a clinician.",
                "How long have you had a fever, and what is your temperature?",
            ]
        )
    else:
        summary = (
            "HbA1c खून की जाँच है। यह पिछले लगभग 2–3 महीनों की औसत शुगर दिखाती है, आज की शुगर नहीं।"
            if hindi
            else "HbA1c is a blood test showing average blood sugar over roughly the past 2–3 months, not today’s reading."
        )
        details = (
            [
                "आपकी रिपोर्ट देखे बिना मैं आपका नतीजा नहीं बता सकती।",
                "रिपोर्ट में HbA1c का मान है तो उसे साझा करें; उसके आधार पर डॉक्टर से अर्थ समझें।",
            ]
            if hindi
            else [
                "I cannot describe your personal result without seeing its verified value.",
                "If you have an HbA1c report, share its value and discuss what it means for you with a clinician.",
            ]
        )
    return {"summary": summary, request_language: summary, "sections": [{"bullets": details}]}


@dataclass
class _TurnState:
    req: OrchestratorRequest
    start: int
    request_language: str
    resolution: dict[str, Any] | None
    rx_ctx: dict[str, Any] | None
    authorized_patient: dict[str, Any] | None
    authorized_ref: str
    latest_prescription: Prescription | None
    is_rx_explanation_turn: bool
    is_rx_generation_turn: bool
    is_rx_context_turn: bool
    lab_report_question: bool
    resolved_input: str
    meta: dict[str, Any] | None = None
    agent: Any = None
    history: str = ""
    trace: TurnTraceContext | None = None


def _utf16_len(value: str) -> int:
    return len(value.encode("utf-16-le", "surrogatepass")) // 2
