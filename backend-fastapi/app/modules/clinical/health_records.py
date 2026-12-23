"""IHealthRecordService implementations and the provider selection.

Ported from:
  src/abdm/services/development-health-record.service.ts  (DevelopmentHealthRecordService)
  src/abdm/services/abdm-health-record.service.ts          (AbdmHealthRecordService; gateway client in abdm_gateway.py)
  src/abdm/abdm.module.ts                                  ('IHealthRecordService' useFactory)
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any, TypedDict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.jsjson import UNDEFINED, js_date_ge, js_stringify, js_to_iso
from app.modules.clinical import clock
from app.modules.clinical.abdm_gateway import (
    AbdmEcdhService,
    AbdmGatewayAuthService,
    FetchError,
    KeyPairResult,
    fetch,
    js_ms_iso,
    js_now_iso,
    js_or_number,
    node_buffer_from,
    node_utf8,
    now_ms,
    read_body,
    read_text,
    strip_trailing_slashes,
    tpl,
)
from app.modules.clinical.fhir_normalizer import FhirNormalizerService
from app.modules.clinical.jsvalue import iterate, js_length, js_or, prop, truthy
from app.modules.clinical.models import (
    HealthRecordCategory,
    HealthRecordRequest,
    HealthRecordResult,
    HealthRecordService,
    RawHealthRecord,
    RawHealthRecordBundle,
)

PatientLookup = Callable[[str, str], Awaitable[dict[str, Any] | None]]
"""PatientDataProvider.getPatientByReference(tenantId, subjectReference)"""
SessionLookup = Callable[[str, str, str], Awaitable[Any]]
"""Session repository findOne({ where: { id, tenantId, externalId } }); the row needs `subject_abha_ref`."""

C = HealthRecordCategory


class DevelopmentHealthRecordService:
    """Synthetic development implementation: never calls ABDM. Returns the selected demo patient's profile, or the
    fixed [SYNTHETIC-DEV-FIXTURE] records for the development subject."""

    # ported from src/abdm/services/development-health-record.service.ts
    DEV_SUBJECT_REF = "dev-subject-abha-ref-123"
    DEV_TENANT_ID = "00000000-0000-0000-0000-000000000000"

    def __init__(self, patient_data: PatientLookup | None = None, session_lookup: SessionLookup | None = None) -> None:
        self.logger = logging.getLogger("DevelopmentHealthRecordService")
        self._patient_data = patient_data
        self._session_lookup = session_lookup

    async def fetch_records(self, request: HealthRecordRequest) -> HealthRecordResult:
        subject = request["subjectContext"]
        categories = request["categories"]
        date_range_start = request.get("dateRangeStart", UNDEFINED)
        self.logger.info(f"[DEV] fetchRecords categories={','.join(categories)} sessionId={subject['sessionId']}")

        # The session supplies the server-authorized synthetic record reference; never patient input.
        session = (
            await self._session_lookup(subject["sessionId"], subject["tenantId"], subject["subjectAbhaRef"])
            if self._session_lookup
            else None
        )
        record_subject_ref = (
            session.subject_abha_ref
            if session
            and (
                session.subject_abha_ref.startswith("synthetic:") or session.subject_abha_ref.startswith("local-file:")
            )
            else subject["subjectAbhaRef"]
        )
        selected = await self._patient_data(subject["tenantId"], record_subject_ref) if self._patient_data else None
        if (
            (subject["subjectAbhaRef"] != self.DEV_SUBJECT_REF and subject["subjectAbhaRef"] != "dev-host-user-123")
            or subject["tenantId"] != self.DEV_TENANT_ID
        ) and not selected:
            self.logger.warning("[DEV] Subject or tenant mismatch — returning empty records")
            return {"bundles": [], "unavailableCategories": categories, "providerErrorCodes": ["DEV_SUBJECT_NOT_FOUND"]}

        bundles: list[RawHealthRecordBundle] = []
        unavailable: list[str] = []
        now = clock.now()
        for category in categories:
            records = (
                self._patient_records(prop(selected, "clinicalProfile"), category, now)
                if selected
                else self._synthetic_records(category, now, date_range_start)
            )
            bundles.append({"category": category, "records": records, "partialResult": False, "fetchedAt": now})
        return {"bundles": bundles, "unavailableCategories": unavailable, "providerErrorCodes": []}

    @staticmethod
    def _patient_records(profile: Any, category: str, now: datetime) -> list[RawHealthRecord]:
        source = "development-patient-provider"

        def mapped(key: str, payload: Callable[[Any], dict[str, Any]]) -> list[RawHealthRecord]:
            items = prop(profile, key)
            if not isinstance(items, list):
                raise TypeError(f"profile.{key}.map is not a function")
            return [
                {
                    "category": category,
                    "sourceRef": f"{source}-{category}-{index + 1}",
                    "fetchedAt": now,
                    "payload": {**payload(item), "date": now},
                }
                for index, item in enumerate(items)
            ]

        if category == C.MEDICATION:
            # Only the authorized clinical profile supplies medications; uploaded prescriptions are document context.
            return mapped(
                "medications",
                lambda x: {
                    "medicationName": prop(x, "name"),
                    "dosage": prop(x, "dosage"),
                    "frequency": prop(x, "frequency"),
                    "route": js_or(prop(x, "route"), "Oral"),
                    "startDate": js_or(prop(x, "startDate"), now),
                    "endDate": None,
                    "status": "active",
                },
            )
        if category == C.PRESCRIPTION:
            return mapped(
                "prescriptions",
                lambda x: {
                    "medicationName": js_or(prop(x, "medicationName"), prop(x, "name")),
                    "prescriptionDate": js_or(prop(x, "prescriptionDate"), now),
                    "prescribingProviderRef": js_or(prop(x, "prescribingProviderRef"), None),
                    "instructions": js_or(prop(x, "instructions"), None),
                    "status": js_or(prop(x, "status"), "active"),
                },
            )
        if category == C.DIAGNOSIS:
            return mapped(
                "diagnoses",
                lambda x: {
                    "conditionName": prop(x, "name"),
                    "severity": js_or(prop(x, "severity"), None),
                    "onsetDate": js_or(prop(x, "onsetDate"), None),
                    "status": "active",
                },
            )
        if category == C.ALLERGY:
            return mapped(
                "allergies",
                lambda x: {
                    "allergen": prop(x, "name"),
                    "reactionType": js_or(prop(x, "reaction"), None),
                    "severity": js_or(prop(x, "severity"), None),
                    "status": "active",
                },
            )
        if category == C.LAB_REPORT:
            # A FHIR/source label is provenance, not a governed clinical conclusion.
            def lab(x: Any) -> dict[str, Any]:
                governed = prop(x, "interpretationGoverned") is True
                return {
                    "testName": prop(x, "name"),
                    "value": prop(x, "value"),
                    "unit": js_or(prop(x, "unit"), None),
                    "referenceRange": js_or(prop(x, "referenceRange"), None),
                    "interpretation": js_or(prop(x, "interpretation"), None) if governed else None,
                    "interpretationProvenance": "GOVERNED"
                    if governed
                    else "SOURCE_UNVERIFIED"
                    if truthy(js_or(prop(x, "interpretation"), prop(x, "sourceInterpretation")))
                    else "UNAVAILABLE",
                    "observationDate": js_or(prop(x, "observationDate"), now),
                }

            return mapped("labResults", lab)
        if category == C.CARE_PLAN:
            return mapped(
                "carePlans",
                lambda x: {
                    "category": js_or(prop(x, "category"), None),
                    "status": js_or(prop(x, "status"), None),
                    "activities": prop(x, "activities") if isinstance(prop(x, "activities"), list) else [],
                },
            )
        return []

    def _synthetic_records(self, category: str, now: datetime, date_range_start: Any) -> list[RawHealthRecord]:
        records = [r for r in self._all_synthetic_records(now) if r["category"] == category]
        if truthy(date_range_start):
            records = [
                r
                for r in records
                if not truthy(r["payload"].get("date", UNDEFINED)) or js_date_ge(r["payload"]["date"], date_range_start)
            ]
        return records

    @staticmethod
    def _all_synthetic_records(now: datetime) -> list[RawHealthRecord]:
        """Synthetic fixture data: clearly labelled, not real patient data."""

        def days_ago(d: int) -> datetime:
            return now - timedelta(days=d)

        def rec(category: C, ref: str, payload: dict[str, Any]) -> RawHealthRecord:
            return {"category": category.value, "sourceRef": ref, "fetchedAt": now, "payload": payload}

        fx = " [SYNTHETIC-DEV-FIXTURE]"
        return [
            # --- MEDICATIONS ---
            rec(C.MEDICATION, "dev-src-med-001" + fx, {
                "medicationName": "Metformin", "dosage": "500mg", "frequency": "Twice daily", "route": "Oral",
                "startDate": days_ago(60), "endDate": None, "status": "active", "date": days_ago(60),
            }),
            rec(C.MEDICATION, "dev-src-med-002" + fx, {
                "medicationName": "Amlodipine", "dosage": "5mg", "frequency": "Once daily", "route": "Oral",
                "startDate": days_ago(120), "endDate": None, "status": "active", "date": days_ago(120),
            }),
            rec(C.MEDICATION, "dev-src-med-003-old" + fx, {
                "medicationName": "Paracetamol", "dosage": "500mg", "frequency": "As needed", "route": "Oral",
                "startDate": days_ago(200), "endDate": days_ago(195), "status": "completed", "date": days_ago(200),
            }),
            # --- PRESCRIPTIONS ---
            rec(C.PRESCRIPTION, "dev-src-presc-001" + fx, {
                "medicationName": "Metformin", "prescriptionDate": days_ago(60),
                "prescribingProviderRef": "dev-provider-ref-001",
                "instructions": "Take with meals. Monitor blood sugar weekly.", "status": "active",
                "date": days_ago(60),
            }),
            rec(C.PRESCRIPTION, "dev-src-presc-002" + fx, {
                "medicationName": "Amlodipine", "prescriptionDate": days_ago(120),
                "prescribingProviderRef": "dev-provider-ref-001",
                "instructions": "Take in the morning. Avoid grapefruit juice.", "status": "active",
                "date": days_ago(120),
            }),
            # --- DIAGNOSES ---
            rec(C.DIAGNOSIS, "dev-src-diag-001" + fx, {
                "conditionName": "Type 2 Diabetes Mellitus", "severity": "moderate", "onsetDate": days_ago(365),
                "status": "active", "date": days_ago(365),
            }),
            rec(C.DIAGNOSIS, "dev-src-diag-002" + fx, {
                "conditionName": "Essential Hypertension", "severity": "mild", "onsetDate": days_ago(300),
                "status": "active", "date": days_ago(300),
            }),
            # --- LAB REPORTS ---
            rec(C.LAB_REPORT, "dev-src-lab-001" + fx, {
                "testName": "HbA1c", "value": "7.2", "unit": "%", "referenceRange": "4.0–5.6",
                "interpretation": "abnormal", "observationDate": days_ago(30), "date": days_ago(30),
            }),
            rec(C.LAB_REPORT, "dev-src-lab-002" + fx, {
                "testName": "Fasting Blood Glucose", "value": "128", "unit": "mg/dL", "referenceRange": "70–100",
                "interpretation": "abnormal", "observationDate": days_ago(30), "date": days_ago(30),
            }),
            rec(C.LAB_REPORT, "dev-src-lab-003" + fx, {
                "testName": "Hemoglobin", "value": "13.5", "unit": "g/dL", "referenceRange": "12.0–15.5",
                "interpretation": "normal", "observationDate": days_ago(30), "date": days_ago(30),
            }),
            rec(C.LAB_REPORT, "dev-src-lab-004-old" + fx, {
                "testName": "Complete Blood Count", "value": "Normal", "unit": None, "referenceRange": None,
                "interpretation": "normal", "observationDate": days_ago(365), "date": days_ago(365),
            }),
            # --- INVESTIGATIONS ---
            rec(C.INVESTIGATION, "dev-src-inv-001" + fx, {
                "testName": "ECG", "value": "Normal sinus rhythm", "unit": None, "referenceRange": None,
                "interpretation": "normal", "observationDate": days_ago(90), "date": days_ago(90),
            }),
            # --- ALLERGIES ---
            rec(C.ALLERGY, "dev-src-allergy-001" + fx, {
                "allergen": "Penicillin", "reactionType": "Rash", "severity": "moderate", "status": "active",
                "date": days_ago(500),
            }),
            rec(C.ALLERGY, "dev-src-allergy-002" + fx, {
                "allergen": "Sulfonamides", "reactionType": "Urticaria", "severity": "mild", "status": "active",
                "date": days_ago(400),
            }),
        ]  # fmt: skip


class TransactionState(TypedDict):
    keyPair: KeyPairResult
    consentId: Any
    categories: list[str]
    bundles: list[RawHealthRecordBundle]
    completed: bool
    createdAt: datetime


class AbdmHealthRecordService:
    """Production ABDM provider: requests health information from the HIE-CM gateway (the data arrives later through
    the HIU data-push callback) and processes the pushed, encrypted entries. One instance per process
    (`abdm_health_record_service()`), so the transaction map and the gateway token cache are per process, as the Nest
    singletons are."""

    # ported from src/abdm/services/abdm-health-record.service.ts
    def __init__(
        self,
        settings: Settings | None = None,
        auth_service: AbdmGatewayAuthService | None = None,
        ecdh_service: AbdmEcdhService | None = None,
        fhir_normalizer: FhirNormalizerService | None = None,
    ) -> None:
        self.logger = logging.getLogger("AbdmHealthRecordService")
        self._settings = settings
        self.auth_service = auth_service or AbdmGatewayAuthService(settings)
        self.ecdh_service = ecdh_service or AbdmEcdhService()
        self.fhir_normalizer = fhir_normalizer or FhirNormalizerService()
        # In-memory store for pending async HIU transactions: transactionId -> KeyPair & Bundles
        self.active_transactions: dict[Any, TransactionState] = {}

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    async def fetch_records(self, request: HealthRecordRequest) -> HealthRecordResult:
        subject, categories = request["subjectContext"], request["categories"]
        s = self.settings
        base_url, hiu_id = s.abdm_base_url, s.abdm_hiu_id
        self.logger.info(
            f"[ABDM_PRODUCTION] fetchRecords requested for sessionId={subject['sessionId']} "
            f"categories={','.join(categories)}"
        )
        if not base_url or not s.abdm_client_id or not s.abdm_client_secret or not hiu_id:
            self.logger.warning(
                "[ABDM_PRODUCTION] ABDM configuration incomplete. "
                "Missing base URL, client ID, client secret, or HIU ID."
            )
            return {
                "bundles": [],
                "unavailableCategories": categories,
                "providerErrorCodes": ["ABDM_CONFIGURATION_INCOMPLETE"],
            }

        attempt = 0
        max_retries = s.abdm_max_retries or 2
        timeout_ms = js_or_number(s.abdm_timeout_ms, 10000)
        last_error: Exception | None = None
        loop = asyncio.get_running_loop()
        while attempt < max_retries:
            attempt += 1
            deadline = loop.time() + timeout_ms / 1000  # setTimeout(() => controller.abort(), timeoutMs)
            try:
                # Step 1: Authenticate & Obtain ABDM Gateway Session Token
                access_token = await self.auth_service.get_access_token()
                # Step 2: Generate Curve25519 Ephemeral Key pair for HIU Request
                key_pair = self.ecdh_service.generate_key_pair(24)
                # Step 3: Initiate Health Information Request (Section 5.3.1)
                consent_id = js_or(subject.get("abdmConsentArtefactRef", UNDEFINED), "dev-consent-artifact-001")
                transaction_id = await self._request_health_information(
                    base_url=base_url,
                    hiu_id=hiu_id,
                    access_token=access_token,
                    consent_id=consent_id,
                    key_pair=key_pair,
                    date_range_start=request.get("dateRangeStart", UNDEFINED),
                    date_range_end=request.get("dateRangeEnd", UNDEFINED),
                    deadline=deadline,
                )
                # Store transaction state for callback processing
                self.active_transactions[transaction_id] = {
                    "keyPair": key_pair,
                    "consentId": consent_id,
                    "categories": categories,
                    "bundles": [],
                    "completed": False,
                    "createdAt": clock.now(),
                }
                self.logger.info(
                    "[ABDM_PRODUCTION] Health information requested successfully. "
                    f"Assigned transactionId={transaction_id}"
                )
                # Return initial request result (asynchronous data flow handles push entries)
                return {"bundles": [], "unavailableCategories": [], "providerErrorCodes": []}
            except Exception as err:
                last_error = err
                self.logger.warning(f"[ABDM_PRODUCTION] Attempt {attempt}/{max_retries} failed: {err}")
                if attempt < max_retries:
                    await asyncio.sleep((2**attempt) * 200 / 1000)
        self.logger.error(
            f"[ABDM_PRODUCTION] ABDM fetch failed after {max_retries} retries: "
            f"{last_error if last_error else 'undefined'}"
        )
        return {
            "bundles": [],
            "unavailableCategories": categories,
            "providerErrorCodes": [str(last_error) if last_error and str(last_error) else "ABDM_FETCH_FAILED"],
        }

    async def _request_health_information(
        self,
        *,
        base_url: str,
        hiu_id: str,
        access_token: Any,
        consent_id: Any,
        key_pair: KeyPairResult,
        date_range_start: Any,
        date_range_end: Any,
        deadline: float,
    ) -> str:
        """Section 5.3.1: POST /api/hiecm/data-flow/v3/health-information/request. The REQUEST-ID doubles as the
        transaction id."""
        loop = asyncio.get_running_loop()
        url = f"{strip_trailing_slashes(base_url)}/api/hiecm/data-flow/v3/health-information/request"
        request_id = str(uuid.uuid4())
        timestamp = js_now_iso()
        x_cm_id = self.settings.abdm_x_cm_id
        data_push_url = f"{strip_trailing_slashes(self.settings.abdm_callback_url)}/api/v3/hiu/data/notification"
        from_date = js_to_iso(date_range_start) if truthy(date_range_start) else js_ms_iso(now_ms() - 365 * 86400000)
        to_date = js_to_iso(date_range_end) if truthy(date_range_end) else js_now_iso()

        response = await fetch(
            url,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {tpl(access_token)}",
                "REQUEST-ID": request_id,
                "TIMESTAMP": timestamp,
                "X-CM-ID": x_cm_id,
                "X-HIU-ID": hiu_id,
            },
            body=js_stringify(
                {
                    "hiRequest": {
                        "consent": {"id": consent_id},
                        "dateRange": {"from": from_date, "to": to_date},
                        "dataPushUrl": data_push_url,
                        "keyMaterial": key_pair["keyMaterial"],
                    }
                }
            ),
            timeout_s=deadline - loop.time(),
        )
        if not 200 <= response.status_code <= 299:
            err_text = read_text(await read_body(response, deadline - loop.time()))
            raise FetchError(f"ABDM Data Request failed status={response.status_code}: {err_text}")
        await response.aclose()
        return request_id

    async def process_pushed_data_notification(self, payload: Any) -> dict[str, str]:
        """Processes pushed encrypted health entries received at the HIU Data Push Endpoint
        (POST /api/v3/hiu/data/notification, Section 6.3.5 / 5.3.3)."""
        transaction_id = prop(payload, "transactionId")
        entries = prop(payload, "entries")
        key_material = prop(payload, "keyMaterial")
        self.logger.info(
            f"[HIU_DATA_PUSH] Received data push notification transactionId={tpl(transaction_id)} "
            f"entriesCount={tpl(js_length(entries))}"
        )
        tx_state = self._transaction(transaction_id)
        hiu_private_key_base64 = js_or(tx_state["keyPair"]["privateKeyBase64"] if tx_state else UNDEFINED, "")
        hiu_nonce_base64 = js_or(tx_state["keyPair"]["nonceBase64"] if tx_state else UNDEFINED, "")

        for entry in iterate(entries):
            content = prop(entry, "content")
            if truthy(key_material) and truthy(hiu_private_key_base64):
                decrypted_text = self.ecdh_service.decrypt_payload(
                    encrypted_content_base64=content,
                    hiu_private_key_base64=hiu_private_key_base64,
                    sender_public_key_base64=prop(prop(key_material, "dhPublicKey"), "keyValue"),
                    hiu_nonce_base64=hiu_nonce_base64,
                    sender_nonce_base64=prop(key_material, "nonce"),
                )
            else:
                # Direct Base64 UTF-8 decode
                decrypted_text = node_utf8(node_buffer_from(content))
            # Parse FHIR resource into RawHealthRecordBundle
            bundle = self.fhir_normalizer.normalize_fhir_bundle(
                decrypted_text,
                HealthRecordCategory.MEDICATION,
                js_or(prop(entry, "careContextReference"), "ABDM-HIP"),
            )
            if tx_state:
                tx_state["bundles"].append(bundle)

        if tx_state:
            tx_state["completed"] = True
        # Acknowledge data transfer to HIE-CM (Section 5.3.3 / 6.3.6)
        await self._notify_data_transfer_status(transaction_id, js_or(tx_state["consentId"] if tx_state else "", ""))
        return {"status": "RECEIVED"}

    def _transaction(self, transaction_id: Any) -> TransactionState | None:
        """Map.get(transactionId): keys compare with SameValueZero, so only a string id can match a stored one."""
        if not isinstance(transaction_id, str):
            return None
        return self.active_transactions.get(transaction_id)

    async def _notify_data_transfer_status(self, transaction_id: Any, consent_id: Any) -> None:
        """Section 5.3.3 / 6.3.6: POST /api/hiecm/data-flow/v3/health-information/notify. No timeout, the response
        is not checked, errors are only logged."""
        s = self.settings
        base_url, hiu_id = s.abdm_base_url, s.abdm_hiu_id
        if not base_url or not hiu_id:
            return
        try:
            access_token = await self.auth_service.get_access_token()
            url = f"{strip_trailing_slashes(base_url)}/api/hiecm/data-flow/v3/health-information/notify"
            response = await fetch(
                url,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {tpl(access_token)}",
                    "REQUEST-ID": str(uuid.uuid4()),
                    "TIMESTAMP": js_now_iso(),
                    "X-CM-ID": s.abdm_x_cm_id,
                    "X-HIU-ID": hiu_id,
                },
                body=js_stringify(
                    {
                        "notification": {
                            "consentId": consent_id,
                            "transactionId": transaction_id,
                            "doneAt": js_now_iso(),
                            "notifier": {"type": "HIU", "id": hiu_id},
                            "statusNotification": {
                                "sessionStatus": "TRANSFERRED",
                                "hipId": "ABDM_HIP",
                                "statusResponses": [
                                    {
                                        "careContextReference": "CC-001",
                                        "hiStatus": "OK",
                                        "description": "Care Management",
                                    }
                                ],
                            },
                        }
                    }
                ),
                timeout_s=None,
            )
            await response.aclose()
        except Exception as err:
            self.logger.warning(f"[ABDM_NOTIFY] Failed to notify data transfer: {err}")

    def get_transaction_state(self, transaction_id: Any) -> TransactionState | None:
        return self._transaction(transaction_id)


_abdm_service: AbdmHealthRecordService | None = None


def abdm_health_record_service() -> AbdmHealthRecordService:
    """The process-wide AbdmHealthRecordService (a Nest singleton: the HIU callback controller and the
    'IHealthRecordService' factory share it, with its token cache and transaction map)."""
    global _abdm_service
    if _abdm_service is None:
        _abdm_service = AbdmHealthRecordService()
    return _abdm_service


def reset_abdm_health_record_service() -> None:
    """Drop the process-wide instance (tests)."""
    global _abdm_service
    _abdm_service = None


def select_health_record_service(
    settings: Settings, dev: HealthRecordService, abdm: HealthRecordService
) -> HealthRecordService:
    """The 'IHealthRecordService' factory in src/abdm/abdm.module.ts."""
    logger = logging.getLogger("AbdmModule")
    configured = (
        settings.abdm_enabled
        and bool(settings.abdm_base_url)
        and bool(settings.abdm_client_id)
        and bool(settings.abdm_client_secret)
        and bool(settings.abdm_hiu_id)
    )
    if settings.abdm_enabled and not configured:
        logger.warning(
            "ABDM_ENABLED is set to true, but required production ABDM configuration (base URL, client ID, client "
            "secret, or HIU ID) is incomplete. Safely falling back to DevelopmentHealthRecordService without "
            "breaking application startup."
        )
        return dev
    if configured:
        logger.info("Production ABDM configuration detected. Registering AbdmHealthRecordService.")
        return abdm
    logger.info("ABDM_ENABLED is false. Registering DevelopmentHealthRecordService with synthetic fixtures.")
    return dev


def _db_session_lookup(db: AsyncSession) -> SessionLookup:
    async def lookup(session_id: str, tenant_id: str, external_id: str) -> Any:
        from app.modules.sessions.models import Session

        try:
            sid, tid = uuid.UUID(session_id), uuid.UUID(tenant_id)
        except ValueError:
            # Postgres rejects the parameter: the TypeORM query throws.
            raise ValueError(f'invalid input syntax for type uuid: "{session_id}"') from None
        rows = await db.execute(
            select(Session)
            .where(Session.id == sid, Session.tenant_id == tid, Session.external_id == external_id)
            .limit(1)
        )
        return rows.scalars().first()

    return lookup


def development_health_record_service(db: AsyncSession) -> DevelopmentHealthRecordService:
    """DevelopmentHealthRecordService wired to the composite patient-data provider and the sessions table."""
    from app.modules.patients.service import patient_by_reference

    async def patients(tenant_id: str, reference: str) -> dict[str, Any] | None:
        return await patient_by_reference(db, tenant_id, reference)

    return DevelopmentHealthRecordService(patients, _db_session_lookup(db))


def health_record_service(db: AsyncSession, settings: Settings | None = None) -> HealthRecordService:
    """The service bound to 'IHealthRecordService'."""
    s = settings or get_settings()
    abdm = abdm_health_record_service() if settings is None else AbdmHealthRecordService(s)
    return select_health_record_service(s, development_health_record_service(db), abdm)
