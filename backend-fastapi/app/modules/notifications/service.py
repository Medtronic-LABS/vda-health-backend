"""Push notifications (FCM). Ported from src/notifications/push-notifications.service.ts.

When FCM is unconfigured (FIREBASE_PROJECT_ID or GOOGLE_APPLICATION_CREDENTIALS missing, or the credential file
absent) every method is a no-op and the push tables are never touched; the app still serves in-app notices.
When configured, a 30-second flush loop (the old setInterval) runs as a lifespan task.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import sessionmaker
from app.core.errors import bad_request
from app.modules.auth.models import MobileUser
from app.modules.notifications.models import MobilePushDevice, PrescriptionPushDelivery

logger = logging.getLogger("PushNotificationsService")

FLUSH_INTERVAL_SECONDS = 30
DECISION_STATUSES = ("VERIFIED", "REJECTED", "NEEDS_RESUBMISSION")


class PushStore:
    """Data access. Tests pass a fake (the old Jest spec mocks the same repositories)."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def upsert_device(self, values: dict[str, Any]) -> None:
        # repository.upsert(values, ['tokenHash']): ON CONFLICT ("tokenHash") DO UPDATE every supplied column.
        cols = MobilePushDevice.__mapper__.columns
        stmt = pg_insert(MobilePushDevice).values(**values)
        update_set: dict[Any, Any] = {cols[k]: stmt.excluded[cols[k].key] for k in values if k != "token_hash"}
        update_set[cols["updated_at"]] = func.now()
        stmt = stmt.on_conflict_do_update(index_elements=[cols["token_hash"]], set_=update_set)
        await self.db.execute(stmt)
        await self.db.commit()

    async def disable_all(self, tenant_id: str, user_id: str) -> None:
        await self.db.execute(
            update(MobilePushDevice)
            .where(
                MobilePushDevice.tenant_id == uuid.UUID(tenant_id),
                MobilePushDevice.user_id == uuid.UUID(user_id),
                MobilePushDevice.disabled_at.is_(None),
            )
            .values(disabled_at=datetime.now(UTC), updated_at=func.now())
        )
        await self.db.commit()

    async def active_devices(self, tenant_id: str, user_id: str) -> list[MobilePushDevice]:
        q = select(MobilePushDevice).where(
            MobilePushDevice.tenant_id == uuid.UUID(tenant_id),
            MobilePushDevice.user_id == uuid.UUID(user_id),
            MobilePushDevice.disabled_at.is_(None),
        )
        return list((await self.db.execute(q)).scalars())

    async def add_deliveries(self, rows: list[PrescriptionPushDelivery]) -> None:
        """Runs inside the caller's prescription-decision transaction; the caller commits."""
        self.db.add_all(rows)
        await self.db.flush()


