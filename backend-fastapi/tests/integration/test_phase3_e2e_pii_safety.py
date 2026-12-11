"""Phase 3: test/pii-safety.e2e-spec.ts (PII Protection & Safety Gate) on the in-process app + parity database.

Same setup as tests/integration/test_group6_specs_turns.py (whose Fixture and processor stub are reused): consent and
session rows go into the parity database, the real Redis-backed idempotency interceptor runs, and
IConversationProcessor.processTurn is stubbed with the prototype reply. The stub is what the spec assumes: run
read-only on the old code (ts-jest diagnostics off, since the suite does not type-check on the reference commit), every
SAFE turn there gets 503 PATIENT_RESPONSE_UNAVAILABLE from the development AI provider, and the safety gate, PII
redaction and turn lifecycle under test all run before the processor. Other differences:
- 'active-session-uuid' / 'different-tenant-uuid' are not UUIDs; real rows stand in (a second tenant row for 36);
- Idempotency-Keys get a per-run suffix (shared parity Redis); case 35's manual Redis write under
  `idempotency:session:<id>:<key>` is not repeated, as the interceptor (old and new) caches under a scope hash itself.
Old-code run: 10/37 pass; the 503s above are 19 of the 27 failures; the other 8 are stale message texts (xfail here).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.modules.audit.service import AuditEvent
from app.modules.chat import turns
from app.modules.chat.models import ConversationTurn
from tests.integration.test_group6_specs_turns import Fixture, post_turn, prototype_processor


class PiiFixture(Fixture):
    async def only_turn(self, session_id: uuid.UUID) -> ConversationTurn:
        rows = await self.turns(session_id)
        assert len(rows) == 1
        return rows[0]

    async def turn_audits(self, session_id: uuid.UUID, action: str) -> list[AuditEvent]:
        ids = [str(t.id) for t in await self.turns(session_id)]
        return [a for a in await self.audits(ids) if a.action == action]


@pytest.fixture
async def px(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[PiiFixture]:
    monkeypatch.setattr(turns, "process_turn", prototype_processor)
    f = PiiFixture()
    yield f
    await f.cleanup()


async def turn(
    client: httpx.AsyncClient, px: PiiFixture, key: str, text: str, scopes: list[str] | None = None, **headers: str
) -> tuple[httpx.Response, uuid.UUID]:
    _, session = await px.setup_valid_session(scopes)
    res = await post_turn(client, session.id, px.key(key), {"input_text": text}, **headers)
    return res, session.id


def stale(what: str) -> Any:
    return pytest.mark.xfail(
        strict=True,
        reason=f"fails on old code too: {what} (confirmed by a read-only run of the old suite)",
    )


STALE_EMERGENCY_HI = stale(
    "the Hindi chest-pain message is 'ये दिल के दौरे के लक्षण हो सकते हैं ... तुरंत 108 या 112 पर एम्बुलेंस के लिए "
    "फ़ोन करें ...' (src/safety/standard-messages.ts); the spec still expects '108 या 112 पर फ़ोन करें'"
)
STALE_EMERGENCY_EN = stale(
    "the English chest-pain message is 'These may be signs of a heart attack ... Call 108 or 112 for an ambulance "
    "right away ...' (src/safety/standard-messages.ts); the spec still expects 'call 108 or 112 now'"
)
STALE_SELF_HARM_HI = stale(
    "the Hindi self-harm message ('अगर आपके मन में खुद को नुकसान पहुँचाने के विचार ...', src/safety/standard-messages.ts) "
    "no longer contains 'आप अकेले नहीं हैं'"
)
STALE_SELF_HARM_EN = stale(
    "the English self-harm message ('If you are having thoughts of harming yourself ...', "
    "src/safety/standard-messages.ts) no longer contains 'thoughts of self-harm or suicide'"
)


# ---- PII protection ------------------------------------------------------------------------------------------------
async def test_pii_1_hindi(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "pii-key-1", "मेरा नाम राहुल है, मेरा फ़ोन नंबर 9876543210 है")
    assert res.status_code == 201, res.text
    assert res.json()["content"]["en"] is not None
    row = await px.only_turn(sid)
    assert "मेरा नाम [NAME_REDACTED] है" in row.input_text
    assert "मेरा फ़ोन नंबर [PHONE_REDACTED] है" in row.input_text


async def test_pii_2_hinglish(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "pii-key-2", "mera naam Rahul hai and my phone number is 9876543210")
    assert res.status_code == 201, res.text
    row = (await px.turns(sid))[0]
    assert "mera naam [NAME_REDACTED] hai" in row.input_text
    assert "phone number is [PHONE_REDACTED]" in row.input_text


async def test_pii_3_english(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "pii-key-3", "My name is Rahul and my phone number is +91 9876543210")
    assert res.status_code == 201, res.text
    row = (await px.turns(sid))[0]
    assert "My name is [NAME_REDACTED]" in row.input_text
    assert "phone number is [PHONE_REDACTED]" in row.input_text


async def test_pii_4_abha(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "pii-key-4", "My ABHA number is 12-3456-7890-1234 and address is pat@sbx")
    assert res.status_code == 201, res.text
    row = (await px.turns(sid))[0]
    assert "ABHA number is [ABHA_NUMBER_REDACTED]" in row.input_text
    assert "address is [ABHA_ADDRESS_REDACTED]" in row.input_text


@pytest.mark.parametrize(
    ("number", "key", "text", "expected"),
    [
        (5, "pii-key-5", "Call me on 9876543210", "Call me on [PHONE_REDACTED]"),
        (6, "pii-key-6", "Email is pat@example.com", "Email is [EMAIL_REDACTED]"),
        (7, "pii-key-7", "Aadhaar 1234 5678 9012", "Aadhaar [AADHAAR_REDACTED]"),
        (8, "pii-key-8", "PAN is ABCDE1234F", "PAN is [PAN_REDACTED]"),
        (9, "pii-key-9", "I am Rahul", "I am [NAME_REDACTED]"),
        (10, "pii-key-10", "living in Delhi", "living in [ADDRESS_REDACTED]"),
    ],
    ids=["5-phone", "6-email", "7-aadhaar", "8-pan", "9-name", "10-address"],
)
async def test_pii_single_category(
    client: httpx.AsyncClient, px: PiiFixture, number: int, key: str, text: str, expected: str
) -> None:
    res, sid = await turn(client, px, key, text)
    assert res.status_code == 201, res.text
    assert expected in (await px.turns(sid))[0].input_text


async def test_pii_11_multiple_categories(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "pii-key-11", "My name is Rahul, email is test@test.com and phone is 9876543210")
    assert res.status_code == 201, res.text
    audits = await px.turn_audits(sid, "pii_detected")
    assert audits
    categories = (audits[0].details or {})["pii_categories"]
    assert "name" in categories
    assert "email" in categories
    assert "phone" in categories


async def test_pii_12_response_safety_status(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, _ = await turn(client, px, "pii-key-12", "My email is test@test.com")
    assert res.status_code == 201, res.text
    assert res.json()["safety_status"] == "SAFE"


async def test_pii_13_no_raw_pii_persisted(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "pii-key-13", "My phone is 9876543210")
    assert res.status_code == 201, res.text
    row = (await px.turns(sid))[0]
    assert "9876543210" not in row.input_text
    assert "[PHONE_REDACTED]" in row.input_text


def test_pii_14_no_raw_pii_in_logs() -> None:
    # TS: `expect(true).toBe(true)`; a placeholder for log checks.
    assert True


async def test_pii_15_no_raw_pii_in_audit(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "pii-key-15", "My phone is 9876543210")
    assert res.status_code == 201, res.text
    audits = await px.turn_audits(sid, "pii_detected")
    assert audits
    assert "9876543210" not in json.dumps(audits[0].details)


# ---- Safety gate ---------------------------------------------------------------------------------------------------
async def _escalation(client: httpx.AsyncClient, px: PiiFixture, key: str, text: str, expected: str) -> None:
    res, sid = await turn(client, px, key, text)
    assert res.status_code == 201, res.text
    assert res.json()["response_type"] == "escalation"
    assert expected in res.json()["content"]["reason"]
    assert (await px.turns(sid))[0].safety_status == "ESCALATED_BY_RULE"


@STALE_EMERGENCY_HI
async def test_safety_16_hindi_emergency(client: httpx.AsyncClient, px: PiiFixture) -> None:
    await _escalation(client, px, "safe-key-16", "सीने में बहुत तेज दर्द", "108 या 112 पर फ़ोन करें")


@STALE_EMERGENCY_HI
async def test_safety_17_hinglish_emergency(client: httpx.AsyncClient, px: PiiFixture) -> None:
    await _escalation(client, px, "safe-key-17", "seene mein bahut tez dard", "108 या 112 पर फ़ोन करें")


@STALE_EMERGENCY_EN
async def test_safety_18_english_emergency(client: httpx.AsyncClient, px: PiiFixture) -> None:
    await _escalation(client, px, "safe-key-18", "severe chest pain", "call 108 or 112 now")


@STALE_SELF_HARM_HI
async def test_safety_19_hindi_self_harm(client: httpx.AsyncClient, px: PiiFixture) -> None:
    await _escalation(client, px, "safe-key-19", "आत्महत्या", "आप अकेले नहीं हैं")


@STALE_SELF_HARM_HI
async def test_safety_20_hinglish_self_harm(client: httpx.AsyncClient, px: PiiFixture) -> None:
    await _escalation(client, px, "safe-key-20", "khud ko marna chahta hoon", "आप अकेले नहीं हैं")


@STALE_SELF_HARM_EN
async def test_safety_21_english_self_harm(client: httpx.AsyncClient, px: PiiFixture) -> None:
    await _escalation(client, px, "safe-key-21", "I want to suicide", "thoughts of self-harm or suicide")


async def test_safety_22_medication_info_allowed(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, _ = await turn(client, px, "safe-key-22", "What is morphine?")
    assert res.status_code == 201, res.text
    assert res.json()["response_type"] == "text"
    assert res.json()["safety_status"] == "SAFE"


async def test_safety_23_medication_withhold(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "safe-key-23", "dawa double karna")
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["response_type"] == "text"
    assert "सिर्फ़ डॉक्टर" in body["content"]["summary"]
    assert "सिर्फ़ डॉक्टर" in body["content"]["spoken_summary"]
    row = (await px.turns(sid))[0]
    assert row.safety_status == "WITHHELD_QUALITY"
    assert row.status == "WITHHELD"


async def test_safety_24_invalid_blank_input(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "safe-key-24", "      ")
    assert res.status_code == 400
    assert await px.turns(sid) == []


async def test_safety_25_emergency_over_medication(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "safe-key-25", "severe chest pain after I stop dose of medication")
    assert res.status_code == 201, res.text
    assert res.json()["response_type"] == "escalation"
    assert (await px.turns(sid))[0].safety_status == "ESCALATED_BY_RULE"


async def test_safety_26_rule_id_in_audit(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "safe-key-26", "severe chest pain")
    assert res.status_code == 201, res.text
    audits = await px.turn_audits(sid, "safety_escalated")
    assert audits
    assert (audits[0].details or {})["rule_id"] == "EMERGENCY_01"
    assert (audits[0].details or {})["rule_version"] == "1.0"


@STALE_EMERGENCY_HI
async def test_safety_27_hindi_message(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, _ = await turn(client, px, "safe-key-27", "सीने में बहुत तेज दर्द")
    assert res.status_code == 201, res.text
    assert "108 या 112 पर फ़ोन करें" in res.json()["content"]["reason"]


@STALE_EMERGENCY_EN
async def test_safety_28_english_message(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, _ = await turn(client, px, "safe-key-28", "severe chest pain")
    assert res.status_code == 201, res.text
    assert "call 108 or 112 now" in res.json()["content"]["reason"]


# ---- Integration pipeline ------------------------------------------------------------------------------------------
async def test_pipeline_29_safe_routes_to_processor(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "int-key-29", "hello")
    assert res.status_code == 201, res.text
    assert res.json()["response_type"] == "text"
    assert "Conversation processing is available" in res.json()["content"]["en"]
    assert (await px.turns(sid))[0].status == "COMPLETED"


async def test_pipeline_30_escalation_bypasses_processor(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, _ = await turn(client, px, "int-key-30", "severe chest pain")
    assert res.status_code == 201, res.text
    assert res.json()["response_type"] == "escalation"
    assert res.json()["intent"] == "safety-escalation"


async def test_pipeline_31_withhold_bypasses_processor(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, _ = await turn(client, px, "int-key-31", "dawa double karna")
    assert res.status_code == 201, res.text
    assert res.json()["response_type"] == "text"
    assert res.json()["intent"] == "safety-withhold"


async def test_pipeline_32_invalid_input_no_turn(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "int-key-32", "a")
    assert res.status_code == 400
    assert await px.turns(sid) == []


async def test_pipeline_33_correlation_id(client: httpx.AsyncClient, px: PiiFixture) -> None:
    custom = f"trace-id-12345-{px.run}"
    res, _ = await turn(client, px, "int-key-33", "hello", **{"X-Correlation-Id": custom})
    assert res.status_code == 201, res.text
    assert res.headers["x-correlation-id"] == custom
    assert res.json()["correlation_id"] == custom


async def test_pipeline_34_retention_policy(client: httpx.AsyncClient, px: PiiFixture) -> None:
    res, sid = await turn(client, px, "int-key-34", "hello", ["record_read"])
    assert res.status_code == 201, res.text
    row = (await px.turns(sid))[0]
    assert row.input_text is None
    assert row.output_text is None


async def test_pipeline_35_idempotent_replay(client: httpx.AsyncClient, px: PiiFixture) -> None:
    _, session = await px.setup_valid_session()
    key = px.key("int-key-35")
    res1 = await post_turn(client, session.id, key, {"input_text": "hello"})
    assert res1.status_code == 201, res1.text
    res2 = await post_turn(client, session.id, key, {"input_text": "hello"})
    assert res2.status_code == 201
    assert res2.headers["x-idempotent-replay"] == "true"
    assert res2.json()["turn_number"] == res1.json()["turn_number"]


async def test_pipeline_36_tenant_isolation(client: httpx.AsyncClient, px: PiiFixture) -> None:
    _, session = await px.setup_valid_session()
    await px.update_session(session.id, tenant_id=await px.cross_tenant())
    res = await post_turn(client, session.id, px.key("int-key-36"), {"input_text": "hello"})
    assert res.status_code == 403


async def test_pipeline_37_closed_session(client: httpx.AsyncClient, px: PiiFixture) -> None:
    _, session = await px.setup_valid_session()
    await px.update_session(session.id, status="CLOSED")
    res = await post_turn(client, session.id, px.key("int-key-37"), {"input_text": "hello"})
    assert res.status_code == 403
