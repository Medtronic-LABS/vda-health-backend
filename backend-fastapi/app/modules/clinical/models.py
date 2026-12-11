"""Normalized VDA clinical context models and the provider-independent interfaces.

Ported from:
  src/abdm/models/clinical-context.models.ts
  src/abdm/interfaces/health-record-service.interface.ts
  src/abdm/interfaces/clinical-context-service.interface.ts

The TS interfaces become TypedDicts with the same camelCase keys, so a context serializes with `js_stringify` exactly
as the old object did (key order = construction order). `Date` fields are aware UTC datetimes (or
`app.core.jsjson.INVALID_DATE`); an optional property that is absent in TS is an absent key here.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, NotRequired, Protocol, TypedDict


class HealthRecordCategory(StrEnum):
    MEDICATION = "MEDICATION"
    PRESCRIPTION = "PRESCRIPTION"
    DIAGNOSIS = "DIAGNOSIS"
    LAB_REPORT = "LAB_REPORT"
    INVESTIGATION = "INVESTIGATION"
    ALLERGY = "ALLERGY"
    CARE_PLAN = "CARE_PLAN"


# ---- clinical-context.models.ts ---------------------------------------------------------------------


class MedicationContext(TypedDict):
    medicationName: str
    dosage: str | None
    frequency: str | None
    route: str | None
    startDate: datetime | None
    endDate: datetime | None
    status: str  # 'active' | 'stopped' | 'completed' | 'unknown'
    sourceRef: str  # provenance only, never for AI context
    retrievedAt: datetime


class PrescriptionContext(TypedDict):
    medicationName: str
    prescriptionDate: datetime | None
    prescribingProviderRef: str | None
    instructions: str | None
    status: str
    sourceRef: str
    retrievedAt: datetime


class DiagnosisContext(TypedDict):
    conditionName: str
    severity: str | None
    onsetDate: datetime | None
    status: str
    sourceRef: str
    retrievedAt: datetime


class LabResultContext(TypedDict):
    testName: str
    value: str | None
    unit: str | None
    referenceRange: str | None
    interpretation: str | None
    interpretationProvenance: NotRequired[str]  # 'GOVERNED' | 'SOURCE_UNVERIFIED' | 'UNAVAILABLE'
    observationDate: datetime | None
    sourceRef: str
    retrievedAt: datetime


class CarePlanContext(TypedDict):
    category: str | None
    status: str | None
    activities: list[str]
    sourceRef: str
    retrievedAt: datetime


class AllergyContext(TypedDict):
    allergen: str
    reactionType: str | None
    severity: str | None
    status: str
    sourceRef: str
    retrievedAt: datetime


class ClinicalContext(TypedDict):
    sessionId: str
    subjectRef: str  # HMAC of subjectAbhaRef, never the raw reference
    intent: str
    medications: NotRequired[list[MedicationContext]]
    prescriptions: NotRequired[list[PrescriptionContext]]
    diagnoses: NotRequired[list[DiagnosisContext]]
    labResults: NotRequired[list[LabResultContext]]
    allergies: NotRequired[list[AllergyContext]]
    carePlans: NotRequired[list[CarePlanContext]]
    unavailableCategories: list[str]
    partialResult: bool
    retrievalTimestamp: datetime
    consentVersion: str


# ---- health-record-service.interface.ts ---------------------------------------------------------------


class HealthRecordSubjectContext(TypedDict):
    tenantId: str
    subjectAbhaRef: str  # never log raw
    sessionId: str
    correlationId: str
    abdmConsentArtefactRef: NotRequired[Any]  # str | UNDEFINED


class HealthRecordRequest(TypedDict):
    subjectContext: HealthRecordSubjectContext
    categories: list[str]
    dateRangeStart: NotRequired[Any]  # datetime | INVALID_DATE | UNDEFINED
    dateRangeEnd: NotRequired[Any]


class RawHealthRecord(TypedDict):
    category: str
    sourceRef: str
    payload: Any  # Record<string, unknown> (the FHIR default branch passes any JSON value through)
    fetchedAt: datetime


class RawHealthRecordBundle(TypedDict):
    category: str
    records: list[RawHealthRecord]
    partialResult: bool
    fetchedAt: datetime


class HealthRecordResult(TypedDict):
    bundles: list[RawHealthRecordBundle]
    unavailableCategories: list[str]
    providerErrorCodes: list[str]


class HealthRecordService(Protocol):
    """IHealthRecordService"""

    async def fetch_records(self, request: HealthRecordRequest) -> HealthRecordResult: ...


# ---- clinical-context-service.interface.ts ------------------------------------------------------------


class ClinicalContextRequest(TypedDict):
    sessionId: str
    tenantId: str
    subjectAbhaRef: str  # from the verified HostIdentity, never patient input
    vdaConsentArtifactId: str
    intent: str
    requiredRecordCategories: NotRequired[list[str] | None]
    correlationId: str
    abdmConsentArtefactRef: NotRequired[str]
