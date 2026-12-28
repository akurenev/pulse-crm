"""Authenticated PWA Web Push subscription endpoints."""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.private import PrivateValidationRoute
from app.config import Settings
from app.db import get_session
from app.integrations.android_push import AndroidPushSender, FirebaseClient
from app.integrations.android_subscriptions import register_android_device, remove_android_device
from app.integrations.models import AndroidPushSubscription, WebPushSubscription
from app.integrations.secrets import SecretCipher
from app.integrations.web_push import (
    MAX_ACTIVE_SUBSCRIPTIONS_PER_USER,
    TEST_PUSH_BODY,
    TEST_PUSH_SUBJECT,
    delete_subscription,
    endpoint_hash,
    enqueue_web_push_delivery,
    register_subscription,
)
from app.models import Session
from app.security import CurrentMutationUser, CurrentUser, SettingsDependency, digest_token

router = APIRouter(prefix="/push", tags=["push"], route_class=PrivateValidationRoute)

PUSH_PROVIDER_HOSTS = frozenset(
    {
        "fcm.googleapis.com",
        "push.services.mozilla.com",
        "updates.push.services.mozilla.com",
        "web.push.apple.com",
    }
)
PUSH_PROVIDER_HOST_SUFFIXES = (".notify.windows.com",)


class PushConfigRead(BaseModel):
    enabled: bool
    public_key: str | None


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=512)
    auth: str = Field(min_length=1, max_length=256)

    @field_validator("p256dh")
    @classmethod
    def validate_p256dh(cls, value: str) -> str:
        decoded = _decode_base64url(value, field="p256dh")
        if len(decoded) != 65 or decoded[0] != 0x04:
            raise ValueError("p256dh must encode a 65-byte P-256 public key")
        try:
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decoded)
        except ValueError as exc:
            raise ValueError("p256dh must contain a valid P-256 public key") from exc
        return value

    @field_validator("auth")
    @classmethod
    def validate_auth(cls, value: str) -> str:
        if len(_decode_base64url(value, field="auth")) != 16:
            raise ValueError("auth must encode 16 bytes")
        return value


class PushSubscriptionWrite(BaseModel):
    endpoint: str = Field(min_length=1, max_length=4_096)
    expiration_time: datetime | None = None
    keys: PushSubscriptionKeys

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        endpoint = value.strip()
        try:
            parsed = urlsplit(endpoint)
            port = parsed.port
            host = (parsed.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        except (UnicodeError, ValueError):
            raise ValueError("push endpoint is invalid") from None
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or port not in {None, 443}
            or parsed.fragment
        ):
            raise ValueError("push endpoint must be an HTTPS URL without credentials")
        if host not in PUSH_PROVIDER_HOSTS and not any(
            host.endswith(suffix) and host != suffix[1:] for suffix in PUSH_PROVIDER_HOST_SUFFIXES
        ):
            raise ValueError("push endpoint host is not an approved Web Push provider")
        return endpoint

    @field_validator("expiration_time")
    @classmethod
    def validate_expiration_time(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        if normalized <= datetime.now(UTC) + timedelta(seconds=5):
            raise ValueError("push subscription expiration_time must be in the future")
        return normalized


class PushSubscriptionDelete(BaseModel):
    endpoint: str = Field(min_length=1, max_length=4_096, repr=False)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        return PushSubscriptionWrite.validate_endpoint(value)


class PushTestQueued(BaseModel):
    delivery_id: uuid.UUID


def _decode_base64url(value: str, *, field: str) -> bytes:
    raw = value.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", raw) is None:
        raise ValueError(f"{field} must be valid base64url")
    try:
        return base64.b64decode(
            raw + "=" * (-len(raw) % 4),
            altchars=b"-_",
            validate=True,
        )
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"{field} must be valid base64url") from exc


def _runtime_ready(settings: Settings, request: Request, sender: str) -> bool:
    runtime = getattr(request.app.state, "integration_runtime", None)
    handlers = getattr(runtime, "handlers", None)
    supervisor = getattr(runtime, "supervisor", None)
    scheduler = getattr(runtime, "scheduler", None)
    return bool(
        runtime is not None
        and settings.job_runner_enabled
        and isinstance(
            getattr(request.app.state, "integration_secret_cipher", None),
            SecretCipher,
        )
        and getattr(handlers, sender, None) is not None
        and getattr(supervisor, "running", False)
        and getattr(scheduler, "running", False)
        and runtime.is_healthy(max_age_seconds=settings.job_runner_heartbeat_timeout_seconds)
    )


