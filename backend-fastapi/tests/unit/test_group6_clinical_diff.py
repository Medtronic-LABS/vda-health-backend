"""Group 6: the clinical-context stack against the OLD backend's compiled classes (differential test).

Fixture: tests/fixtures/clinical_context_old_backend.json, written by a Node script that ran
ClinicalContextService + DevelopmentHealthRecordService / AbdmHealthRecordService (unconfigured) / a FHIR-normalizer
provider, ClinicalAiContextBuilder and FhirNormalizerService from Backend/dist with the clock frozen and stubbed
repositories: every synthetic patient in vda_parity, hand-made edge profiles, FHIR file patients loaded by the old
FilePatientDataProvider, every intent x record-category set, Hindi/English. Here the Python port runs on the same
inputs with the same stubs and must produce JSON-identical output (and throw where the old code threw).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.core.errors import HttpError, forbidden
from app.core.jsjson import INVALID_DATE, UNDEFINED, js_parse_date, js_stringify
from app.modules.clinical import clock
from app.modules.clinical.ai_context import build_minimized_context, format_prompt_context
from app.modules.clinical.fhir_normalizer import FhirNormalizerService
from app.modules.clinical.health_records import AbdmHealthRecordService, DevelopmentHealthRecordService
from app.modules.clinical.service import ClinicalContextService

DATA: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "clinical_context_old_backend.json").read_text("utf-8")
)
FIXED = js_parse_date(DATA["fixedNow"])
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
ERROR = "__error__"


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "now", lambda: FIXED)


def j(value: Any) -> Any:
    return {"$undefined": True} if value is UNDEFINED else json.loads(js_stringify(value))


def err(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, HttpError):
        return {ERROR: True, "message": exc.message, "status": exc.status}
    return {ERROR: True, "message": None, "status": None}


def same(got: Any, expected: Any) -> bool:
    """Equal JSON, or both errors (HTTP errors must also agree on status and message)."""
    if isinstance(expected, dict) and ERROR in expected:
        if not (isinstance(got, dict) and ERROR in got):
            return False
        if expected.get("status") is not None:
            return bool(got["status"] == expected["status"] and got["message"] == expected["message"])
        return True
    return bool(got == expected)


# ---- stubs (mirror the Node script) ----------------------------------------------------------------------


async def _session_lookup(session_id: str, tenant_id: str, external_id: str) -> Any:
    if not UUID.match(session_id) or not UUID.match(tenant_id):
        raise ValueError("invalid input syntax for type uuid")
    for s in DATA["sessions"]:
        if s["id"] == session_id and s["tenantId"] == tenant_id and s["externalId"] == external_id:
            return SimpleNamespace(subject_abha_ref=s["subjectAbhaRef"])
    return None


async def _patients(tenant_id: str, ref: str) -> dict[str, Any] | None:
    if ref == DATA["throwingRef"]:
        raise ValueError('invalid input syntax for type uuid: "not-a-uuid"')
    found: dict[str, Any] | None = DATA["records"].get(ref)
    return found


class _Audit:
    def __init__(self) -> None:
        self.log: list[Any] = []

    def hash_subject(self, subject: str) -> tuple[str, str]:
        return hmac.new(b"dev-hmac-secret-key-123", subject.encode(), hashlib.sha256).hexdigest(), "v1"

    async def log_event(self, **kw: Any) -> None:
        self.log.append(
            j(
                {
                    "tenantId": kw["tenant_id"],
                    "subjectAbhaRef": kw["subject_abha_ref"],
                    "actingPrincipal": kw["acting_principal"],
                    "correlationId": kw["correlation_id"],
                    "action": kw["action"],
                    "entityName": kw["entity_name"],
                    "entityId": kw["entity_id"],
                    "details": kw["details"],
                }
            )
        )


async def _consent(consent_id: str, tenant_id: str, subject: str, scopes: list[str]) -> Any:
    if consent_id == "consent-missing":
        raise forbidden("CONSENT_MISSING")
    return SimpleNamespace(consent_version="v2.0" if consent_id == "consent-v2" else "v1.0")


NORMALIZER = FhirNormalizerService()


class _Throwing:
    async def fetch_records(self, request: Any) -> Any:
        raise RuntimeError("boom")


class _Fhir:
    async def fetch_records(self, request: Any) -> Any:
        bundles, unavailable, codes = [], [], []
        samples = DATA["fhirSamples"]
        for i, cat in enumerate(request["categories"]):
            if cat == "ALLERGY" and request["subjectContext"]["correlationId"].endswith("-u"):
                unavailable.append(cat)
                codes.append("X")
                continue
            b = NORMALIZER.normalize_fhir_bundle(
                samples.get(cat, samples["OTHER"]), cat, "HIP-B" if i % 2 else UNDEFINED
            )
            if i % 2:
                b["partialResult"] = True
            bundles.append(b)
        return {"bundles": bundles, "unavailableCategories": unavailable, "providerErrorCodes": codes}


def _provider(name: str) -> Any:
    if name == "dev":
        return DevelopmentHealthRecordService(_patients, _session_lookup)
    if name == "devNoDeps":
        return DevelopmentHealthRecordService()
    if name == "abdmUnconfigured":
        cfg = SimpleNamespace(abdm_base_url=None, abdm_client_id="c", abdm_client_secret="s", abdm_hiu_id="h")
        return AbdmHealthRecordService(cast(Any, cfg))
    if name == "throwing":
        return _Throwing()
    return _Fhir()


class _Recording:
    def __init__(self, inner: Any) -> None:
        self.inner, self.calls = inner, cast(list[dict[str, Any]], [])

    async def fetch_records(self, request: Any) -> Any:
        call: dict[str, Any] = {"request": j(request)}
        self.calls.append(call)
        try:
            result = await self.inner.fetch_records(request)
        except Exception as exc:
            call["error"] = err(exc)
            raise
        call["result"] = j(result)
        return result


def _try(fn: Any) -> Any:
    try:
        return j(fn())
    except Exception as exc:
        return err(exc)


# ---- tests --------------------------------------------------------------------------------------------------


def _case_id(e: dict[str, Any]) -> str:
    c = e["case"]
    return f"{c['provider']}:{c['subject']}:{c['intent']}:{','.join(c['cats']) if c['cats'] is not None else '-'}"


@pytest.mark.parametrize("e", DATA["contextCases"], ids=_case_id)
async def test_build_context_matches_old_backend(e: dict[str, Any]) -> None:
    c = e["case"]
    audit = _Audit()
    provider = _Recording(_provider(c["provider"]))
    svc = ClinicalContextService(_consent, audit, provider)
    req: dict[str, Any] = {
        "sessionId": c["session"],
        "tenantId": c["tenant"],
        "subjectAbhaRef": c["subject"],
        "vdaConsentArtifactId": c["consent"],
        "intent": c["intent"],
        "correlationId": c["correlation"],
    }
    if c["cats"] is not None:
        req["requiredRecordCategories"] = c["cats"]
    if c.get("abdmRef"):
        req["abdmConsentArtefactRef"] = c["abdmRef"]
    ctx: Any = None
    try:
        ctx = await svc.build_context(cast(Any, req))
        got_ctx = j(ctx)
    except Exception as exc:
        got_ctx = err(exc)
    assert same(got_ctx, e["context"])
    assert len(provider.calls) == len(e["calls"])
    for got_call, exp_call in zip(provider.calls, e["calls"], strict=True):
        assert got_call["request"] == exp_call["request"]
        if "error" in exp_call:
            assert "error" in got_call and same(got_call["error"], exp_call["error"])
        else:
            assert got_call["result"] == exp_call["result"]
    assert audit.log == e["audits"]

    lang, knowledge = c["lang"], c.get("knowledge", UNDEFINED)
    assert same(_try(lambda: build_minimized_context(ctx, lang)), e["minimized"])
    assert same(_try(lambda: format_prompt_context(build_minimized_context(ctx, lang), knowledge)), e["prompt"])
    if ctx is not None:
        orch = {
            "sessionId": c["session"],
            "subjectRef": c["subject"],
            "intent": c["intent"],
            "medications": ctx.get("medications", UNDEFINED),
            "labResults": ctx.get("labResults", UNDEFINED),
            "diagnoses": ctx.get("diagnoses", UNDEFINED),
            "allergies": ctx.get("allergies", UNDEFINED),
            "carePlans": ctx.get("carePlans", UNDEFINED),
            "unavailableCategories": ctx["unavailableCategories"] or [],
            "partialResult": ctx["partialResult"] or False,
            "retrievalTimestamp": ctx["retrievalTimestamp"],
            "consentVersion": ctx["consentVersion"] or "v1.0",
        }
        assert same(
            _try(lambda: format_prompt_context(build_minimized_context(orch), knowledge)), e["orchestratorPrompt"]
        )


@pytest.mark.parametrize(
    "e", DATA["normalizerCases"], ids=lambda e: f"p{e['payload']}:{e['category']}:{e['sourceRef']}"
)
def test_fhir_normalizer_matches_old_backend(e: dict[str, Any]) -> None:
    payload = DATA["fhirPayloads"][e["payload"]]
    src = UNDEFINED if e["sourceRef"] is None else e["sourceRef"]
    got = _try(lambda: NORMALIZER.normalize_fhir_bundle(payload, e["category"], src))
    assert same(got, e["result"])


def _revive(v: Any) -> Any:
    if isinstance(v, list):
        return [_revive(x) for x in v]
    if isinstance(v, dict):
        if "$date" in v:
            return js_parse_date(v["$date"])
        if "$invalidDate" in v:
            return INVALID_DATE
        return {k: _revive(x) for k, x in v.items()}
    return v


@pytest.mark.parametrize(
    "e", DATA["builderCases"], ids=lambda e: f"c{e['context']}:{e['lang']}:{e['knowledge'] is not None}"
)
def test_ai_context_builder_matches_old_backend(e: dict[str, Any]) -> None:
    ctx = _revive(DATA["builderContexts"][e["context"]])
    lang = UNDEFINED if e["lang"] is None else e["lang"]
    knowledge = UNDEFINED if e["knowledge"] is None else e["knowledge"]
    assert same(_try(lambda: build_minimized_context(ctx, lang)), e["minimized"])
    assert same(_try(lambda: format_prompt_context(build_minimized_context(ctx, lang), knowledge)), e["prompt"])
