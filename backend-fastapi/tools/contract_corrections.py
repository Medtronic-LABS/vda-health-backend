"""Corrections from the v1 contract review (Harish: Flutter app review; Akash: notes on that review), 7 Dec 2026.

Applied by tools/build_contract.py after the evidence-based build. Each block names the review item it answers;
contract/REVIEW-v1.md is the human-readable status table. Values come from the old code at bd54f35:
  - response types:    src/conversations/interfaces/conversation-response.interface.ts (VdaResponseType)
  - safety statuses:   src/ai/orchestration/ai-orchestrator.service.ts, conversation-turn.entity.ts
  - provenance:        ai-orchestrator.service.ts; PRESCRIPTION_AND_KNOWLEDGE is app-only (Akash)
  - prescription enums: src/database/entities/prescription.entity.ts
  - facility fields:   ai-orchestrator.service.ts (facility_results), patient-facility.controller.ts
"""

from __future__ import annotations

from typing import Any

NULLABLE_STR: dict[str, Any] = {"type": ["string", "null"]}
NULLABLE_NUM: dict[str, Any] = {"type": ["number", "null"]}
NULLABLE_BOOL: dict[str, Any] = {"type": ["boolean", "null"]}
# Extraction confidence is a label, not a number (prescription.service.ts; the app types it string | null).
CONFIDENCE: dict[str, Any] = {
    "type": ["string", "null"],
    "description": "HIGH, MEDIUM, LOW, UNKNOWN, or WORKER_VERIFIED after verification",
}
NULLABLE_STR_LIST: dict[str, Any] = {"type": ["array", "null"], "items": {"type": "string"}}


def ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


PUBLIC_ERROR_CODES = [
    "CONSENT_MISSING",
    "SESSION_NOT_FOUND",
    "SESSION_EXPIRED",
    "SESSION_CLOSED",
    "INVALID_SPEAKER",
    "INVALID_ASSIST_CONTEXT",
    "TENANT_ACCESS_DENIED",
    "IDEMPOTENCY_CONFLICT",
    "INVALID_REQUEST",
    "UPSTREAM_TIMEOUT",
    "TOO_MANY_REQUESTS",
    "RATE_LIMITER_UNAVAILABLE",
    "PRESCRIPTION_EXTRACTION_FAILED",
    "GEMINI_UNAVAILABLE",
    "UNSUPPORTED_FILE",
    "INVALID_FILE",
    "ORCHESTRATION_FAILED",
    "KNOWLEDGE_SERVICE_UNAVAILABLE",
    "PRESCRIPTION_SERVICE_UNAVAILABLE",
    "NO_PATIENT_DATA",
    "INTERNAL_SERVER_ERROR",
]
# Added in review (Harish #7, #8, note 1; Akash #7/#8 additions and suggestion 6). Approved 2026-12-07
# (docs/decisions.md); listed in parity/expected_differences.yaml.
PROPOSED_ERROR_CODES = [
    "TURN_IN_PROGRESS",
    "REPORT_NOT_FOUND",
    "PRESCRIPTION_NOT_FOUND",
    "TURN_NOT_FOUND",
    "MEDICATION_NOT_FOUND",
    "SCHEME_NOT_FOUND",
    "SCHEME_NOT_AVAILABLE_FOR_PATIENT_STATE",
    "PATIENT_CONTEXT_NOT_FOUND",
    "INVALID_CREDENTIALS",
    "ACCOUNT_LOCKED",
    "PHONE_ALREADY_REGISTERED",
    "FILE_TOO_LARGE",
]