def _is_enabled(settings: Settings, request: Request) -> bool:
    return settings.web_push_enabled and _runtime_ready(settings, request, "web_push_sender")


def _firebase(settings: Settings, request: Request) -> FirebaseClient | None:
    if not _runtime_ready(settings, request, "android_push_sender"):
        return None
    sender = request.app.state.integration_runtime.handlers.android_push_sender
    return sender.firebase if isinstance(sender, AndroidPushSender) else None


def _require_enabled(settings: Settings, request: Request) -> None:
    if not _is_enabled(settings, request):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "web_push_disabled", "message": "Web Push is not configured"},
        )


def _cipher(request: Request) -> SecretCipher:
    cipher = getattr(request.app.state, "integration_secret_cipher", None)
    if not isinstance(cipher, SecretCipher):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "web_push_disabled", "message": "Web Push is not configured"},
        )
    return cipher


@router.get("/config", response_model=PushConfigRead)
async def push_config(
    request: Request,
    _context: CurrentUser,
    settings: SettingsDependency,
) -> PushConfigRead:
    enabled = _is_enabled(settings, request)
    return PushConfigRead(
        enabled=enabled,
        public_key=settings.web_push_vapid_public_key if enabled else None,
    )


@router.post("/subscriptions", status_code=status.HTTP_204_NO_CONTENT)
async def upsert_push_subscription(
    payload: PushSubscriptionWrite,
    request: Request,
    context: CurrentMutationUser,
    settings: SettingsDependency,
    db: AsyncSession = Depends(get_session),
) -> Response:
    _require_enabled(settings, request)
    try:
        await register_subscription(
            db,
            cipher=_cipher(request),
            workspace_id=context.workspace_id,
            user_id=context.user_id,
            endpoint=payload.endpoint,
            expiration_time=payload.expiration_time,
            p256dh=payload.keys.p256dh,
            auth=payload.keys.auth,
        )
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "invalid_web_push_subscription",
                "message": "Web Push subscription is expired or invalid",
            },
        ) from exc
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/subscriptions", status_code=status.HTTP_204_NO_CONTENT)
async def remove_push_subscription(
    payload: PushSubscriptionDelete,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> Response:
    await delete_subscription(
        db,
        workspace_id=context.workspace_id,
        user_id=context.user_id,
        endpoint=payload.endpoint,
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class AndroidPushConfig(BaseModel):
    enabled: bool
    firebase: FirebaseClient | None


class AndroidBinding(BaseModel):
    binding: str = Field(pattern=r"^[a-fA-F0-9]{32}$", repr=False)


class AndroidRegistration(AndroidBinding):
    token: str = Field(min_length=16, max_length=4096, pattern=r"^[a-zA-Z0-9_:.-]+$", repr=False)


class MailSubjectPreference(BaseModel):
    show_mail_subject: bool


class MailSubjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    # A missing field reads the preference. Explicit false always opts out.
    show_mail_subject: bool = False


class WebMailSubjectRequest(PushSubscriptionDelete, MailSubjectRequest):
    pass


class AndroidMailSubjectRequest(AndroidBinding, MailSubjectRequest):
    pass


async def _mail_subject(
    db: AsyncSession,
    response: Response,
    payload: MailSubjectRequest,
    model: type[WebPushSubscription] | type[AndroidPushSubscription],
    scope: sa.ColumnElement[bool],
) -> MailSubjectPreference:
    # Keep the owner, subscription identity and activity checks in the UPDATE
    # itself, so a concurrent re-registration cannot transfer an opt-in.
    if "show_mail_subject" in payload.model_fields_set:
        value = await db.scalar(
            sa.update(model)
            .where(scope)
            .values(show_mail_subject=payload.show_mail_subject)
            .returning(model.show_mail_subject)
        )
        await db.commit()
    else:
        value = await db.scalar(sa.select(model.show_mail_subject).where(scope))
    if value is None:
        raise HTTPException(404, detail={"code": "push_subscription_missing"})
    response.headers["Cache-Control"] = "private, no-store"
    return MailSubjectPreference(show_mail_subject=value)


@router.post("/subscriptions/mail-subject")
async def web_mail_subject(
    payload: WebMailSubjectRequest,
    response: Response,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> MailSubjectPreference:
    subscription = WebPushSubscription
    scope = sa.and_(
        subscription.workspace_id == context.workspace_id,
        subscription.user_id == context.user_id,
        subscription.endpoint_hash == endpoint_hash(payload.endpoint),
        subscription.is_active.is_(True),
        subscription.disabled_at.is_(None),
        sa.or_(
            subscription.expiration_time.is_(None),
            subscription.expiration_time > datetime.now(UTC),
        ),
    )
    return await _mail_subject(db, response, payload, subscription, scope)


@router.post("/android/subscriptions/mail-subject")
async def android_mail_subject(
    payload: AndroidMailSubjectRequest,
    response: Response,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> MailSubjectPreference:
    current = sa.select(Session.id).where(
        Session.id == context.session.id,
        Session.workspace_id == context.workspace_id,
        Session.user_id == context.user_id,
        Session.revoked_at.is_(None),
        Session.expires_at > datetime.now(UTC),
    )
    scope = sa.and_(
        AndroidPushSubscription.session_id.in_(current),
        AndroidPushSubscription.binding_hash == digest_token(payload.binding),
    )
    return await _mail_subject(db, response, payload, AndroidPushSubscription, scope)


@router.get("/android/config")
async def android_config(
    request: Request,
    response: Response,
    _context: CurrentUser,
    settings: SettingsDependency,
) -> AndroidPushConfig:
    response.headers["Cache-Control"] = "private, no-store"
    firebase = _firebase(settings, request)
    return AndroidPushConfig(enabled=firebase is not None, firebase=firebase)


@router.post("/android/subscriptions", status_code=status.HTTP_204_NO_CONTENT)
async def register_android_subscription(
    payload: AndroidRegistration,
    request: Request,
    context: CurrentMutationUser,
    settings: SettingsDependency,
    db: AsyncSession = Depends(get_session),
) -> Response:
    if _firebase(settings, request) is None:
        raise HTTPException(503, detail={"code": "android_push_disabled"})
    try:
        await register_android_device(
            db,
            context.session,
            _cipher(request),
            token=payload.token,
            binding=payload.binding,
            limit=MAX_ACTIVE_SUBSCRIPTIONS_PER_USER,
        )
    except ValueError:
        raise HTTPException(401, detail="Session expired") from None
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/android/subscriptions", status_code=status.HTTP_204_NO_CONTENT)
async def unregister_android_subscription(
    payload: AndroidBinding,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> Response:
    await remove_android_device(db, context.session, payload.binding)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/test",
    response_model=PushTestQueued,
    status_code=status.HTTP_202_ACCEPTED,
)
async def queue_test_push(
    request: Request,
    context: CurrentMutationUser,
    settings: SettingsDependency,
    db: AsyncSession = Depends(get_session),
) -> PushTestQueued:
    browser = _is_enabled(settings, request)
    android = _firebase(settings, request) is not None
    if not browser and not android:
        _require_enabled(settings, request)
    now = datetime.now(UTC)
    cooldown_seconds = 60
    bucket = int(now.timestamp()) // cooldown_seconds
    queued = await enqueue_web_push_delivery(
        db,
        workspace_id=context.workspace_id,
        user_id=context.user_id,
        subject=TEST_PUSH_SUBJECT,
        body=TEST_PUSH_BODY,
        dedupe_key=(f"web-push:test:{context.workspace_id}:{context.user_id}:{bucket}"),
        scheduled_at=now,
        browser_enabled=browser,
        android_enabled=android,
    )
    if queued is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "web_push_subscription_missing",
                "message": "No active Web Push subscription",
            },
        )
    if not queued.created:
        await db.rollback()
        retry_after = max(
            1,
            int((bucket + 1) * cooldown_seconds - now.timestamp()),
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "web_push_test_cooldown",
                "message": "Test push can be sent once per minute",
                "retry_after_seconds": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )
    await db.commit()
    return PushTestQueued(delivery_id=queued.delivery.id)


__all__ = ["router"]
