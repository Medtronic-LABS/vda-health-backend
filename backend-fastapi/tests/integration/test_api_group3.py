"""In-process API tests for Phase 2 group 3 (medications, push devices) on the parity database (fixtures loaded)."""

from __future__ import annotations

import secrets
import string
import uuid
from datetime import date

import httpx
from sqlalchemy import delete, select, text

from app.core.db import sessionmaker
from app.modules.medications.models import Medication
from app.modules.notifications.models import MobilePushDevice, PrescriptionPushDelivery
from app.modules.notifications.service import push_notifications

ADMIN = {"Authorization": "Bearer dev-token:admin"}
P = "11111111-0000-0000-0000-000000000001"
BASE = f"/api/v1/dev/demo/patients/{P}/medications"
TENANT = uuid.UUID("00000000-0000-0000-0000-000000000000")


async def _new_med(name: str, status: str, verification: str) -> str:
    async with sessionmaker()() as db:
        med = Medication(
            tenant_id=TENANT,
            patient_ref="synthetic:parity-patient-001",
            source_prescription_id="it-rx",
            name=name,
            normalized_name=name.lower(),
            strength="10 mg",
            status=status,
            verification_status=verification,
            source_type="PRESCRIPTION",
            source_reference="it-rx",
        )
        db.add(med)
        await db.commit()
        return str(med.id)


async def test_confirm_replaces_active_medication_with_same_name(client: httpx.AsyncClient) -> None:
    name = f"ItDrug{secrets.token_hex(3)}"
    old = await _new_med(name, "ACTIVE", "CONFIRMED")
    new = await _new_med(name, "INACTIVE", "VALIDATION_REQUIRED")
    r = await client.post(f"{BASE}/{new}/confirm", headers=ADMIN)
    assert r.status_code == 201 and r.json()["status"] == "ACTIVE" and r.json()["verificationStatus"] == "CONFIRMED"
    async with sessionmaker()() as db:
        prior = (await db.execute(select(Medication).where(Medication.id == uuid.UUID(old)))).scalar_one()
        assert prior.status == "INACTIVE"


async def test_confirm_rejects_bad_transitions(client: httpx.AsyncClient) -> None:
    rejected = await _new_med("ItRejected", "REJECTED", "REJECTED")
    extracted = await _new_med("ItExtracted", "INACTIVE", "EXTRACTED")
    r1 = await client.post(f"{BASE}/{rejected}/confirm", headers=ADMIN)
    r2 = await client.post(f"{BASE}/{extracted}/confirm", headers=ADMIN)
    assert r1.status_code == 400
    assert r1.json()["error"]["detail"]["message"] == "REJECTED_MEDICATION_REQUIRES_NEW_EXPLICIT_CONFIRMATION_FLOW"
    assert r2.json()["error"]["detail"]["message"] == "INVALID_MEDICATION_CONFIRMATION_TRANSITION"
    r3 = await client.post(f"{BASE}/{uuid.uuid4()}/confirm", headers=ADMIN)
    assert r3.status_code == 404 and r3.json()["error"]["code"] == "MEDICATION_NOT_FOUND"


async def test_adherence_and_cooldown(client: httpx.AsyncClient) -> None:
    med = await _new_med(f"ItAdh{secrets.token_hex(3)}", "ACTIVE", "CONFIRMED")
    today = date.today().isoformat()
    elig = f"{BASE}/{med}/adherence/prompt-eligibility/{today}/evening"
    assert (await client.get(elig, headers=ADMIN)).json()["eligible"] is True
    r = await client.post(
        f"{BASE}/{med}/adherence",
        headers=ADMIN,
        json={"scheduledDate": today, "scheduleSlot": "evening", "status": "TAKEN", "notes": ""},
    )
    body = r.json()
    assert r.status_code == 201
    assert list(body) == [
        "tenantId",
        "medicationId",
        "patientRef",
        "scheduledDate",
        "scheduleSlot",
        "status",
        "confirmedAt",
        "source",
        "notes",
        "id",
        "createdAt",
    ]
    assert body["notes"] is None and body["source"] == "PATIENT"
    assert (await client.get(elig, headers=ADMIN)).json()["eligible"] is False
    events = (await client.get(f"{BASE}/adherence/events", headers=ADMIN)).json()
    assert events[0]["id"] == body["id"]