RESPONSE_TYPES = [
    "text",
    "action",
    "education",
    "scheme",
    "facility",
    "escalation",
    "teleconsultation",
    "reminder",
    "medication",
    "trend_vital",
]
SAFETY_STATUSES = [
    "SAFE",
    "ESCALATED_BY_RULE",
    "WITHHELD_QUALITY",
    "WITHHELD_BY_RAGAS",
    "WITHHELD_BY_RULE",
    "IDENTITY_ACCESS_RESTRICTED",
    "CLINICAL_REVIEW",
]
PROVENANCE = ["KNOWLEDGE", "FHIR_R4", "PRESCRIPTION", "REMINDER", "PRESCRIPTION_AND_KNOWLEDGE"]
EXTRACTION_STATUSES = ["REVIEW_REQUIRED", "EXTRACTED", "APPROVED", "REJECTED", "FAILED"]
VERIFICATION_STATUSES = [
    "UNVERIFIED",
    "PENDING_VERIFICATION",
    "VERIFIED",
    "REJECTED",
    "NEEDS_RESUBMISSION",
    "SUPERSEDED",
]

SCHEMAS: dict[str, Any] = {
    # Harish #3: one profile shape for signup, login, refresh, GET/PUT profile; abhaNumber only when the patient has one.
    "UserProfile": {
        "type": "object",
        "required": [
            "id",
            "fullName",
            "phone",
            "age",
            "gender",
            "state",
            "district",
            "language",
            "preferredLanguage",
            "createdAt",
            "updatedAt",
        ],
        "properties": {
            "id": {"type": "string", "format": "uuid"},
            "fullName": {"type": "string"},
            "phone": {"type": "string", "pattern": "^[6-9][0-9]{9}$"},
            "age": {"type": "integer"},
            "gender": {"type": "string", "enum": ["male", "female", "other"]},
            "state": {"type": "string"},
            "district": {"type": "string"},
            "language": {"type": "string", "enum": ["hi", "en", "ta", "kn"]},
            "preferredLanguage": {"type": "string", "enum": ["hi", "en", "ta", "kn"]},
            "abhaNumber": {"type": "string", "description": "Present only when the patient has saved one"},
            "createdAt": {"type": "string", "format": "date-time"},
            "updatedAt": {"type": "string", "format": "date-time"},
        },
    },
    "AuthResponse": {
        "type": "object",
        "required": ["token", "tokenType", "expiresAt", "expiresInSeconds", "refreshToken", "refreshExpiresAt", "user"],
        "properties": {
            "token": {"type": "string", "description": "HS256 JWT"},
            "tokenType": {"type": "string", "enum": ["Bearer"]},
            "expiresAt": {"type": "string", "format": "date-time"},
            "expiresInSeconds": {"type": "integer"},
            "refreshToken": {
                "type": "string",
                "pattern": "^[A-Za-z0-9_-]{43}$",
                "description": "On refresh, echoes the client's nextRefreshToken",
            },
            "refreshExpiresAt": {"type": "string", "format": "date-time"},
            "user": ref("UserProfile"),
        },
    },
    # Harish #5, #12; Akash: iphsLevel and emergencyCapability are NOT NULL with default 'UNKNOWN'.
    "FacilityResult": {
        "type": "object",
        "required": ["name"],
        "description": (
            "Two shapes share this schema. Facility answers include the IPHS fields (iphsLevel and "
            "emergencyCapability always set, 'UNKNOWN' by default). Emergency replies "
            "(response_type = escalation) use a short form: name, location, contact, hospitalType, schemes, "
            "emergencyCapabilityVerified, distanceKm, travelTimeMinutes. Verified against recordings."
        ),
        "properties": {
            "name": {"type": "string"},
            "emergencyCapabilityVerified": {"type": "boolean", "description": "Emergency replies only"},
            "state": NULLABLE_STR,
            "district": NULLABLE_STR,
            "locality": NULLABLE_STR,
            "city": NULLABLE_STR,
            "address": NULLABLE_STR,
            "hospitalType": NULLABLE_STR,
            "contactNumber": NULLABLE_STR,
            "schemes": {"type": "array", "items": {"type": "string"}},
            "specialityCodes": NULLABLE_STR_LIST,
            "supportedServices": NULLABLE_STR_LIST,
            "emergencyAvailable": NULLABLE_BOOL,
            "distanceKm": NULLABLE_NUM,
            "travelTimeMinutes": NULLABLE_NUM,
            "iphsLevel": {
                "type": "string",
                "description": "Facility answers: always present, 'UNKNOWN' when not classified",
            },
            "iphsClassification": NULLABLE_STR,
            "iphsServices": {"type": ["object", "null"], "additionalProperties": True},
            "emergencyCapability": {
                "type": "string",
                "description": "Facility answers: always present, 'UNKNOWN' when not known",
            },
            "referralLevel": NULLABLE_STR,
            "iphsSource": NULLABLE_STR,
            "iphsVerified": NULLABLE_BOOL,
            "source": NULLABLE_STR,
            "matchedSourceServices": NULLABLE_STR_LIST,
        },
        "additionalProperties": True,
    },
    "PatientFacility": {
        "type": "object",
        "required": ["id", "name", "iphsLevel", "emergencyCapability"],
        "properties": {
            "id": {"type": "string"},
            "name": {"type": "string"},
            "facilityType": NULLABLE_STR,
            "ownership": NULLABLE_STR,
            "address": NULLABLE_STR,
            "city": NULLABLE_STR,
            "district": NULLABLE_STR,
            "state": NULLABLE_STR,
            "contactNumber": NULLABLE_STR,
            "schemes": {"type": "array", "items": {"type": "string"}},
            "pmjayListed": {"type": "boolean"},
            "iphsLevel": {"type": "string"},
            "emergencyCapability": {
                "type": "string",
                "enum": ["UNKNOWN", "SOURCE_REPORTED_CAPABLE", "SOURCE_REPORTED_NOT_CAPABLE"],
                "description": "Or an IPHS overlay value when one exists",
            },
            "distanceKm": NULLABLE_NUM,
            "travelTimeMinutes": NULLABLE_NUM,
            "sourceKind": {"type": "string"},
            "sourceVersion": NULLABLE_STR,
        },
        "additionalProperties": True,
    },
    # Harish #6 (+ Akash suggestion 11: show unverified extractions to the patient only as "waiting for verification").
    "Medication": {
        "type": "object",
        "properties": {
            k: NULLABLE_STR
            for k in [
                "medicationName",
                "normalizedName",
                "strength",
                "dosage",
                "dosageForm",
                "route",
                "frequency",
                "timing",
                "duration",
                "instructions",
            ]
        }
        | {"confidence": CONFIDENCE},
        "additionalProperties": True,
    },
    "Investigation": {
        "type": "object",
        "properties": {k: NULLABLE_STR for k in ["rawName", "normalizedName", "reason", "instructions"]}
        | {"confidence": CONFIDENCE},
        "additionalProperties": True,
    },
    # Harish #4, #9; Akash #4, suggestion 7, 13.
    "TurnContent": {
        "type": "object",
        "required": ["summary"],
        "properties": {
            "summary": {"type": "string"},
            "en": {"type": "string"},
            "hi": {"type": "string"},
            "patient_text": {"type": "string"},
            "spoken_summary": {"type": "string"},
            "sections": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "body": {"type": "string"},
                        "bullets": {"type": "array", "items": {"type": "string"}},
                    },
                },
            },
            "cards": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            "medications": {"type": "array", "items": ref("Medication")},
            "actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["label", "action"],
                    "properties": {"label": {"type": "string"}, "action": {"type": "string"}},
                },
            },
            "provenance": {
                "type": "string",
                "enum": PROVENANCE,
                "description": "Source label. FHIR_R4 is experimental (not in the proposed design); "
                "PRESCRIPTION_AND_KNOWLEDGE is understood by the app but the backend "
                "never sends it today.",
            },
            "facility_results": {"type": "array", "items": ref("FacilityResult")},
        },
        "additionalProperties": True,
    },
    "TurnResponse": {
        "type": "object",
        "required": ["turn_number", "session_id", "response_type", "content", "correlation_id", "safety_status"],
        "properties": {
            "turn_number": {"type": "integer"},
            "session_id": {"type": "string", "format": "uuid"},
            "response_type": {
                "type": "string",
                "enum": RESPONSE_TYPES,
                "description": "The emergency card is driven by response_type = 'escalation' alone.",
            },
            "content": ref("TurnContent"),
            "correlation_id": {"type": "string"},
            "safety_status": {"type": "string", "enum": SAFETY_STATUSES},
            "intent": {
                "type": ["string", "null"],
                "description": "Informational only; not frozen as an enum (routing may change after v1).",
            },
            "selected_agent": NULLABLE_STR,
            "latency": {"type": "number"},
            "created_at": {"type": "string", "format": "date-time"},
        },
        "additionalProperties": True,
    },
}


