"""Phase 2 group 3 unit tests.

Ported from src/notifications/push-notifications.service.spec.ts (PushNotificationsService patient scoping).
The medication service has no Jest spec; its behaviour is pinned by parity and tests/integration/test_api_group3.py.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.errors import HttpError
from app.modules.medications.service import _pg_param
from app.modules.notifications.service import PushNotificationsService, _token_gone


class FakeStore:
    """The repositories the Jest spec mocks: devices.upsert/update, manager device find, delivery save."""

    def __init__(self) -> None:
        self.upserts: list[dict[str, Any]] = []
        self.disabled: list[tuple[str, str]] = []
        self.device_lookups = 0
        self.saved: list[list[Any]] = []

    async def upsert_device(self, values: dict[str, Any]) -> None:
        self.upserts.append(values)

    async def disable_all(self, tenant_id: str, user_id: str) -> None:
        self.disabled.append((tenant_id, user_id))

    async def active_devices(self, tenant_id: str, user_id: str) -> list[Any]:
        self.device_lookups += 1
        return [SimpleNamespace(id="device-a", tenant_id="tenant-a", user_id="patient-a")]

    async def add_deliveries(self, rows: list[Any]) -> None:
        self.saved.append(rows)


def make(configured: bool = True) -> tuple[PushNotificationsService, FakeStore]:
    service = PushNotificationsService()
    if configured:
        service.firebase_app = object()
    return service, FakeStore()


RECORD = SimpleNamespace(
    id="prescription-a", tenant_id="tenant-a", patient_ref="mobile-user:patient-a", verification_status="VERIFIED"
)


async def test_binds_token_to_tenant_and_patient_with_atomic_upsert() -> None:
    service, store = make()
    await service.register(store, "tenant-a", "patient-a", "example:android-token-with-length")  # type: ignore[arg-type]
    [values] = store.upserts
    assert values["tenant_id"] == "tenant-a" and values["user_id"] == "patient-a"
    assert values["token"] == "example:android-token-with-length"
    assert re.fullmatch(r"[a-f0-9]{64}", values["token_hash"])
    assert values["disabled_at"] is None


async def test_queues_only_mobile_patient_decisions_for_bound_devices() -> None:
    service, store = make()
    await service.enqueue_prescription_decision(store, RECORD)  # type: ignore[arg-type]
    assert store.device_lookups == 1
    [[row]] = store.saved
    assert (row.tenant_id, row.user_id, row.prescription_id, row.device_id, row.status) == (
        "tenant-a",
        "patient-a",
        "prescription-a",
        "device-a",
        "VERIFIED",
    )
    store.saved.clear()
    synthetic = SimpleNamespace(**{**vars(RECORD), "patient_ref": "synthetic:patient-a"})
    await service.enqueue_prescription_decision(store, synthetic)  # type: ignore[arg-type]
    assert store.saved == []


async def test_no_push_table_access_when_firebase_unconfigured() -> None:
    service, store = make(configured=False)
    await service.register(store, "tenant-a", "patient-a", "example:android-token-with-length")  # type: ignore[arg-type]
    await service.unregister_all(store, "tenant-a", "patient-a")  # type: ignore[arg-type]
    await service.enqueue_prescription_decision(store, RECORD)  # type: ignore[arg-type]
    service.wake()
    assert store.upserts == [] and store.disabled == [] and store.device_lookups == 0 and store.saved == []


# ---- beyond the Jest spec: rules read from the old code --------------------------------------------------


@pytest.mark.parametrize("token", ["short", "x" * 4097, "has a space in the middle of it", ""])
async def test_rejects_invalid_tokens_when_configured(token: str) -> None:
    service, store = make()
    with pytest.raises(HttpError) as err:
        await service.register(store, "tenant-a", "patient-a", token)  # type: ignore[arg-type]
    assert err.value.status == 400 and store.upserts == []


async def test_token_is_trimmed_before_hashing() -> None:
    service, store = make()
    await service.register(store, "t", "u", "  example:android-token-with-length  ")  # type: ignore[arg-type]
    assert store.upserts[0]["token"] == "example:android-token-with-length"


@pytest.mark.parametrize("status", ["UNVERIFIED", "PENDING"])
async def test_non_decision_statuses_are_not_queued(status: str) -> None:
    service, store = make()
    record = SimpleNamespace(**{**vars(RECORD), "verification_status": status})
    await service.enqueue_prescription_decision(store, record)  # type: ignore[arg-type]
    assert store.device_lookups == 0


def test_token_gone_codes() -> None:
    assert _token_gone(SimpleNamespace(code="messaging/registration-token-not-registered"))  # type: ignore[arg-type]
    assert _token_gone(SimpleNamespace(code="messaging/invalid-registration-token"))  # type: ignore[arg-type]
    assert not _token_gone(RuntimeError("network"))


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), ("a", "a"), (True, "true"), (5, "5"), (5.0, "5"), (1.5, "1.5"), ({"a": 1}, '{"a":1}')],
)
def test_pg_param_matches_node_postgres(value: Any, expected: str | None) -> None:
    assert _pg_param(value) == expected
