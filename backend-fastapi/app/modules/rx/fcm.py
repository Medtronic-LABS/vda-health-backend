"""Firebase Cloud Messaging (FCM) for patient notifications. Not set up yet (2026-12-28): until a Firebase project and
its service-account file are configured (settings.fcm_project_id / fcm_credentials), `configured()` is False and the
caller records every notification as "fcm_off" instead of sending it, so the whole flow can be tested without Firebase.

Uses its own named firebase_admin app ("rx"), so it never touches the backend's existing notifications service.
Messages are notification + data with Android priority HIGH, a TTL, a channel and a tag (brief section 7.1).
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from . import settings as cfg

logger = logging.getLogger("rx.fcm")
APP_NAME = "rx"
_app: Any = None
_failed_for: tuple[str, str] | None = None


def configured() -> bool:
    path = cfg.fcm_credentials()
    return bool(cfg.fcm_project_id() and path and os.path.isfile(path))


def _firebase() -> Any:
    """The named Firebase app, made once. Raises if the credentials cannot be loaded."""
    global _app, _failed_for
    if _app is not None:
        return _app
    import firebase_admin
    from firebase_admin import credentials

    current = (cfg.fcm_project_id(), cfg.fcm_credentials())
    try:
        _app = firebase_admin.get_app(APP_NAME)
    except ValueError:
        try:
            _app = firebase_admin.initialize_app(
                credentials.Certificate(current[1]), {"projectId": current[0]}, name=APP_NAME
            )
        except Exception:
            if _failed_for != current:  # log once per setting, never the file's content
                logger.warning("Firebase could not start for patient notifications; check RX_FCM_* settings")
                _failed_for = current
            raise
    return _app


async def send(token: str, title: str, body: str, data: dict[str, str], ttl: int, channel: str, tag: str) -> None:
    """Send one message to one phone. Raises on failure (see token_gone)."""
    from firebase_admin import messaging

    message = messaging.Message(
        token=token,
        notification=messaging.Notification(title=title, body=body),
        data=data,
        android=messaging.AndroidConfig(
            priority="high",
            ttl=ttl,
            notification=messaging.AndroidNotification(channel_id=channel, tag=tag),
        ),
    )
    await asyncio.to_thread(messaging.send, message, False, _firebase())


def token_gone(error: BaseException) -> bool:
    """The phone's token is no longer valid (app removed or data cleared): forget the device."""
    try:
        from firebase_admin import messaging

        if isinstance(error, messaging.UnregisteredError):
            return True
    except ImportError:  # pragma: no cover
        pass
    code = str(getattr(error, "code", "") or "")
    return code in ("NOT_FOUND", "UNREGISTERED", "messaging/registration-token-not-registered")