def _set_response(doc: dict[str, Any], method: str, path: str, status: str, schema: dict[str, Any]) -> None:
    op = doc["paths"][path][method]
    resp = op["responses"].setdefault(status, {"description": "OK"})
    resp["content"] = {"application/json": {"schema": schema}}


def _error(desc: str) -> dict[str, Any]:
    return {"description": desc, "content": {"application/json": {"schema": ref("ErrorEnvelope")}}}


def _strip_required(schema: Any) -> None:
    """Harish #12: required flags inferred from samples are unreliable; make inferred fields optional."""
    if isinstance(schema, dict):
        if "$ref" not in schema:
            schema.pop("required", None)
        for v in schema.values():
            _strip_required(v)
    elif isinstance(schema, list):
        for v in schema:
            _strip_required(v)


def apply(doc: dict[str, Any]) -> list[str]:
    log: list[str] = []
    paths = doc["paths"]
    comps = doc["components"]["schemas"]

    # #12 first, on the evidence-inferred parts only (shared schemas below are hand-checked against the code).
    for item in paths.values():
        for op in item.values():
            for resp in op.get("responses", {}).values():
                for media in resp.get("content", {}).values():
                    if "$ref" not in media.get("schema", {}):
                        _strip_required(media.get("schema"))
    log.append("H12: inferred response fields made optional; shared schemas carry checked required lists")

    comps.update(SCHEMAS)

    # Error envelope: Note 2 (correlation_id explicit) + code list + proposed codes.
    env = comps["ErrorEnvelope"]["properties"]["error"]
    env["required"] = ["code", "message", "retryable", "patient_safe_message", "correlation_id", "detail"]
    env["properties"]["correlation_id"] = {"type": "string"}
    env["properties"]["detail"] = {"description": "The framework's error object (message, error, statusCode) or {}"}
    env["properties"]["code"] = {
        "type": "string",
        "enum": PUBLIC_ERROR_CODES + PROPOSED_ERROR_CODES,
        "description": "Public error code. Codes added in v1 review (approved 2026-12-07): "
        + ", ".join(PROPOSED_ERROR_CODES)
        + ". Each error carries its own "
        "code; the old backend derived some from the HTTP status.",
    }
    env["properties"]["patient_safe_message"]["description"] = (
        "Patient-facing text (en, hi). Wording needs Dr. Garima's sign-off before the freeze (Akash suggestion 10)."
    )
    log.append("N2/A10: ErrorEnvelope lists correlation_id and detail; code enum + proposed codes; sign-off note")

    # Note 2: optional tracing headers on every operation.
    doc["components"]["parameters"] = {
        "traceparent": {
            "name": "traceparent",
            "in": "header",
            "required": False,
            "schema": {"type": "string"},
            "description": "W3C trace context (Flutter app, OpenTelemetry)",
        },
        "x-correlation-id": {
            "name": "x-correlation-id",
            "in": "header",
            "required": False,
            "schema": {"type": "string"},
            "description": "Echoed back; generated when absent",
        },
    }
    for item in paths.values():
        for op in item.values():
            op.setdefault("parameters", [])
            op["parameters"] += [
                {"$ref": "#/components/parameters/traceparent"},
                {"$ref": "#/components/parameters/x-correlation-id"},
            ]
    log.append("N2: traceparent and x-correlation-id documented on every operation")

    # #3 / auth shapes; #10 public sign-in.
    for p, m, st in [
        ("/api/v1/auth/signup", "post", "201"),
        ("/api/v1/auth/login", "post", "201"),
        ("/api/v1/auth/refresh", "post", "200"),
    ]:
        _set_response(doc, m, p, st, ref("AuthResponse"))
    for m in ("get", "put"):
        _set_response(doc, m, "/api/v1/auth/profile", "200", ref("UserProfile"))
    paths["/api/v1/auth/login"]["post"]["responses"]["401"] = _error("INVALID_CREDENTIALS: wrong mobile number or mPIN")
    paths["/api/v1/auth/login"]["post"]["responses"]["429"] = _error(
        "ACCOUNT_LOCKED: 5 wrong mPINs lock sign-in for 15 minutes; TOO_MANY_REQUESTS: rate limit"
    )
    paths["/api/v1/auth/signup"]["post"]["responses"]["409"] = _error("PHONE_ALREADY_REGISTERED")
    for p in ("/api/v1/auth/signup", "/api/v1/auth/login"):
        paths[p]["post"]["security"] = []
        paths[p]["post"]["description"] = (
            "Public (rate-limited by IP). v1 has no phone verification step "
            "(Akash suggestion 12); the mPIN is exactly 4 digits."
        )
    log.append(
        "H3/H10/A12: AuthResponse + UserProfile on 5 operations; signup/login public; no phone verification in v1"
    )

    # #1 STT upload field + Akash 8 (no provider in the contract).
    stt = paths["/api/v1/voice/stt"]["post"]
    stt["requestBody"] = {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["audio"],
                    "properties": {
                        "audio": {"type": "string", "format": "binary", "description": "Max 10 MB"},
                        "language_code": {"type": "string", "enum": ["hi-IN", "en-IN"]},
                        "duration_ms": {"type": "string", "pattern": "^[0-9]+$"},
                    },
                }
            }
        },
    }
    stt["description"] = (
        "The server chooses the speech provider. The old backend also accepts a 'provider' "
        "form field; it is not part of v1."
    )
    log.append("H1/A8: STT part is 'audio' (required); provider not in v1")

    # Akash 9: TTS languages for the pilot.
    tts = paths["/api/v1/voice/tts"]["post"]
    tts["description"] = (
        "Pilot languages are hi-IN and en-IN; ta-IN and kn-IN are accepted but not supported in the pilot."
    )

    # #2 reminder_times list: comes from the fixed DTO extractor; assert it.
    rem = comps.get("PrescriptionReminderContextDto", {}).get("properties", {}).get("reminder_times", {})
    assert rem.get("type") == "array", "reminder_times must be a list (H2)"
    log.append("H2: reminder_times is a list of up to 4 HH:MM strings")

    # #4/#9: turn response.
    turns = paths["/api/v1/sessions/{session_id}/turns"]["post"]
    _set_response(doc, "post", "/api/v1/sessions/{session_id}/turns", "201", ref("TurnResponse"))
    turns["responses"]["410"] = _error("SESSION_EXPIRED (status fixed at 410); the app starts a new session")
    turns["responses"].setdefault("403", _error("SESSION_CLOSED, TENANT_ACCESS_DENIED"))
    turns["responses"]["403"]["description"] = (
        "SESSION_CLOSED (the app starts a new session, as for SESSION_EXPIRED) or TENANT_ACCESS_DENIED"
    )
    turns["responses"]["409"] = _error(
        "IDEMPOTENCY_CONFLICT (same key, different body) or TURN_IN_PROGRESS "
        "(a retry while the first request still runs; retry with the same key)"
    )
    turns["responses"]["404"] = _error(
        "SESSION_NOT_FOUND (session gone: start a new one), REPORT_NOT_FOUND, "
        "PRESCRIPTION_NOT_FOUND, TURN_NOT_FOUND (the session is still valid)"
    )
    log.append("H4/H7/H9/A4/A7: TurnResponse with enums, provenance, sections[].title; 410/403/409 documented")

    # #5 facilities.
    pf = paths["/api/v1/patient/facilities"]["get"]
    _set_response(
        doc,
        "get",
        "/api/v1/patient/facilities",
        "200",
        {
            "type": "object",
            "properties": {
                "scope": {"type": "object", "additionalProperties": True},
                "facilities": {"type": "array", "items": ref("PatientFacility")},
                "notice": {"type": "string"},
            },
            "additionalProperties": True,
        },
    )
    for prm in pf.get("parameters", []):
        if prm.get("name") == "limit":
            prm["schema"] = {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}
    log.append("H5/N10/A-#12: facility schemas typed and nullable; limit is an integer")

    # #6 prescriptions.
    sub = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "format": "uuid"},
            "prescriptionId": {"type": "string", "format": "uuid"},
            "sessionId": {"type": ["string", "null"]},
            "filename": NULLABLE_STR,
            "medications": {"type": "array", "items": ref("Medication")},
            "investigations": {"type": "array", "items": ref("Investigation")},
            "extractionStatus": {"type": "string", "enum": EXTRACTION_STATUSES},
            "verificationStatus": {"type": "string", "enum": VERIFICATION_STATUSES},
            "activePlan": {"type": "boolean"},
            "planRevision": {"type": "integer"},
            "supersedesPrescriptionId": {
                "type": ["string", "null"],
                "description": "A plan replaces the active one only if its prescription is newer",
            },
            "createdAt": {"type": "string", "format": "date-time"},
            "updatedAt": {"type": "string", "format": "date-time"},
        },
        "additionalProperties": True,
    }
    comps["PrescriptionSubmission"] = sub
    _set_response(doc, "post", "/api/v1/sessions/{sessionId}/prescriptions", "201", ref("PrescriptionSubmission"))
    _set_response(
        doc,
        "get",
        "/api/v1/sessions/{sessionId}/prescriptions",
        "200",
        {"type": "array", "items": ref("PrescriptionSubmission")},
    )
    _set_response(
        doc,
        "get",
        "/api/v1/sessions/{sessionId}/prescriptions/current",
        "200",
        {
            "type": "object",
            "properties": {
                "activePlan": {"oneOf": [ref("PrescriptionSubmission"), {"type": "null"}]},
                "latestSubmission": {"oneOf": [ref("PrescriptionSubmission"), {"type": "null"}]},
            },
            "additionalProperties": True,
        },
    )
    log.append("H6/H9: Medication/Investigation schemas (all nullable) in upload, list and current; status enums")

    # #11 upload request; note 7 (413).
    upload_ops = [
        ("post", "/api/v1/sessions/{sessionId}/prescriptions"),
        ("post", "/api/v1/sessions/{sessionId}/reports"),
        ("post", "/api/v1/dev/demo/patients/{patientId}/prescriptions"),
        ("post", "/api/v1/voice/stt"),
    ]
    for m, p in upload_ops:
        op = paths[p][m]
        if p.endswith("/prescriptions"):
            op["requestBody"] = {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["file"],
                            "properties": {"file": {"type": "string", "format": "binary", "description": "Max 10 MB"}},
                        }
                    }
                },
            }
        op["responses"]["413"] = _error("FILE_TOO_LARGE: file over 10 MB (the old backend sent INTERNAL_SERVER_ERROR)")
    log.append("H11/N7: prescription upload has one required 'file' part; 413 documented on uploads")

    # Akash 13: experimental parts.
    for p, item in paths.items():
        if "/reports" in p:
            for op in item.values():
                op["x-vda-experimental"] = True
                op["description"] = (
                    op.get("description", "") + " Experimental: switched off in the app and not "
                    "in the proposed design; not frozen in v1."
                ).strip()
    log.append("A13: report endpoints and FHIR_R4 provenance marked experimental")

    doc["info"]["description"] += (
        "\n\n**Frozen 7 Dec 2026** after review by the Flutter app lead (Harish) and the AI lead (Akash); see "
        "contract/REVIEW-v1.md. Changes now need agreement from both and a new version."
    )
    return log


