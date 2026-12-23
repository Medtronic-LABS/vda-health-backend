"""FhirNormalizerService: raw FHIR R4 payload -> RawHealthRecordBundle.

Ported from src/abdm/services/fhir-normalizer.service.ts. Payload values keep JS semantics (`||` truthiness, property
reads on arbitrary JSON values, `new Date(value)` that can yield an Invalid Date).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from app.core.jsjson import UNDEFINED, js_new_date
from app.core.jstext import js_str
from app.modules.clinical import clock
from app.modules.clinical.jsvalue import iterate, js_length, js_or, object_keys_length, prop, truthy
from app.modules.clinical.models import HealthRecordCategory, RawHealthRecord, RawHealthRecordBundle

logger = logging.getLogger("FhirNormalizerService")


def _reject_constant(name: str) -> Any:
    raise ValueError(f"Unexpected token {name} in JSON")


def js_json_parse(text: str) -> Any:
    """JSON.parse (no NaN/Infinity literals)."""
    return json.loads(text, parse_constant=_reject_constant)


class FhirNormalizerService:
    # ported from src/abdm/services/fhir-normalizer.service.ts
    def normalize_fhir_bundle(
        self, fhir_payload: Any, category: str, source_ref: Any = "ABDM-HIP"
    ) -> RawHealthRecordBundle:
        """normalizeFhirBundle(fhirPayload, category, sourceRef = 'ABDM-HIP')"""
        if source_ref is UNDEFINED:
            source_ref = "ABDM-HIP"
        fetched_at = clock.now()
        bundle_obj: Any = {}
        if isinstance(fhir_payload, str):
            try:
                bundle_obj = js_json_parse(fhir_payload)
            except ValueError:
                logger.warning(f"[FHIR_NORMALIZER] Failed to parse FHIR payload as JSON for category={category}")
                bundle_obj = {"rawText": fhir_payload}
        else:
            bundle_obj = fhir_payload

        records: list[RawHealthRecord] = []
        entries = js_or(prop(bundle_obj, "entry"), [])

        length = js_length(entries)
        if (
            isinstance(length, int | float)
            and not isinstance(length, bool)
            and length == 0
            and object_keys_length(bundle_obj) > 0
        ):
            # direct single resource payload
            records.append(self._normalize_single_resource(bundle_obj, category, source_ref, fetched_at))
        else:
            for entry in iterate(entries):
                resource = js_or(prop(entry, "resource"), entry)
                records.append(self._normalize_single_resource(resource, category, source_ref, fetched_at))

        return {"category": category, "records": records, "partialResult": False, "fetchedAt": fetched_at}

    @staticmethod
    def _date_or_now(value: Any) -> Any:
        return js_new_date(value) if truthy(value) else clock.now()

    def _normalize_single_resource(
        self, resource: Any, category: str, source_ref: Any, fetched_at: datetime
    ) -> RawHealthRecord:
        r = resource
        if category in (HealthRecordCategory.MEDICATION, HealthRecordCategory.PRESCRIPTION):
            return {
                "category": category,
                "sourceRef": source_ref,
                "fetchedAt": fetched_at,
                "payload": {
                    "medicationName": js_or(
                        self._extract_codeable_concept(prop(r, "medicationCodeableConcept")),
                        prop(r, "medicationName"),
                        "Prescribed Medication",
                    ),
                    "dosage": js_or(
                        self._extract_dosage(prop(r, "dosageInstruction")), prop(r, "dosage"), "As directed"
                    ),
                    "frequency": js_or(prop(r, "frequency"), "Daily"),
                    "instructions": js_or(prop(r, "instructions"), "Take with water"),
                    "status": js_or(prop(r, "status"), "active"),
                    "date": self._date_or_now(js_or(prop(r, "authoredOn"), prop(r, "date"))),
                },
            }
        if category in (HealthRecordCategory.LAB_REPORT, HealthRecordCategory.INVESTIGATION):
            return {
                "category": category,
                "sourceRef": source_ref,
                "fetchedAt": fetched_at,
                "payload": {
                    "testName": js_or(
                        self._extract_codeable_concept(prop(r, "code")), prop(r, "testName"), "Laboratory Test"
                    ),
                    "value": js_or(self._extract_quantity_value(prop(r, "valueQuantity")), prop(r, "value"), "Normal"),
                    "unit": js_or(self._extract_quantity_unit(prop(r, "valueQuantity")), prop(r, "unit"), ""),
                    "referenceRange": js_or(prop(r, "referenceRange"), "Standard Range"),
                    "interpretation": js_or(prop(r, "interpretation"), "normal"),
                    "observationDate": self._date_or_now(prop(r, "effectiveDateTime")),
                    "date": self._date_or_now(prop(r, "effectiveDateTime")),
                },
            }
        if category == HealthRecordCategory.DIAGNOSIS:
            return {
                "category": HealthRecordCategory.DIAGNOSIS.value,
                "sourceRef": source_ref,
                "fetchedAt": fetched_at,
                "payload": {
                    "conditionName": js_or(
                        self._extract_codeable_concept(prop(r, "code")), prop(r, "conditionName"), "Clinical Diagnosis"
                    ),
                    "severity": js_or(
                        self._extract_codeable_concept(prop(r, "severity")), prop(r, "severity"), "moderate"
                    ),
                    "onsetDate": self._date_or_now(prop(r, "onsetDateTime")),
                    "status": js_or(prop(r, "clinicalStatus"), "active"),
                    "date": self._date_or_now(prop(r, "onsetDateTime")),
                },
            }
        if category == HealthRecordCategory.ALLERGY:
            return {
                "category": HealthRecordCategory.ALLERGY.value,
                "sourceRef": source_ref,
                "fetchedAt": fetched_at,
                "payload": {
                    "allergen": js_or(
                        self._extract_codeable_concept(prop(r, "code")), prop(r, "allergen"), "Known Allergen"
                    ),
                    "reactionType": js_or(prop(r, "reactionType"), "Hypersensitivity"),
                    "severity": js_or(prop(r, "criticality"), "mild"),
                    "status": js_or(prop(r, "verificationStatus"), "active"),
                    "date": self._date_or_now(prop(r, "recordedDate")),
                },
            }
        return {"category": category, "sourceRef": source_ref, "fetchedAt": fetched_at, "payload": resource}

    @staticmethod
    def _extract_codeable_concept(val: Any) -> Any:
        if not truthy(val) or not isinstance(val, dict | list):
            return None
        if not isinstance(val, dict):
            return None  # arrays have no text/coding
        text = val.get("text", UNDEFINED)
        if truthy(text) and isinstance(text, str):
            return text
        coding = val.get("coding", UNDEFINED)
        if isinstance(coding, list) and len(coding) > 0:
            first = coding[0]
            return js_or(prop(first, "display"), prop(first, "code"), None)
        return None

    @staticmethod
    def _extract_dosage(dosages: Any) -> Any:
        if not isinstance(dosages, list) or len(dosages) == 0:
            return None
        text = prop(dosages[0], "text")
        return text if truthy(text) else None

    @staticmethod
    def _extract_quantity_value(val: Any) -> str | None:
        if not truthy(val) or not isinstance(val, dict):
            return None
        v = val.get("value", UNDEFINED)
        if isinstance(v, str) or (isinstance(v, int | float) and not isinstance(v, bool)):
            return js_str(v)
        return None

    @staticmethod
    def _extract_quantity_unit(val: Any) -> str | None:
        if not truthy(val) or not isinstance(val, dict):
            return None
        u = val.get("unit", UNDEFINED)
        return u if isinstance(u, str) else None
