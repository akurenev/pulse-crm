"""Data-only FCM HTTP v1 delivery with no CRM text or credentials in errors."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import jwt
import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from pydantic import BaseModel, Field, SecretStr

from app.config import Settings
from app.integrations.android_subscriptions import active_devices, decrypt_device
from app.integrations.channels.base import SendResult
from app.integrations.models import AndroidPushSubscription as Device
from app.integrations.models import NotificationAudience, NotificationDelivery
from app.integrations.secrets import SecretCipher
from app.integrations.web_push import (
    WebPushDeliveryError,
    is_trusted_test_push_delivery,
    mail_subject_for_push,
    push_target_visible,
    push_url,
    trusted_personal_mail_push_ids,
)
from app.models import Session
from app.services.jobs import SessionFactory

PACKAGE = "org.pulsecrm.mobile"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
MAX_CONFIG_BYTES = 1_048_576


class FirebaseClient(BaseModel):
    app_id: str = Field(min_length=1, max_length=255)
    api_key: str = Field(min_length=1, max_length=255, repr=False)
    project_id: str = Field(pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
    sender_id: str = Field(pattern=r"^[0-9]{1,24}$")


def _read(source: Path | SecretStr) -> dict[str, Any]:
    if isinstance(source, Path):
        with source.open("rb") as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
    else:
        encoded = source.get_secret_value()
        if len(encoded) > 4 * ((MAX_CONFIG_BYTES + 2) // 3):
            raise ValueError("oversized configuration")
        raw = base64.b64decode(encoded, validate=True)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("oversized configuration")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid configuration")
    return data


def load_android_push(
    settings: Settings, client: httpx.AsyncClient, cipher: SecretCipher, sessions: SessionFactory
) -> AndroidPushSender | None:
    files = settings.fcm_client_file, settings.fcm_credentials_file
    encoded = settings.fcm_client_b64, settings.fcm_credentials_b64
    sources = [pair for pair in (files, encoded) if pair != (None, None)]
    if not sources:
        return None
    try:
        if len(sources) != 1:
            raise ValueError("mixed configuration")
        client_source, credentials_source = sources[0]
        if not client_source or not credentials_source:
            raise ValueError("incomplete configuration")
        services = _read(client_source)
        account = _read(credentials_source)
        project = services["project_info"]
        (selected,) = (
            entry
            for entry in services["client"]
            if entry["client_info"].get("android_client_info", {}).get("package_name") == PACKAGE
        )
        firebase = FirebaseClient(
            app_id=selected["client_info"]["mobilesdk_app_id"],
            api_key=selected["api_key"][0]["current_key"],
            project_id=project["project_id"],
            sender_id=project["project_number"],
        )
        email = account["client_email"]
        if (
            account["type"] != "service_account"
            or account["project_id"] != firebase.project_id
            or account["token_uri"] != TOKEN_URL
            or not isinstance(email, str)
            or not re.fullmatch(r"[^@\s]+@[^@\s]+", email)
            or not firebase.app_id.startswith(f"1:{firebase.sender_id}:android:")
        ):
            raise ValueError("invalid project")
        key = load_pem_private_key(account["private_key"].encode("ascii"), password=None)
        if not isinstance(key, RSAPrivateKey) or key.key_size < 2048:
            raise ValueError("invalid signing key")
        return AndroidPushSender(firebase, client, cipher, sessions, email, key)
    except Exception:
        # Pydantic and credential parsing errors can contain secrets.
        logging.getLogger(__name__).warning("Android push disabled: check Firebase configuration")
        return None


def _data(delivery: NotificationDelivery, binding: str) -> dict[str, str]:
    if trusted_personal_mail_push_ids(delivery):
        kind = "mail"
    elif is_trusted_test_push_delivery(delivery):
        kind = "test"
    elif delivery.target_entity_type in ("deal", "task", "ticket", "topic"):
        kind = delivery.target_entity_type
    else:
        kind = "general"
    return {
        "kind": kind,
        "url": push_url(delivery),
        "binding": binding,
        "tag": f"notification:{delivery.id}",
    }


def _unregistered(response: httpx.Response) -> bool:
    if response.status_code not in (400, 404):
        return False
    error = response.json()["error"]
    expected = "UNREGISTERED"
    if response.status_code == 400:
        # INVALID_ARGUMENT can also mean the payload itself was malformed.
        # Prune a device only for FCM's explicit invalid registration diagnostic.
        if "not a valid fcm registration token" not in error.get("message", "").lower():
            return False
        expected = "INVALID_ARGUMENT"
    return any(
        item.get("@type") == "type.googleapis.com/google.firebase.fcm.v1.FcmError"
        and item.get("errorCode") == expected
        for item in error.get("details", ())
    )


class AndroidPushSender:
    def __init__(
        self,
        firebase: FirebaseClient,
        client: httpx.AsyncClient,
        cipher: SecretCipher,
        sessions: SessionFactory,
        email: str,
        key: RSAPrivateKey,
    ) -> None:
        self.firebase = firebase
        self._client = client
        self._cipher = cipher
        self._sessions = sessions
        self._email = email
        self._key = key
        self._lock = asyncio.Lock()
        self._bearer = ""
        self._refresh_at = 0.0

    async def _access_token(self) -> str:
        # Exchange a short-lived service-account assertion at a fixed Google
        # endpoint. Never send the private key or trust a URL from a JSON file.
        async with self._lock:
            if self._bearer and time.monotonic() < self._refresh_at:
                return self._bearer
            now = int(time.time())
            assertion = jwt.encode(
                {
                    "iss": self._email,
                    "scope": SCOPE,
                    "aud": TOKEN_URL,
                    "iat": now,
                    "exp": now + 3600,
                },
                self._key,
                algorithm="RS256",
            )
            response = await self._client.post(
                TOKEN_URL,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
                follow_redirects=False,
                timeout=8,
            )
            response.raise_for_status()
            result = response.json()
            access = result["access_token"]
            if not isinstance(access, str) or not access:
                raise ValueError("invalid OAuth token")
            self._refresh_at = time.monotonic() + max(0, min(int(result["expires_in"]), 3600) - 60)
            self._bearer = access
            return access

    async def __call__(self, delivery: NotificationDelivery) -> SendResult:
        if (
            delivery.audience != NotificationAudience.employee
            or delivery.channel != "android_push"
            or delivery.recipient_id is None
            or delivery.recipient_address != str(delivery.recipient_id)
        ):
            raise WebPushDeliveryError("invalid Android recipient")
        try:
            async with asyncio.timeout(23):
                count = await self._dispatch(delivery)
        except Exception:
            raise WebPushDeliveryError("Android push delivery failed") from None
        return SendResult(
            provider_message_id=f"android:{delivery.id}:{count}", sent_at=datetime.now(UTC)
        )

    async def _dispatch(self, delivery: NotificationDelivery) -> int:
        assert delivery.recipient_id is not None
        workspace, user = delivery.workspace_id, delivery.recipient_id
        async with self._sessions() as db:
            if not await db.scalar(
                sa.select(active_devices(workspace, user, datetime.now(UTC)).exists())
            ):
                return 0
        bearer = await self._access_token()
        # OAuth may have taken several seconds. Check session revocation/expiry
        # again immediately before dispatch. No DB connection spans an HTTP call.
        async with self._sessions() as db:
            if not await push_target_visible(db, delivery):
                return 0
            result_rows = await db.execute(active_devices(workspace, user, datetime.now(UTC)))
            rows: list[tuple[Device, Session]] = [
                (row.AndroidPushSubscription, row.Session) for row in result_rows
            ]
            subject = None
            if any(device.show_mail_subject for device, _ in rows):
                subject = await mail_subject_for_push(db, delivery)
        url = f"https://fcm.googleapis.com/v1/projects/{self.firebase.project_id}/messages:send"

        async def send_one(device: Device, session: Session) -> str:
            try:
                token, binding = decrypt_device(device, session, self._cipher)
                data = _data(delivery, binding)
                if device.show_mail_subject and subject:
                    data["mail_subject"] = subject
                response = await self._client.post(
                    url,
                    headers={"Authorization": f"Bearer {bearer}"},
                    follow_redirects=False,
                    timeout=10,
                    json={
                        "message": {
                            "token": token,
                            "data": data,
                            "android": {
                                "priority": "HIGH",
                                "ttl": "60s",
                                "restricted_package_name": PACKAGE,
                            },
                        }
                    },
                )
                if response.status_code == 200:
                    return "sent"
                if _unregistered(response):
                    return "remove"
                if response.status_code == 401 and bearer == self._bearer:
                    self._refresh_at = 0
            except Exception:
                pass
            return "failed"

        results = await asyncio.gather(*(send_one(device, session) for device, session in rows))
        if "remove" in results:
            async with self._sessions() as db, db.begin():
                for (device, _), result in zip(rows, results, strict=True):
                    if result == "remove":
                        # A concurrent re-registration must survive the stale response.
                        await db.execute(
                            sa.delete(Device).where(
                                Device.session_id == device.session_id,
                                Device.encrypted_subscription == device.encrypted_subscription,
                            )
                        )
        if "failed" in results:
            raise WebPushDeliveryError("Android push provider unavailable")
        return results.count("sent")