def apply_v1_0_1(doc: dict[str, Any]) -> list[str]:
    """Contract v1.0.1 (8 Dec 2026): documentation-only corrections from contract/ERRATA-v1.0.1.md, approved by Harish
    and Akash. No API change: the old backend already returns these values and statuses."""
    paths = doc["paths"]

    def props(path: str, method: str, status: str = "200") -> dict[str, Any]:
        schema = paths[path][method]["responses"][status]["content"]["application/json"]["schema"]
        return (schema.get("items") if schema.get("type") == "array" else schema)["properties"]

    def nullable(prop: dict[str, Any], kind: str) -> None:
        prop.clear()
        prop["type"] = [kind, "null"]

    facility = props("/api/v1/admin/facilities", "get")
    for name, kind in (
        ("city", "string"),
        ("latitude", "string"),
        ("longitude", "string"),
        ("contactNumber", "string"),
        ("empanelmentType", "string"),
        ("emergencyAvailable", "boolean"),
        ("pmjayStatus", "boolean"),
    ):
        nullable(facility[name], kind)
    for path, item in paths.items():
        if path.startswith("/api/v1/dev/demo/patients"):
            for op in item.values():
                for resp in op.get("responses", {}).values():
                    schema = resp.get("content", {}).get("application/json", {}).get("schema", {})
                    target = schema.get("items") if schema.get("type") == "array" else schema
                    city = (target or {}).get("properties", {}).get("city")
                    if city == {"type": "null"}:
                        nullable(city, "string")
    docs = props("/api/v1/admin/knowledge/documents", "get")
    nullable(docs["metadata"], "object")
    nullable(docs["checksum"], "string")
    cost = props("/api/v1/telemetry/cost-summary", "get")
    cost["unnecessaryCallsRate"] = {"type": "number"}
    extra = [
        (
            "/api/v1/sessions/{sessionId}/follow-ups",
            "get",
            "403",
            "TENANT_ACCESS_DENIED: the session belongs to another user",
        ),
        (
            "/api/v1/sessions/{sessionId}/follow-ups/{followUpId}/attendance",
            "post",
            "409",
            "FOLLOW_UP_ATTENDANCE_ALREADY_RECORDED: attendance already recorded with the opposite answer",
        ),
        (
            "/api/v1/admin/facilities/import/documents/{documentId}",
            "post",
            "400",
            "state is required, or FACILITY_SOURCE_DOCUMENT_MUST_BE_ACTIVE",
        ),
        (
            "/api/v1/admin/facilities/import/documents/{documentId}/file",
            "post",
            "400",
            "FACILITY_SOURCE_CHECKSUM_MISMATCH, file is required., or the document-import 400s",
        ),
    ]
    for path, method, status, desc in extra:
        paths[path][method]["responses"][status] = _error(desc)
    doc["info"]["version"] = "1.0.1"
    doc["info"]["description"] += (
        "\n\n**v1.0.1 (8 Dec 2026):** documentation-only corrections (nullable fields, a decimal rate, four error "
        "statuses the backend already returned), approved by Harish and Akash; see contract/ERRATA-v1.0.1.md."
    )
    return [
        "v1.0.1: ERRATA-v1.0.1.md applied (A: nullable facility/patient fields, B: nullable knowledge fields, "
        "C: decimal rate, D: 403/409/400 statuses)"
    ]
