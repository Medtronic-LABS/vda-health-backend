"""Phase 3: test/abdm-hiu-flow.e2e-spec.ts (ABDM HIU Callbacks & Data Flow) on the in-process app.

The TS suite boots AbdmModule alone (no global prefix) with ConfigurationService replaced by a fully configured ABDM
sandbox config. Here the same settings are patched in, and the routes carry the /api/v1 prefix the running old app
serves them under (/api/v1/api/v3/hiu/..., see app/modules/abdm/router.py).
Case 5: with ABDM configured, the old service acknowledges the push to the HIE-CM gateway (notifyDataTransferStatus);
its gateway session request fails and is only logged. Here the gateway is an httpx.MockTransport that answers 503 (no
network); the spec's assertions (202 ACCEPTED) do not depend on the gateway.
Old-code run: as shipped, 5/5 fail on harness bugs (AbdmModule's imports need repositories and a DataSource that the
spec does not provide). With the TypeORM mock of clinical-context.e2e-spec.ts copied in, a global mock DataSource and
the gateway auth service stubbed offline (so no network call), in an out-of-repo copy: 5/5 pass.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any, cast

import httpx
import pytest

from app.core.config import Settings

PREFIX = "/api/v1/api/v3/hiu"


@pytest.fixture(autouse=True)
def abdm_configured(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    values = {
        "abdm_enabled": True,
        "abdm_base_url": "https://dev.abdm.gov.in",
        "abdm_client_id": "client-123",
        "abdm_client_secret": "secret-456",
        "abdm_hiu_id": "hiu-789",
        "abdm_x_cm_id": "sbx",
        "abdm_callback_url": "http://localhost:3000",
    }
    for name, value in values.items():
        monkeypatch.setattr(Settings, name, property(lambda self, v=value: v))


async def test_abdm_1_consent_init_callback(client: httpx.AsyncClient) -> None:
    res = await client.post(
        f"{PREFIX}/consent/request/on-init",
        headers={"request-id": "req-uuid-001"},
        json={"consentRequest": {"id": "consent-req-123"}, "error": None},
    )
    assert res.status_code == 202
    assert res.json()["status"] == "ACCEPTED"


async def test_abdm_2_consent_notify_callback(client: httpx.AsyncClient) -> None:
    res = await client.post(
        f"{PREFIX}/consent/request/notify",
        headers={"request-id": "req-uuid-002"},
        json={
            "notification": {
                "consentRequestId": "consent-req-123",
                "status": "GRANTED",
                "consentArtefacts": [{"id": "consent-art-456"}],
            }
        },
    )
    assert res.status_code == 202
    assert res.json()["status"] == "ACCEPTED"


async def test_abdm_3_consent_on_fetch_callback(client: httpx.AsyncClient) -> None:
    res = await client.post(
        f"{PREFIX}/consent/on-fetch",
        headers={"request-id": "req-uuid-003"},
        json={"consent": {"status": "GRANTED", "consentDetail": {"id": "consent-art-456"}}},
    )
    assert res.status_code == 202
    assert res.json()["status"] == "ACCEPTED"


async def test_abdm_4_health_info_on_request_callback(client: httpx.AsyncClient) -> None:
    res = await client.post(
        f"{PREFIX}/health-information/on-request",
        headers={"request-id": "req-uuid-004"},
        json={"hiRequest": {"transactionId": "txn-uuid-789", "sessionStatus": "REQUESTED"}},
    )
    assert res.status_code == 202
    assert res.json()["status"] == "ACCEPTED"


async def test_abdm_5_data_push_notification(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.clinical import abdm_gateway

    gateway_calls: list[str] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        gateway_calls.append(str(request.url))
        return httpx.Response(503, text="gateway down")

    mock = httpx.AsyncClient(transport=httpx.MockTransport(gateway))
    monkeypatch.setattr(abdm_gateway, "http_client", lambda: mock)
    raw_fhir = json.dumps(
        {
            "resourceType": "Bundle",
            "entry": [
                {
                    "resource": {
                        "resourceType": "MedicationRequest",
                        "medicationCodeableConcept": {"text": "Amlodipine 5mg"},
                        "dosageInstruction": [{"text": "Once daily"}],
                        "status": "active",
                    }
                }
            ],
        },
        separators=(",", ":"),
    )
    encrypted = base64.b64encode(raw_fhir.encode()).decode()
    with caplog.at_level(logging.INFO):
        res = await client.post(
            f"{PREFIX}/data/notification",
            headers={"request-id": "req-uuid-005"},
            json={
                "transactionId": "txn-uuid-789",
                "pageNumber": 1,
                "pageCount": 1,
                "entries": [{"content": encrypted, "media": "application/fhir+json", "careContextReference": "CC-001"}],
            },
        )
    assert res.status_code == 202
    assert res.json()["status"] == "ACCEPTED"
    # The push was processed (not skipped): the service logged it, and the gateway acknowledgement failed softly.
    messages = [r.getMessage() for r in caplog.records]
    assert any("[HIU_DATA_PUSH]" in m and "entriesCount=1" in m for m in messages)
    assert any("[ABDM_NOTIFY]" in m and "status=503: gateway down" in m for m in messages)
    assert gateway_calls == ["https://dev.abdm.gov.in/api/hiecm/gateway/v3/sessions"]


async def test_abdm_data_push_for_a_requested_transaction_is_decrypted(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not a Jest case: the callback route reaches the same AbdmHealthRecordService that requested the data, so an
    HIP push for that transaction is decrypted, normalised and acknowledged (old controller -> service singleton)."""
    from app.modules.clinical import abdm_gateway
    from app.modules.clinical.health_records import abdm_health_record_service
    from tests.unit.test_group7_abdm_gateway_http import _sender, hip_encrypt

    calls: list[tuple[str, dict[str, object]]] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, json.loads(request.content)))
        if request.url.path.endswith("/sessions"):
            return httpx.Response(200, json={"accessToken": "tok", "expiresIn": 600})
        return httpx.Response(202)

    mock = httpx.AsyncClient(transport=httpx.MockTransport(gateway))
    monkeypatch.setattr(abdm_gateway, "http_client", lambda: mock)
    service = abdm_health_record_service()
    result = await service.fetch_records(
        {
            "subjectContext": {
                "sessionId": "s",
                "tenantId": "t",
                "subjectAbhaRef": "a",
                "vdaConsentArtifactId": "v",
                "abdmConsentArtefactRef": "consent-1",
            },
            "categories": ["MEDICATION"],
        }
    )
    assert result == {"bundles": [], "unavailableCategories": [], "providerErrorCodes": []}
    transaction_id = next(iter(service.active_transactions))
    sender = _sender()
    fhir = {"resourceType": "MedicationRequest", "medicationCodeableConcept": {"text": "Amlodipine 5mg"}}
    res = await client.post(
        f"{PREFIX}/data/notification",
        headers={"request-id": "req-9"},
        json={
            "transactionId": transaction_id,
            "pageNumber": 1,
            "pageCount": 1,
            "entries": [{"content": hip_encrypt(fhir, service.active_transactions[transaction_id], sender)}],
            "keyMaterial": {"dhPublicKey": {"keyValue": sender[1]}, "nonce": sender[2]},
        },
    )
    assert (res.status_code, res.json()) == (202, {"status": "ACCEPTED", "requestId": "req-9"})
    state = service.get_transaction_state(transaction_id)
    assert state and state["completed"] is True
    assert state["bundles"][0]["records"][0]["payload"]["medicationName"] == "Amlodipine 5mg"
    assert calls[-1][0] == "/api/hiecm/data-flow/v3/health-information/notify"
    notification = cast(dict[str, Any], calls[-1][1]["notification"])
    assert (notification["consentId"], notification["transactionId"]) == ("consent-1", transaction_id)


async def test_abdm_data_push_with_a_null_entry_is_a_500(client: httpx.AsyncClient) -> None:
    """Not a Jest case: `entry.content` on null throws in the old service; the global filter answers 500."""
    res = await client.post(f"{PREFIX}/data/notification", json={"transactionId": "t", "entries": [None]})
    assert res.status_code == 500
