"""Group 6: Jest specs for the clinical-context stack, ported.

  src/abdm/abdm-provider-selection.spec.ts  (ABDM Provider Selection & Offline Foundation (Phase 7))
  src/abdm/fhir-normalizer.spec.ts          (FhirNormalizerService (Phase 7))

The NestJS module-wiring assertions (spec 1-3) map to `select_health_record_service`, the port of the
'IHealthRecordService' useFactory in src/abdm/abdm.module.ts. Plus JSON.stringify(v, null, 2) parity for
`js_stringify(indent=2)` (values and expected text produced by Node).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.core.jsjson import UNDEFINED, js_stringify
from app.modules.clinical.fhir_normalizer import FhirNormalizerService
from app.modules.clinical.health_records import (
    AbdmHealthRecordService,
    DevelopmentHealthRecordService,
    select_health_record_service,
)
from app.modules.clinical.models import HealthRecordCategory


def _select(**cfg: Any) -> Any:
    settings = SimpleNamespace(**cfg)
    dev, abdm = DevelopmentHealthRecordService(), AbdmHealthRecordService(cast(Any, settings))
    return select_health_record_service(cast(Any, settings), dev, abdm)


# ---- src/abdm/abdm-provider-selection.spec.ts ------------------------------------------------------------


def test_abdm_enabled_false_selects_development_health_record_service() -> None:
    provider = _select(
        abdm_enabled=False, abdm_base_url=None, abdm_client_id=None, abdm_client_secret=None, abdm_hiu_id=None
    )
    assert provider is not None
    assert isinstance(provider, DevelopmentHealthRecordService)
    assert not isinstance(provider, AbdmHealthRecordService)


def test_abdm_enabled_true_with_valid_credentials_selects_abdm_health_record_service() -> None:
    provider = _select(
        abdm_enabled=True,
        abdm_base_url="https://gateway.abdm.gov.in",
        abdm_client_id="client-123",
        abdm_client_secret="secret-456",
        abdm_hiu_id="hiu-789",
    )
    assert provider is not None
    assert isinstance(provider, AbdmHealthRecordService)


def test_abdm_enabled_true_with_missing_credentials_falls_back_to_development_service() -> None:
    provider = _select(abdm_enabled=True, abdm_base_url="", abdm_client_id="", abdm_client_secret="", abdm_hiu_id="")
    assert provider is not None
    assert isinstance(provider, DevelopmentHealthRecordService)


async def test_development_health_record_service_returns_synthetic_records_marked_as_fixtures() -> None:
    dev_service = DevelopmentHealthRecordService()
    result = await dev_service.fetch_records(
        {
            "subjectContext": {
                "sessionId": "test-session",
                "tenantId": "00000000-0000-0000-0000-000000000000",
                "subjectAbhaRef": "dev-subject-abha-ref-123",
                "correlationId": "test-corr-id",
                "abdmConsentArtefactRef": "dev-consent-001",
            },
            "categories": [HealthRecordCategory.MEDICATION, HealthRecordCategory.LAB_REPORT],
        }
    )
    assert len(result["bundles"]) == 2
    assert len(result["unavailableCategories"]) == 0
    med = next((b for b in result["bundles"] if b["category"] == HealthRecordCategory.MEDICATION), None)
    assert med is not None
    assert "[SYNTHETIC-DEV-FIXTURE]" in med["records"][0]["sourceRef"]


async def test_abdm_service_unconfigured_returns_configuration_incomplete() -> None:
    """Not a Jest case: the fail-closed result the old AbdmHealthRecordService returns without credentials."""
    svc = AbdmHealthRecordService(
        cast(Any, SimpleNamespace(abdm_base_url="", abdm_client_id="c", abdm_client_secret="s", abdm_hiu_id="h"))
    )
    request: Any = {"subjectContext": {"sessionId": "s"}, "categories": ["MEDICATION"]}
    result = await svc.fetch_records(request)
    assert result == {
        "bundles": [],
        "unavailableCategories": ["MEDICATION"],
        "providerErrorCodes": ["ABDM_CONFIGURATION_INCOMPLETE"],
    }


# ---- src/abdm/fhir-normalizer.spec.ts ---------------------------------------------------------------------


@pytest.fixture
def normalizer() -> FhirNormalizerService:
    return FhirNormalizerService()


def test_normalizes_fhir_medication_request_bundle(normalizer: FhirNormalizerService) -> None:
    fhir_payload = {
        "resourceType": "Bundle",
        "entry": [
            {
                "resource": {
                    "resourceType": "MedicationRequest",
                    "medicationCodeableConcept": {"text": "Metformin 500mg"},
                    "dosageInstruction": [{"text": "Take twice daily after meals"}],
                    "status": "active",
                    "authoredOn": "2026-08-01T10:00:00Z",
                }
            }
        ],
    }
    bundle = normalizer.normalize_fhir_bundle(fhir_payload, HealthRecordCategory.MEDICATION, "HIP-REF-001")
    assert bundle["category"] == HealthRecordCategory.MEDICATION
    assert len(bundle["records"]) == 1
    assert bundle["records"][0]["payload"]["medicationName"] == "Metformin 500mg"
    assert bundle["records"][0]["payload"]["dosage"] == "Take twice daily after meals"


def test_normalizes_fhir_observation_into_lab_report_bundle(normalizer: FhirNormalizerService) -> None:
    fhir_payload = {
        "resourceType": "Observation",
        "code": {"text": "HbA1c"},
        "valueQuantity": {"value": 7.2, "unit": "%"},
        "referenceRange": "4.0–5.6",
        "interpretation": "abnormal",
        "effectiveDateTime": "2026-08-10T08:00:00Z",
    }
    bundle = normalizer.normalize_fhir_bundle(fhir_payload, HealthRecordCategory.LAB_REPORT, "HIP-REF-LAB")
    assert bundle["category"] == HealthRecordCategory.LAB_REPORT
    assert len(bundle["records"]) == 1
    assert bundle["records"][0]["payload"]["testName"] == "HbA1c"
    assert bundle["records"][0]["payload"]["value"] == "7.2"
    assert bundle["records"][0]["payload"]["unit"] == "%"


def test_normalizes_fhir_condition_into_diagnosis_bundle(normalizer: FhirNormalizerService) -> None:
    fhir_payload = {
        "resourceType": "Condition",
        "code": {"text": "Type 2 Diabetes Mellitus"},
        "severity": {"text": "moderate"},
        "onsetDateTime": "2025-01-15T00:00:00Z",
        "clinicalStatus": "active",
    }
    bundle = normalizer.normalize_fhir_bundle(fhir_payload, HealthRecordCategory.DIAGNOSIS, "HIP-REF-DIAG")
    assert bundle["category"] == HealthRecordCategory.DIAGNOSIS
    assert len(bundle["records"]) == 1
    assert bundle["records"][0]["payload"]["conditionName"] == "Type 2 Diabetes Mellitus"


# ---- JSON.stringify(v, null, 2) ------------------------------------------------------------------------

INDENT_CASES: list[tuple[Any, str]] = [
    ({}, "{}"),
    ([], "[]"),
    ({"a": []}, '{\n  "a": []\n}'),
    ({"a": {}}, '{\n  "a": {}\n}'),
    ([1, [2, []], {}], "[\n  1,\n  [\n    2,\n    []\n  ],\n  {}\n]"),
    ({"a": None, "b": UNDEFINED, "c": [UNDEFINED, 1]}, '{\n  "a": null,\n  "c": [\n    null,\n    1\n  ]\n}'),
    ('x\n"é\u2028', '"x\\n\\"é\u2028"'),
    (
        {"k": {"n": 1.5, "m": 0, "big": 1e21, "t": True}},
        '{\n  "k": {\n    "n": 1.5,\n    "m": 0,\n    "big": 1e+21,\n    "t": true\n  }\n}',
    ),
    (
        [{"a": {"b": {"c": [1]}}}],
        '[\n  {\n    "a": {\n      "b": {\n        "c": [\n          1\n        ]\n      }\n    }\n  }\n]',
    ),
]


@pytest.mark.parametrize(("value", "expected"), INDENT_CASES)
def test_js_stringify_indent_matches_json_stringify(value: Any, expected: str) -> None:
    assert js_stringify(value, indent=2) == expected