async def _mobile(client: httpx.AsyncClient) -> tuple[dict[str, str], str]:
    phone = "93" + "".join(secrets.choice(string.digits) for _ in range(8))
    r = await client.post(
        "/api/v1/auth/signup",
        json={
            "fullName": "Group Three",
            "phone": phone,
            "pin": "1234",
            "age": 33,
            "gender": "male",
            "state": "Haryana",
            "district": "Faridabad",
        },
    )
    return {"Authorization": f"Bearer {r.json()['token']}"}, r.json()["user"]["id"]


async def test_push_unconfigured_is_a_no_op(client: httpx.AsyncClient) -> None:
    headers, _ = await _mobile(client)
    assert push_notifications.firebase_app is None
    r = await client.post("/api/v1/mobile/push/devices", headers=headers, json={"token": 5})
    assert r.status_code == 201 and r.json() == {"registered": True}
    staff = await client.post("/api/v1/mobile/push/devices", headers=ADMIN, json={"token": "x"})
    assert staff.status_code == 401
    assert staff.json()["error"]["detail"]["message"] == "Mobile authentication is required."


async def test_push_configured_register_flush_and_unregister(client: httpx.AsyncClient) -> None:
    headers, user_id = await _mobile(client)
    token = f"it-token-{secrets.token_hex(12)}"
    sent: list[dict[str, object]] = []

    async def fake_send(message: dict[str, object]) -> None:
        sent.append(message)

    push_notifications.firebase_app, push_notifications.send = object(), fake_send
    try:
        bad = await client.post("/api/v1/mobile/push/devices", headers=headers, json={})
        assert bad.status_code == 400 and bad.json()["error"]["detail"]["message"] == "INVALID_PUSH_TOKEN"
        for _ in range(2):  # the second call upserts the same token hash
            r = await client.post("/api/v1/mobile/push/devices", headers=headers, json={"token": f" {token} "})
            assert r.status_code == 201
        async with sessionmaker()() as db:
            devices = list(
                (await db.execute(select(MobilePushDevice).where(MobilePushDevice.user_id == uuid.UUID(user_id))))
                .scalars()
                .all()
            )
            assert [d.token for d in devices] == [token]
            # prescriptionId has a foreign key to prescriptions: create one for this test.
            rx = (
                await db.execute(
                    text(
                        'INSERT INTO prescriptions ("tenantId", "patientRef", "prescriptionId", "sourceDocumentId",'
                        " filename, checksum, \"extractedText\") VALUES (:t, :p, 'it-rx', 'it-doc', 'it.jpg',"
                        " 'it', '') RETURNING id"
                    ),
                    {"t": TENANT, "p": f"mobile-user:{user_id}"},
                )
            ).scalar_one()
            delivery = PrescriptionPushDelivery(
                tenant_id=TENANT,
                user_id=uuid.UUID(user_id),
                prescription_id=rx,
                status="VERIFIED",
                device_id=devices[0].id,
            )
            db.add(delivery)
            await db.commit()
            delivery_id = delivery.id
        await push_notifications.flush()
        assert any(m["token"] == token and m["data"]["eventId"] == str(delivery_id) for m in sent)  # type: ignore[index]
        async with sessionmaker()() as db:
            row = (
                await db.execute(select(PrescriptionPushDelivery).where(PrescriptionPushDelivery.id == delivery_id))
            ).scalar_one()
            assert row.delivered_at is not None and row.attempts == 1
        r = await client.delete("/api/v1/mobile/push/devices", headers=headers)
        assert r.json() == {"unregistered": True}
        async with sessionmaker()() as db:
            device = (
                await db.execute(select(MobilePushDevice).where(MobilePushDevice.user_id == uuid.UUID(user_id)))
            ).scalar_one()
            assert device.disabled_at is not None
            await db.execute(delete(PrescriptionPushDelivery).where(PrescriptionPushDelivery.id == delivery_id))
            await db.execute(text("DELETE FROM prescriptions WHERE id = :id"), {"id": rx})
            await db.commit()
    finally:
        push_notifications.firebase_app, push_notifications.send = None, push_notifications._fcm_send
