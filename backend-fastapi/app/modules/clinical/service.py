"""ClinicalContextService: consent check -> intent categories -> IHealthRecordService -> staleness filter ->
dedupe -> normalized ClinicalContext, with audit events at every step.

Ported from src/abdm/services/clinical-context.service.ts (+ src/abdm/mappers/intent-to-record-category.mapper.ts).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import service_unavailable
from app.core.jsjson import INVALID_DATE, UNDEFINED, js_date_ge, js_date_lt, js_is_date
from app.core.jstext import js_str, js_trim
from app.modules.chat.intents import RECORD_CATEGORY_MAPPING
from app.modules.clinical import clock
from app.modules.clinical.health_records import health_record_service
from app.modules.clinical.jsvalue import is_nullish, truthy
from app.modules.clinical.models import (
    AllergyContext,
    CarePlanContext,
    ClinicalContext,
    ClinicalContextRequest,
    DiagnosisContext,
    HealthRecordCategory,
    HealthRecordRequest,
    HealthRecordService,
    LabResultContext,
    MedicationContext,
    PrescriptionContext,
    RawHealthRecord,
)

C = HealthRecordCategory

# Records older than these (days) are dropped from the AI context; None = never stale.
STALENESS_DAYS: dict[str, int | None] = {
    C.MEDICATION: 90,
    C.PRESCRIPTION: 90,
    C.DIAGNOSIS: 730,  # chronic conditions remain relevant
    C.LAB_REPORT: 180,
    C.INVESTIGATION: 180,
    C.ALLERGY: None,  # allergies never expire
    C.CARE_PLAN: 365,
}
_MISSING = object()

# IntentToRecordCategoryMapper.MAPPING[intent] ?? [] reads Object.prototype members for these intents: the
# zero-arity functions have length 0 (so: empty context); every other member is not iterable (TypeError).
_PROTO_LENGTH_ZERO = {"toString", "valueOf", "toLocaleString"}
_PROTO_NOT_ITERABLE = {
    "constructor",
    "hasOwnProperty",
    "isPrototypeOf",
    "propertyIsEnumerable",
    "__defineGetter__",
    "__defineSetter__",
    "__lookupGetter__",
    "__lookupSetter__",
    "__proto__",
}


def intent_categories(intent: str) -> list[str]:
    """IntentToRecordCategoryMapper.getCategories(intent)"""
    return list(RECORD_CATEGORY_MAPPING.get(intent, []))


class ConsentValidator(Protocol):
    """ConsentService.validateConsent(id, tenantId, subjectId, scopes); the result has `consent_version`."""

    def __call__(self, consent_id: str, tenant_id: str, subject_id: str, scopes: list[str]) -> Awaitable[Any]: ...


class AuditSink(Protocol):
    """The AuditService methods this service uses."""

    def hash_subject(self, subject: str) -> tuple[str, str]: ...

    async def log_event(
        self,
        *,
        tenant_id: str,
        subject_abha_ref: str,
        acting_principal: str,
        correlation_id: str,
        action: str,
        entity_name: str,
        entity_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> Any: ...


def _safe_str(val: Any, fallback: str) -> str:
    if is_nullish(val):
        return fallback
    if isinstance(val, str):
        return val
    if isinstance(val, bool | int | float):
        return js_str(val)
    return fallback


def _opt_str(val: Any) -> str | None:
    """p[k] != null ? safeStr(p[k], '') : null"""
    return _safe_str(val, "") if not is_nullish(val) else None


def _date_or_null(val: Any) -> Any:
    """p[k] instanceof Date ? p[k] : null"""
    return val if js_is_date(val) else None


class ClinicalContextService:
    """IClinicalContextService. The AI orchestrator receives only the ClinicalContext; it never calls the
    health-record provider or sees raw FHIR."""

    # ported from src/abdm/services/clinical-context.service.ts
    def __init__(self, consent: ConsentValidator, audit: AuditSink, health_records: HealthRecordService) -> None:
        self.logger = logging.getLogger("ClinicalContextService")
        self._consent = consent
        self._audit = audit
        self._health_records = health_records

    async def build_context(self, request: ClinicalContextRequest) -> ClinicalContext:
        """buildContext(request)"""
        session_id = request["sessionId"]
        tenant_id = request["tenantId"]
        subject = request["subjectAbhaRef"]
        consent_id = request["vdaConsentArtifactId"]
        intent = request["intent"]
        correlation_id = request["correlationId"]

        subject_ref, _ = self._audit.hash_subject(subject)

        async def audit(action: str, entity_name: str, entity_id: str, details: dict[str, Any]) -> None:
            await self._audit.log_event(
                tenant_id=tenant_id,
                subject_abha_ref=subject,
                acting_principal="clinical-context-service",
                correlation_id=correlation_id,
                action=action,
                entity_name=entity_name,
                entity_id=entity_id,
                details=details,
            )

        await audit("health_record_access_requested", "ClinicalContext", session_id, {"intent": intent})

        # Step 1: VDA record_read consent (layer 1 of the dual-consent design).
        try:
            consent = await self._consent(consent_id, tenant_id, subject, ["record_read"])
        except Exception:
            await audit(
                "health_record_access_denied",
                "ConsentArtifact",
                consent_id,
                {"reason": "VDA_CONSENT_MISSING_OR_INVALID"},
            )
            raise
        consent_version = consent.consent_version

        await audit("health_record_access_granted", "ConsentArtifact", consent_id, {"consentVersion": consent_version})

        # Step 2: intent -> categories
        required = request.get("requiredRecordCategories")
        if required:
            categories = required
        else:
            if intent in _PROTO_NOT_ITERABLE:
                raise TypeError("categories is not iterable")
            categories = [] if intent in _PROTO_LENGTH_ZERO else intent_categories(intent)

        if len(categories) == 0:
            self.logger.info(f"Intent '{intent}' maps to no categories — returning empty context")
            empty: ClinicalContext = {
                "sessionId": session_id,
                "subjectRef": subject_ref,
                "intent": intent,
                "unavailableCategories": [],
                "partialResult": False,
                "retrievalTimestamp": clock.now(),
                "consentVersion": consent_version,
            }
            await self._emit_created_audit(audit, session_id, empty)
            return empty

        # Step 3: fetch through IHealthRecordService
        staleness_start = self._earliest_date_for_categories(categories)
        health_request: HealthRecordRequest = {
            "subjectContext": {
                "tenantId": tenant_id,
                "subjectAbhaRef": subject,
                "sessionId": session_id,
                "correlationId": correlation_id,
                "abdmConsentArtefactRef": request.get("abdmConsentArtefactRef", UNDEFINED),
            },
            "categories": categories,
            "dateRangeStart": staleness_start if staleness_start is not None else UNDEFINED,
        }
        try:
            result = await self._health_records.fetch_records(health_request)
        except Exception:
            self.logger.error(f"Health record provider error: correlationId={correlation_id}")
            await audit("health_record_access_denied", "IHealthRecordService", session_id, {"reason": "PROVIDER_ERROR"})
            raise service_unavailable("HEALTH_RECORD_UNAVAILABLE") from None

        # Step 4: audit retrieval (no clinical values)
        partial = any(truthy(b["partialResult"]) for b in result["bundles"])
        await audit(
            "health_record_retrieved",
            "IHealthRecordService",
            session_id,
            {
                "categoriesRequested": categories,
                "categoriesFulfilled": [b["category"] for b in result["bundles"]],
                "unavailableCategories": result["unavailableCategories"],
                "partialResult": partial,
                "providerErrorCount": len(result["providerErrorCodes"]),
            },
        )

        # Step 5: normalize, staleness, dedupe
        now = clock.now()
        medications: list[MedicationContext] | None = None
        prescriptions: list[PrescriptionContext] | None = None
        diagnoses: list[DiagnosisContext] | None = None
        lab_results: list[LabResultContext] | None = None
        allergies: list[AllergyContext] | None = None
        care_plans: list[CarePlanContext] | None = None
        for bundle in result["bundles"]:
            deduped = self._deduplicate(self._apply_staleness_filter(bundle["records"], bundle["category"], now))
            cat = bundle["category"]
            if cat == C.MEDICATION:
                medications = [self._normalize_medication(r, now) for r in deduped]
            elif cat == C.PRESCRIPTION:
                prescriptions = [self._normalize_prescription(r, now) for r in deduped]
            elif cat == C.DIAGNOSIS:
                diagnoses = [self._normalize_diagnosis(r, now) for r in deduped]
            elif cat in (C.LAB_REPORT, C.INVESTIGATION):
                lab_results = [*(lab_results or []), *(self._normalize_lab_result(r, now) for r in deduped)]
            elif cat == C.ALLERGY:
                allergies = [self._normalize_allergy(r, now) for r in deduped]
            elif cat == C.CARE_PLAN:
                care_plans = [self._normalize_care_plan(r, now) for r in deduped]

        # Step 6: assemble
        context: ClinicalContext = {
            "sessionId": session_id,
            "subjectRef": subject_ref,
            "intent": intent,
            "unavailableCategories": result["unavailableCategories"],
            "partialResult": partial,
            "retrievalTimestamp": now,
            "consentVersion": consent_version,
        }
        if medications is not None:
            context["medications"] = medications
        if prescriptions is not None:
            context["prescriptions"] = prescriptions
        if diagnoses is not None:
            context["diagnoses"] = diagnoses
        if lab_results is not None:
            context["labResults"] = lab_results
        if allergies is not None:
            context["allergies"] = allergies
        if care_plans is not None:
            context["carePlans"] = care_plans

        await self._emit_created_audit(audit, session_id, context)
        return context

    # ---- staleness -----------------------------------------------------------------------------------

    @staticmethod
    def _threshold(category: str, now: datetime) -> Any:
        """None = no staleness; an unknown category gives new Date(NaN) (Invalid Date), as in the old code."""
        days = STALENESS_DAYS.get(category, _MISSING) if isinstance(category, str) else _MISSING
        if days is None:
            return None
        if days is _MISSING:
            return INVALID_DATE
        assert isinstance(days, int)
        return now - timedelta(days=days)

    def _earliest_date_for_categories(self, categories: list[str]) -> Any:
        now = clock.now()
        min_date: Any = None
        for cat in categories:
            threshold = self._threshold(cat, now)
            if threshold is None:
                continue
            if min_date is None or js_date_lt(threshold, min_date):
                min_date = threshold
        return min_date

    def _apply_staleness_filter(self, records: list[RawHealthRecord], category: str, now: datetime) -> list[Any]:
        threshold = self._threshold(category, now)
        if threshold is None:
            return records

        def keep(r: RawHealthRecord) -> bool:
            payload = r["payload"]
            record_date = payload.get("date", UNDEFINED) if isinstance(payload, dict) else UNDEFINED
            if not js_is_date(record_date):
                return True  # cannot determine: keep
            return js_date_ge(record_date, threshold)

        return [r for r in records if keep(r)]

    @staticmethod
    def _deduplicate(records: list[RawHealthRecord]) -> list[RawHealthRecord]:
        seen: set[Any] = set()
        out = []
        for r in records:
            if r["sourceRef"] in seen:
                continue
            seen.add(r["sourceRef"])
            out.append(r)
        return out

    # ---- normalization (raw payload -> VDA models) ----------------------------------------------------

    @staticmethod
    def _p(r: RawHealthRecord, key: str) -> Any:
        payload = r["payload"]
        if payload is None or payload is UNDEFINED:
            raise TypeError(f"Cannot read properties of {payload!r} (reading '{key}')")
        return payload.get(key, UNDEFINED) if isinstance(payload, dict) else UNDEFINED

    def _normalize_medication(self, r: RawHealthRecord, now: datetime) -> MedicationContext:
        p = self._p
        return {
            "medicationName": _safe_str(p(r, "medicationName"), "Unknown"),
            "dosage": _opt_str(p(r, "dosage")),
            "frequency": _opt_str(p(r, "frequency")),
            "route": _opt_str(p(r, "route")),
            "startDate": _date_or_null(p(r, "startDate")),
            "endDate": _date_or_null(p(r, "endDate")),
            "status": _safe_str(p(r, "status"), "unknown"),
            "sourceRef": r["sourceRef"],
            "retrievedAt": now,
        }

    def _normalize_prescription(self, r: RawHealthRecord, now: datetime) -> PrescriptionContext:
        p = self._p
        return {
            "medicationName": _safe_str(p(r, "medicationName"), "Unknown"),
            "prescriptionDate": _date_or_null(p(r, "prescriptionDate")),
            "prescribingProviderRef": _opt_str(p(r, "prescribingProviderRef")),
            "instructions": _opt_str(p(r, "instructions")),
            "status": _safe_str(p(r, "status"), "unknown"),
            "sourceRef": r["sourceRef"],
            "retrievedAt": now,
        }

    def _normalize_diagnosis(self, r: RawHealthRecord, now: datetime) -> DiagnosisContext:
        p = self._p
        return {
            "conditionName": _safe_str(p(r, "conditionName"), "Unknown"),
            "severity": _opt_str(p(r, "severity")),
            "onsetDate": _date_or_null(p(r, "onsetDate")),
            "status": _safe_str(p(r, "status"), "unknown"),
            "sourceRef": r["sourceRef"],
            "retrievedAt": now,
        }

    def _normalize_lab_result(self, r: RawHealthRecord, now: datetime) -> LabResultContext:
        p = self._p
        prov = p(r, "interpretationProvenance")
        return {
            "testName": _safe_str(p(r, "testName"), "Unknown"),
            "value": _opt_str(p(r, "value")),
            "unit": _opt_str(p(r, "unit")),
            "referenceRange": _opt_str(p(r, "referenceRange")),
            "interpretation": _opt_str(p(r, "interpretation")),
            "interpretationProvenance": "GOVERNED"
            if prov == "GOVERNED" and isinstance(prov, str)
            else "SOURCE_UNVERIFIED"
            if prov == "SOURCE_UNVERIFIED" and isinstance(prov, str)
            else "UNAVAILABLE",
            "observationDate": _date_or_null(p(r, "observationDate")),
            "sourceRef": r["sourceRef"],
            "retrievedAt": now,
        }

    def _normalize_allergy(self, r: RawHealthRecord, now: datetime) -> AllergyContext:
        p = self._p
        return {
            "allergen": _safe_str(p(r, "allergen"), "Unknown"),
            "reactionType": _opt_str(p(r, "reactionType")),
            "severity": _opt_str(p(r, "severity")),
            "status": _safe_str(p(r, "status"), "unknown"),
            "sourceRef": r["sourceRef"],
            "retrievedAt": now,
        }

    def _normalize_care_plan(self, r: RawHealthRecord, now: datetime) -> CarePlanContext:
        p = self._p
        raw = p(r, "activities")
        activities = [a for a in raw if isinstance(a, str) and truthy(js_trim(a))][:8] if isinstance(raw, list) else []
        category, status = p(r, "category"), p(r, "status")
        return {
            "category": (_safe_str(category, "") or None) if not is_nullish(category) else None,
            "status": (_safe_str(status, "") or None) if not is_nullish(status) else None,
            "activities": activities,
            "sourceRef": r["sourceRef"],
            "retrievedAt": now,
        }

    # ---- audit ------------------------------------------------------------------------------------------

    @staticmethod
    async def _emit_created_audit(
        audit: Callable[[str, str, str, dict[str, Any]], Awaitable[None]], session_id: str, context: ClinicalContext
    ) -> None:
        def count(key: str) -> int:
            value = context.get(key)
            return len(value) if isinstance(value, list) else 0

        await audit(
            "clinical_context_created",
            "ClinicalContext",
            session_id,
            {
                "intent": context["intent"],
                "medicationCount": count("medications"),
                "prescriptionCount": count("prescriptions"),
                "diagnosisCount": count("diagnoses"),
                "labResultCount": count("labResults"),
                "allergyCount": count("allergies"),
                "carePlanCount": count("carePlans"),
                "unavailableCategoryCount": len(context["unavailableCategories"]),
                "partialResult": context["partialResult"],
            },
        )


class _DbAudit:
    """AuditService bound to a DB session."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    def hash_subject(self, subject: str) -> tuple[str, str]:
        from app.modules.audit.service import hash_subject

        return hash_subject(subject)

    async def log_event(self, **kwargs: Any) -> Any:
        from app.modules.audit.service import log_event

        return await log_event(self._db, **kwargs)


def clinical_context_service(db: AsyncSession) -> ClinicalContextService:
    """ClinicalContextService wired as in AbdmModule: real consent check, audit log and the selected provider."""
    from app.modules.consent.service import validate_consent

    async def consent(consent_id: str, tenant_id: str, subject_id: str, scopes: list[str]) -> Any:
        return await validate_consent(db, consent_id, tenant_id, subject_id, scopes)

    return ClinicalContextService(consent, _DbAudit(db), health_record_service(db))