class PushNotificationsService:
    def __init__(self) -> None:
        self.firebase_app: Any = None
        self.flushing = False
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self.send: Callable[[dict[str, Any]], Awaitable[None]] = self._fcm_send

    # ---- lifecycle (onModuleInit / onModuleDestroy) ----------------------------------------------------

    def start(self) -> None:
        settings = get_settings()
        project_id = settings.get("FIREBASE_PROJECT_ID")
        credential_path = settings.get("GOOGLE_APPLICATION_CREDENTIALS")
        if not project_id or not credential_path or not os.path.exists(credential_path):
            logger.info("FCM is unconfigured; in-app prescription notices remain available.")
            return
        try:
            import firebase_admin

            os.environ.setdefault("GOOGLE_APPLICATION_CREDENTIALS", credential_path)
            self.firebase_app = (
                firebase_admin.get_app()
                if firebase_admin._apps
                else firebase_admin.initialize_app(
                    firebase_admin.credentials.ApplicationDefault(), {"projectId": project_id}
                )
            )
        except Exception:
            logger.warning("FCM initialization failed; in-app prescription notices remain available.")
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        while not self._stop.is_set():
            await self.flush()  # the old code flushes once immediately, then every 30 s
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), FLUSH_INTERVAL_SECONDS)

    # ---- device registration -------------------------------------------------------------------------

    async def register(self, store: PushStore, tenant_id: str, user_id: str, token: str) -> None:
        if not self.firebase_app:
            return
        normalized = token.strip()
        if len(normalized) < 20 or len(normalized) > 4096 or re.search(r"\s", normalized):
            raise bad_request("INVALID_PUSH_TOKEN")
        token_hash = hashlib.sha256(normalized.encode()).hexdigest()
        # A refreshed token can be bound to only one account at a time, including when family members share the
        # Android device.
        await store.upsert_device(
            {
                "token_hash": token_hash,
                "tenant_id": uuid.UUID(tenant_id) if _is_uuid(tenant_id) else tenant_id,
                "user_id": uuid.UUID(user_id) if _is_uuid(user_id) else user_id,
                "token": normalized,
                "platform": "android",
                "disabled_at": None,
            }
        )

    async def unregister_all(self, store: PushStore, tenant_id: str, user_id: str) -> None:
        if not self.firebase_app:
            return
        await store.disable_all(tenant_id, user_id)

    # ---- prescription decisions (called by the prescriptions module, group 4) --------------------------

    async def enqueue_prescription_decision(self, store: PushStore, record: Any) -> None:
        """Inside the decision transaction: only devices currently bound to this mobile patient get a delivery."""
        if not self.firebase_app:
            return
        if not record.patient_ref.startswith("mobile-user:"):
            return
        if record.verification_status not in DECISION_STATUSES:
            return
        user_id = record.patient_ref[len("mobile-user:") :]
        devices = await store.active_devices(str(record.tenant_id), user_id)
        if not devices:
            return
        await store.add_deliveries(
            [
                PrescriptionPushDelivery(
                    tenant_id=record.tenant_id,
                    user_id=uuid.UUID(user_id) if _is_uuid(user_id) else user_id,
                    prescription_id=record.id,
                    status=record.verification_status,
                    device_id=device.id,
                    attempts=0,
                    next_attempt_at=datetime.now(UTC),
                    delivered_at=None,
                )
                for device in devices
            ]
        )

    def wake(self) -> None:
        if self.firebase_app:
            asyncio.get_running_loop().create_task(self.flush())

    # ---- delivery ------------------------------------------------------------------------------------

    async def flush(self) -> None:
        if not self.firebase_app or self.flushing:
            return
        self.flushing = True
        try:
            async with sessionmaker()() as db:
                d = PrescriptionPushDelivery
                due = list(
                    (
                        await db.execute(
                            select(d)
                            .where(d.delivered_at.is_(None), d.next_attempt_at <= func.now())
                            .order_by(d.created_at.asc())
                            .limit(20)
                            .with_for_update(skip_locked=True)
                        )
                    ).scalars()
                )
                for row in due:
                    row.attempts += 1
                    row.next_attempt_at = datetime.now(UTC) + timedelta(milliseconds=120_000)
                await db.commit()
            for delivery in due:
                await self._send_one(delivery)
        except Exception:
            logger.warning("Push delivery retry is unavailable; queued notices remain pending.")
        finally:
            self.flushing = False

    async def _send_one(self, delivery: PrescriptionPushDelivery) -> None:
        async with sessionmaker()() as db:
            d = PrescriptionPushDelivery
            device = (
                await db.execute(select(MobilePushDevice).where(MobilePushDevice.id == delivery.device_id))
            ).scalar_one_or_none()
            user = (
                await db.execute(
                    select(MobileUser).where(
                        MobileUser.id == delivery.user_id,
                        MobileUser.tenant_id == delivery.tenant_id,
                        MobileUser.is_active.is_(True),
                    )
                )
            ).scalar_one_or_none()
            if (
                device is None
                or device.disabled_at
                or device.tenant_id != delivery.tenant_id
                or device.user_id != delivery.user_id
                or user is None
            ):
                await db.execute(update(d).where(d.id == delivery.id).values(delivered_at=datetime.now(UTC)))
                await db.commit()
                return
            hindi = user.preferred_language == "hi"
            message = {
                "token": device.token,
                "title": "सेहत साथी से सूचना" if hindi else "Sehat Saathi update",
                "body": "आपके लिए नई सूचना है। ऐप खोलकर देखें।"
                if hindi
                else "You have a new update. Open the app to view it.",
                "data": {
                    "type": "PRESCRIPTION_REVIEW",
                    "prescriptionId": str(delivery.prescription_id),
                    "eventId": str(delivery.id),
                },
                "tag": str(delivery.id),
            }
            try:
                await self.send(message)
                await db.execute(update(d).where(d.id == delivery.id).values(delivered_at=datetime.now(UTC)))
                await db.commit()
            except Exception as error:
                if _token_gone(error):
                    await db.execute(delete(MobilePushDevice).where(MobilePushDevice.id == device.id))
                    await db.commit()
                    return
                delay_ms = min(3_600_000, 30_000 * 2 ** min(delivery.attempts, 7))
                await db.execute(
                    update(d)
                    .where(d.id == delivery.id)
                    .values(next_attempt_at=datetime.now(UTC) + timedelta(milliseconds=delay_ms))
                )
                await db.commit()
                logger.warning("FCM send failed; delivery will be retried.")

    async def _fcm_send(self, m: dict[str, Any]) -> None:
        from firebase_admin import messaging

        msg = messaging.Message(
            token=m["token"],
            notification=messaging.Notification(title=m["title"], body=m["body"]),
            data=m["data"],
            android=messaging.AndroidConfig(
                priority="high",
                notification=messaging.AndroidNotification(channel_id="prescription_updates", tag=m["tag"]),
            ),
        )
        await asyncio.to_thread(messaging.send, msg, False, self.firebase_app)


def _token_gone(error: BaseException) -> bool:
    """Node: messaging/registration-token-not-registered or messaging/invalid-registration-token.
    The Python SDK raises UnregisteredError for the first; the second is reported with that code string."""
    try:
        from firebase_admin import messaging

        if isinstance(error, messaging.UnregisteredError):
            return True
    except ImportError:  # pragma: no cover
        pass
    code = str(getattr(error, "code", "") or "")
    return code in ("messaging/registration-token-not-registered", "messaging/invalid-registration-token")


_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _is_uuid(value: str) -> bool:
    return bool(_UUID_RE.match(value))


push_notifications = PushNotificationsService()
