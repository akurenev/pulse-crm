"""Encrypted PWA subscriptions and privacy-safe Web Push delivery."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.android_subscriptions import active_devices
from app.integrations.channels.base import SendResult
from app.integrations.models import (
    NotificationAudience,
    NotificationDelivery,
    WebPushSubscription,
)
from app.integrations.notifications import ASSIGNEE_SUFFIX, requires_deal_assignment
from app.integrations.secrets import SecretCipher, SecretCipherError
from app.mail.models import MailAccount, MailFolder, MailMessage
from app.models import Deal, DeliveryStatus, OutboxEvent, User
from app.services.access import notification_target_access_allowed
from app.services.jobs import SessionFactory

MAX_ACTIVE_SUBSCRIPTIONS_PER_USER = 10
MAX_WEB_PUSH_PAYLOAD_BYTES = 3_000
DEFAULT_WEB_PUSH_URL = "/"
TEST_PUSH_SUBJECT = "Pulse CRM"
TEST_PUSH_BODY = "Тестовое push-уведомление. Уведомления настроены правильно."
PERSONAL_MAIL_PUSH_SUBJECT = "Новое письмо"
PERSONAL_MAIL_PUSH_BODY = "Получено новое письмо."
PERSONAL_MAIL_PUSH_PREFIX = "web-push:mail:"
MAIL_SUBJECT_LIMIT = 140


class WebPushDeliveryError(RuntimeError):
    """A retryable provider error without subscription secrets in its message."""


@dataclass(frozen=True, slots=True)
class QueuedWebPushDelivery:
    delivery: NotificationDelivery
    created: bool


class _WebPushCall(Protocol):
    def __call__(
        self,
        *,
        subscription_info: dict[str, Any],
        data: str,
        vapid_private_key: str,
        vapid_claims: dict[str, str],
        ttl: int,
        request_timeout: float,
    ) -> Awaitable[object]: ...


class _NoRedirectSession:
    """Small aiohttp proxy that forbids provider-controlled redirect hops."""

    def __init__(self, session: Any) -> None:
        self._session = session

    def post(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["allow_redirects"] = False
        return self._session.post(*args, **kwargs)


def _push_key(delivery: NotificationDelivery) -> str:
    # Only the optional second transport gets a separate deduplication key.
    if delivery.channel == "android_push":
        return delivery.dedupe_key.removeprefix("android:")
    return delivery.dedupe_key


def is_trusted_test_push_delivery(delivery: NotificationDelivery) -> bool:
    """Recognize only the targetless delivery produced by ``POST /push/test``.

    Targetless employee deliveries are otherwise denied by the runtime.  The
    complete shape is checked so a generic notification rule cannot acquire
    the test endpoint's narrow exception merely by choosing a similar key.
    """

    if delivery.recipient_id is None:
        return False
    prefix = (
        f"web-push:test:{delivery.workspace_id}:{delivery.recipient_id}:"
    )
    bucket = _push_key(delivery).removeprefix(prefix)
    return bool(
        delivery.audience is NotificationAudience.employee
        and delivery.channel in {"web_push", "android_push"}
        and delivery.rule_id is None
        and delivery.template_id is None
        and delivery.recipient_address == str(delivery.recipient_id)
        and delivery.subject == TEST_PUSH_SUBJECT
        and delivery.body == TEST_PUSH_BODY
        and delivery.target_entity_type is None
        and delivery.target_entity_id is None
        and _push_key(delivery).startswith(prefix)
        and bucket
        and bucket.isascii()
        and bucket.isdecimal()
    )


def trusted_personal_mail_push_ids(
    delivery: NotificationDelivery,
) -> tuple[uuid.UUID, uuid.UUID] | None:
    """Return account and message ids only for a tightly-scoped mail push."""

    if delivery.recipient_id is None:
        return None
    key = _push_key(delivery).removeprefix(PERSONAL_MAIL_PUSH_PREFIX)
    account_id, separator, message_id = key.partition(":")
    if not separator or ":" in message_id:
        return None
    try:
        parsed_account_id = uuid.UUID(account_id)
        parsed_message_id = uuid.UUID(message_id)
    except ValueError:
        return None
    if not (
        delivery.audience is NotificationAudience.employee
        and delivery.channel in {"web_push", "android_push"}
        and delivery.rule_id is None
        and delivery.template_id is None
        and delivery.recipient_address == str(delivery.recipient_id)
        and delivery.subject == PERSONAL_MAIL_PUSH_SUBJECT
        and delivery.body == PERSONAL_MAIL_PUSH_BODY
        and delivery.target_entity_type is None
        and delivery.target_entity_id is None
        and _push_key(delivery)
        == f"{PERSONAL_MAIL_PUSH_PREFIX}{parsed_account_id}:{parsed_message_id}"
    ):
        return None
    return parsed_account_id, parsed_message_id


async def mail_subject_for_push(
    session: AsyncSession, delivery: NotificationDelivery
) -> str | None:
    """Fetch only the subject at dispatch time. Never put it in the outbox or delivery."""
    ids = trusted_personal_mail_push_ids(delivery)
    if ids is None:
        return None
    account_id, message_id = ids
    subject = await session.scalar(
        sa.select(MailMessage.subject)
        .join(MailAccount, MailAccount.id == MailMessage.account_id)
        .join(MailFolder, MailFolder.id == MailMessage.folder_id)
        .where(
            MailMessage.id == message_id,
            MailMessage.account_id == account_id,
            MailMessage.workspace_id == delivery.workspace_id,
            MailMessage.direction == "inbound",
            MailMessage.status == "received",
            MailAccount.owner_id == delivery.recipient_id,
            MailAccount.workspace_id == delivery.workspace_id,
            MailAccount.status.in_(("active", "degraded")),
            MailFolder.workspace_id == delivery.workspace_id,
            MailFolder.account_id == account_id,
            MailFolder.kind == "inbox",
        )
    )
    if not subject:
        return None
    # Mail headers are untrusted. Remove line breaks and invisible direction overrides.
    line = "".join(char if char.isprintable() else " " for char in subject)
    line = " ".join(line.split())
    if len(line) > MAIL_SUBJECT_LIMIT:
        return line[: MAIL_SUBJECT_LIMIT - 1].rstrip() + "…"
    return line or None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def subscription_aad(
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    endpoint_digest: str,
) -> bytes:
    return f"web-push-subscription:{workspace_id}:{user_id}:{endpoint_digest}".encode()


def _insert_for(session: AsyncSession) -> Any:
    dialect_name = session.get_bind().dialect.name
    if dialect_name == "postgresql":
        return pg_insert(WebPushSubscription)
    if dialect_name == "sqlite":
        return sqlite_insert(WebPushSubscription)
    raise RuntimeError(f"unsupported database dialect for web push: {dialect_name}")


def _delivery_insert_for(session: AsyncSession) -> Any:
    dialect_name = session.get_bind().dialect.name
    if dialect_name == "postgresql":
        return pg_insert(NotificationDelivery)
    if dialect_name == "sqlite":
        return sqlite_insert(NotificationDelivery)
    raise RuntimeError(f"unsupported database dialect for web push: {dialect_name}")


async def register_subscription(
    session: AsyncSession,
    *,
    cipher: SecretCipher,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    endpoint: str,
    expiration_time: datetime | None,
    p256dh: str,
    auth: str,
    now: datetime | None = None,
) -> WebPushSubscription:
    """Upsert a browser endpoint and cap active devices for the current employee."""

    current_time = _as_utc(now or datetime.now(UTC))
    if expiration_time is not None:
        expiration_time = _as_utc(expiration_time)
        if expiration_time <= current_time:
            raise ValueError("web push subscription is already expired")
    # Serialize registrations for the same employee so concurrent endpoint
    # upserts cannot bypass the per-user device cap.
    locked_user_id = await session.scalar(
        sa.select(User.id).where(User.id == user_id).with_for_update()
    )
    if locked_user_id is None:
        raise LookupError("web push subscription user not found")
    digest = endpoint_hash(endpoint)
    plaintext = json.dumps(
        {
            "endpoint": endpoint,
            "expiration_time": expiration_time.isoformat() if expiration_time else None,
            "keys": {"p256dh": p256dh, "auth": auth},
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    encrypted = cipher.encrypt(
        plaintext,
        associated_data=subscription_aad(
            workspace_id=workspace_id,
            user_id=user_id,
            endpoint_digest=digest,
        ),
    )
    subscription_id = uuid.uuid4()
    statement = (
        _insert_for(session)
        .values(
            id=subscription_id,
            workspace_id=workspace_id,
            user_id=user_id,
            endpoint_hash=digest,
            encrypted_subscription=encrypted,
            encryption_key_id=cipher.key_id,
            expiration_time=expiration_time,
            is_active=True,
            disabled_at=None,
            last_success_at=None,
            last_error=None,
            created_at=current_time,
            updated_at=current_time,
        )
        .on_conflict_do_update(
            index_elements=[WebPushSubscription.endpoint_hash],
            set_={
                "workspace_id": workspace_id,
                "user_id": user_id,
                # A browser endpoint can be reassigned on a shared device.
                "show_mail_subject": sa.case(
                    (
                        _active_subscription_predicate(
                            workspace_id=workspace_id, user_id=user_id, now=current_time
                        ),
                        WebPushSubscription.show_mail_subject,
                    ),
                    else_=False,
                ),
                "encrypted_subscription": encrypted,
                "encryption_key_id": cipher.key_id,
                "expiration_time": expiration_time,
                "is_active": True,
                "disabled_at": None,
                "last_success_at": None,
                "last_error": None,
                "updated_at": current_time,
            },
        )
        .returning(WebPushSubscription.id)
    )
    stored_id: uuid.UUID = (await session.execute(statement)).scalar_one()

    await session.execute(
        sa.delete(WebPushSubscription)
        .where(
            WebPushSubscription.workspace_id == workspace_id,
            WebPushSubscription.user_id == user_id,
            WebPushSubscription.id != stored_id,
            sa.or_(
                WebPushSubscription.is_active.is_(False),
                sa.and_(
                    WebPushSubscription.expiration_time.is_not(None),
                    WebPushSubscription.expiration_time <= current_time,
                ),
            ),
        )
    )
    active_ids = list(
        (
            await session.scalars(
                sa.select(WebPushSubscription.id)
                .where(
                    WebPushSubscription.workspace_id == workspace_id,
                    WebPushSubscription.user_id == user_id,
                    WebPushSubscription.is_active.is_(True),
                )
                .order_by(
                    sa.case((WebPushSubscription.id == stored_id, 0), else_=1),
                    WebPushSubscription.updated_at.desc(),
                    WebPushSubscription.id.desc(),
                )
            )
        ).all()
    )
    stale_ids = active_ids[MAX_ACTIVE_SUBSCRIPTIONS_PER_USER:]
    if stale_ids:
        await session.execute(
            sa.delete(WebPushSubscription).where(WebPushSubscription.id.in_(stale_ids))
        )
    stored = await session.get(WebPushSubscription, stored_id)
    if stored is None:  # pragma: no cover - INSERT/RETURNING invariant
        raise RuntimeError("stored web push subscription could not be loaded")
    return stored


async def delete_subscription(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    endpoint: str,
) -> bool:
    result = await session.execute(
        sa.delete(WebPushSubscription).where(
            WebPushSubscription.workspace_id == workspace_id,
            WebPushSubscription.user_id == user_id,
            WebPushSubscription.endpoint_hash == endpoint_hash(endpoint),
        )
    )
    return bool(getattr(result, "rowcount", 0))


def _active_subscription_predicate(
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    now: datetime,
) -> Any:
    return sa.and_(
        WebPushSubscription.workspace_id == workspace_id,
        WebPushSubscription.user_id == user_id,
        WebPushSubscription.is_active.is_(True),
        sa.or_(
            WebPushSubscription.expiration_time.is_(None),
            WebPushSubscription.expiration_time > now,
        ),
    )


async def has_active_subscription(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> bool:
    current_time = now or datetime.now(UTC)
    return (
        await session.scalar(
            sa.select(WebPushSubscription.id)
            .where(
                _active_subscription_predicate(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    now=current_time,
                )
            )
            .limit(1)
        )
        is not None
    )


async def enqueue_web_push_delivery(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    subject: str | None,
    body: str,
    dedupe_key: str,
    scheduled_at: datetime | None = None,
    rule_id: uuid.UUID | None = None,
    template_id: uuid.UUID | None = None,
    target_entity_type: str | None = None,
    target_entity_id: uuid.UUID | None = None,
    browser_enabled: bool = True,
    android_enabled: bool = True,
) -> QueuedWebPushDelivery | None:
    now = scheduled_at or datetime.now(UTC)
    browser = browser_enabled and await has_active_subscription(
        session, workspace_id=workspace_id, user_id=user_id, now=now,
    )
    android = android_enabled and await session.scalar(
        sa.select(active_devices(workspace_id, user_id, now).exists())
    )
    if not browser and not android:
        return None

    async def enqueue(channel: str, key: str) -> QueuedWebPushDelivery:
        return await _enqueue_transport(
            session, channel=channel, workspace_id=workspace_id, user_id=user_id,
            subject=subject, body=body, dedupe_key=key, scheduled_at=now,
            rule_id=rule_id, template_id=template_id, target_entity_type=target_entity_type,
            target_entity_id=target_entity_id,
        )

    # One event key enforces deduplication even if the user switches devices.
    # Each actual transport has its own retries, authorization and outbox event.
    primary = await enqueue("web_push" if browser else "android_push", dedupe_key)
    if primary.created and browser and android:
        await enqueue("android_push", f"android:{dedupe_key}")
    return primary


async def _enqueue_transport(
    session: AsyncSession,
    *,
    channel: str,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    subject: str | None,
    body: str,
    dedupe_key: str,
    scheduled_at: datetime | None = None,
    rule_id: uuid.UUID | None = None,
    template_id: uuid.UUID | None = None,
    target_entity_type: str | None = None,
    target_entity_id: uuid.UUID | None = None,
) -> QueuedWebPushDelivery:
    if (target_entity_type is None) != (target_entity_id is None) or (
        target_entity_type is not None
        and target_entity_type not in {"deal", "task", "ticket", "topic"}
    ):
        raise ValueError("invalid web push target")
    due_at = scheduled_at or datetime.now(UTC)
    delivery_id = uuid.uuid4()
    inserted_id = (
        await session.execute(
            _delivery_insert_for(session)
            .values(
                id=delivery_id,
                workspace_id=workspace_id,
                rule_id=rule_id,
                template_id=template_id,
                audience=NotificationAudience.employee,
                channel=channel,
                recipient_id=user_id,
                recipient_address=str(user_id),
                subject=subject,
                body=body,
                target_entity_type=target_entity_type,
                target_entity_id=target_entity_id,
                status=DeliveryStatus.pending,
                dedupe_key=dedupe_key,
                scheduled_at=due_at,
                attempts=0,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    NotificationDelivery.workspace_id,
                    NotificationDelivery.dedupe_key,
                ]
            )
            .returning(NotificationDelivery.id)
        )
    ).scalar_one_or_none()
    if inserted_id is None:
        existing = await session.scalar(
            sa.select(NotificationDelivery).where(
                NotificationDelivery.workspace_id == workspace_id,
                NotificationDelivery.dedupe_key == dedupe_key,
            )
        )
        if existing is None:  # pragma: no cover - unique constraint invariant
            raise RuntimeError("deduplicated web push delivery could not be loaded")
        return QueuedWebPushDelivery(delivery=existing, created=False)
    delivery = await session.get(NotificationDelivery, inserted_id)
    if delivery is None:  # pragma: no cover - INSERT/RETURNING invariant
        raise RuntimeError("queued web push delivery could not be loaded")
    session.add(
        OutboxEvent(
            workspace_id=workspace_id,
            event_type="notification.delivery.queued",
            aggregate_type="notification_delivery",
            aggregate_id=delivery.id,
            payload={
                "delivery_id": str(delivery.id),
                "channel": channel,
                "scheduled_at": due_at.isoformat(),
            },
            available_at=due_at,
        )
    )
    return QueuedWebPushDelivery(delivery=delivery, created=True)


async def enqueue_personal_mail_push_delivery(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    message_id: uuid.UUID,
    scheduled_at: datetime | None = None,
) -> NotificationDelivery | None:
    """Queue a privacy-preserving push for a newly received personal letter."""

    queued = await enqueue_web_push_delivery(
        session,
        workspace_id=workspace_id,
        user_id=user_id,
        subject=PERSONAL_MAIL_PUSH_SUBJECT,
        body=PERSONAL_MAIL_PUSH_BODY,
        dedupe_key=f"{PERSONAL_MAIL_PUSH_PREFIX}{account_id}:{message_id}",
        scheduled_at=scheduled_at,
    )
    return queued.delivery if queued else None


async def mirror_delivered_in_app_notification(
    session: AsyncSession,
    *,
    delivery: NotificationDelivery,
    now: datetime,
) -> NotificationDelivery | None:
    if delivery.channel != "in_app":
        return None
    return await enqueue_rule_push_delivery(session, delivery=delivery, now=now)


async def enqueue_rule_push_delivery(
    session: AsyncSession,
    *,
    delivery: NotificationDelivery,
    now: datetime,
) -> NotificationDelivery | None:
    """Choose subscribed transports at dispatch time for both push-enabled rule modes."""
    if (
        delivery.channel not in {"in_app", "push"}
        or delivery.audience is not NotificationAudience.employee
        or delivery.recipient_id is None
    ):
        return None
    prefix = "web-push:in-app" if delivery.channel == "in_app" else "push:rule"
    suffix = ASSIGNEE_SUFFIX if requires_deal_assignment(delivery) else ""
    queued = await enqueue_web_push_delivery(
        session,
        workspace_id=delivery.workspace_id,
        user_id=delivery.recipient_id,
        subject=delivery.subject,
        body=delivery.body,
        rule_id=delivery.rule_id,
        template_id=delivery.template_id,
        target_entity_type=delivery.target_entity_type,
        target_entity_id=delivery.target_entity_id,
        dedupe_key=f"{prefix}:{delivery.id}{suffix}",
        scheduled_at=now,
    )
    return queued.delivery if queued else None


def _truncate_utf8(value: str, maximum_bytes: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= maximum_bytes:
        return value
    return encoded[:maximum_bytes].decode("utf-8", errors="ignore")


async def push_target_visible(
    db: AsyncSession, delivery: NotificationDelivery, *, lock: bool = False
) -> bool:
    """Queue access and dynamic deal assignment apply to all roles, including owners."""
    if requires_deal_assignment(delivery):
        if delivery.target_entity_type != "deal" or delivery.recipient_id is None:
            return False
        target = sa.select(Deal.id).where(
            Deal.id == delivery.target_entity_id,
            Deal.workspace_id == delivery.workspace_id,
            Deal.deleted_at.is_(None),
            Deal.assignee_id == delivery.recipient_id,
        )
        if lock:
            target = target.with_for_update()
        return await db.scalar(target) is not None
    if delivery.target_entity_type not in {"ticket", "topic"}:
        return True
    return await notification_target_access_allowed(
        db,
        workspace_id=delivery.workspace_id,
        recipient_id=delivery.recipient_id,
        target_entity_type=delivery.target_entity_type,
        target_entity_id=delivery.target_entity_id,
        lock_max_target=lock,
    )


def push_url(delivery: NotificationDelivery) -> str:
    """Build only the UUID-based relative routes supported by the PWA."""

    if trusted_personal_mail_push_ids(delivery) is not None:
        return "/mail"
    if delivery.target_entity_id is None:
        return DEFAULT_WEB_PUSH_URL
    try:
        entity_id = uuid.UUID(str(delivery.target_entity_id))
    except ValueError:
        return DEFAULT_WEB_PUSH_URL
    if delivery.target_entity_type == "deal":
        return f"/deals?deal={entity_id}"
    if delivery.target_entity_type == "task":
        return f"/tasks?task={entity_id}"
    if delivery.target_entity_type == "ticket":
        return f"/support?ticket={entity_id}"
    if delivery.target_entity_type == "topic":
        return f"/dialogs?topic={entity_id}"
    return DEFAULT_WEB_PUSH_URL


def build_web_push_payload(
    delivery: NotificationDelivery, *, mail_subject: str | None = None
) -> str:
    title = _truncate_utf8(delivery.subject or "Pulse CRM", 240)
    body = _truncate_utf8(delivery.body, 2_600)
    safe_url = push_url(delivery)
    if mail_subject and trusted_personal_mail_push_ids(delivery):
        body = mail_subject
    while True:
        payload = json.dumps(
            {
                "title": title,
                "body": body,
                "url": safe_url,
                "tag": f"notification:{delivery.id}",
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        overflow = len(payload.encode("utf-8")) - MAX_WEB_PUSH_PAYLOAD_BYTES
        if overflow <= 0:
            return payload
        body = _truncate_utf8(body, max(0, len(body.encode("utf-8")) - overflow - 8))


async def _default_webpush_call(
    *,
    subscription_info: dict[str, Any],
    data: str,
    vapid_private_key: str,
    vapid_claims: dict[str, str],
    ttl: int,
    request_timeout: float,
) -> object:
    pywebpush_module = importlib.import_module("pywebpush")
    aiohttp_module = importlib.import_module("aiohttp")
    call = cast(Callable[..., Awaitable[object]], pywebpush_module.webpush_async)
    async with aiohttp_module.ClientSession() as session:
        return await call(
            subscription_info=subscription_info,
            data=data,
            vapid_private_key=vapid_private_key,
            vapid_claims=vapid_claims,
            ttl=ttl,
            timeout=request_timeout,
            aiohttp_session=_NoRedirectSession(session),
        )


class WebPushSender:
    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        cipher: SecretCipher,
        vapid_private_key: str,
        vapid_subject: str,
        webpush_call: _WebPushCall = _default_webpush_call,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.session_factory = session_factory
        self.cipher = cipher
        self.vapid_private_key = vapid_private_key
        self.vapid_subject = vapid_subject
        self.webpush_call = webpush_call
        self.now = now

    async def __call__(self, delivery: NotificationDelivery) -> SendResult:
        if (
            delivery.channel != "web_push"
            or delivery.audience is not NotificationAudience.employee
            or delivery.recipient_id is None
        ):
            raise WebPushDeliveryError("web push delivery has an invalid recipient")
        subscriptions, subject = await self._dispatch_targets(delivery)
        payload = build_web_push_payload(delivery)
        preview = build_web_push_payload(delivery, mail_subject=subject) if subject else payload

        async def send_one(
            subscription: WebPushSubscription,
        ) -> tuple[WebPushSubscription, bool, bool, str | None]:
            try:
                info = self._decrypt_subscription(subscription)
            except (SecretCipherError, UnicodeDecodeError, ValueError):
                return (
                    subscription,
                    False,
                    False,
                    "encrypted subscription is invalid",
                )
            try:
                # pywebpush mutates claims with endpoint-specific aud/exp, so a
                # fresh mapping is mandatory for every device.
                await self.webpush_call(
                    subscription_info=info,
                    data=preview if subscription.show_mail_subject else payload,
                    vapid_private_key=self.vapid_private_key,
                    vapid_claims={"sub": self.vapid_subject},
                    ttl=60,
                    request_timeout=10.0,
                )
            except Exception as exc:
                response = getattr(exc, "response", None)
                status_code = getattr(exc, "status_code", None) or getattr(
                    response,
                    "status_code",
                    getattr(response, "status", None),
                )
                permanent_provider_error = (
                    isinstance(status_code, int)
                    and 300 <= status_code < 500
                    and status_code not in {408, 425, 429}
                )
                if permanent_provider_error:
                    return (
                        subscription,
                        False,
                        False,
                        "subscription or VAPID credentials rejected by push provider",
                    )
                return (
                    subscription,
                    False,
                    True,
                    "push provider delivery failed",
                )
            return subscription, True, False, None

        outcomes = await asyncio.gather(*(send_one(item) for item in subscriptions))
        await self._record_subscription_results(outcomes)
        succeeded = sum(1 for _item, success, _retryable, _error in outcomes if success)
        retryable_failures = sum(
            1 for _item, _success, retryable, _error in outcomes if retryable
        )

        if retryable_failures and succeeded == 0:
            raise WebPushDeliveryError("web push provider delivery failed")
        return SendResult(
            provider_message_id=f"web-push:{delivery.id}:{succeeded}",
            sent_at=self.now(),
        )

    async def _dispatch_targets(
        self, delivery: NotificationDelivery
    ) -> tuple[tuple[WebPushSubscription, ...], str | None]:
        assert delivery.recipient_id is not None
        current_time = self.now()
        async with self.session_factory() as session:
            if not await push_target_visible(session, delivery):
                return (), None
            subscriptions = tuple(
                (
                    await session.scalars(
                        sa.select(WebPushSubscription)
                        .where(
                            _active_subscription_predicate(
                                workspace_id=delivery.workspace_id,
                                user_id=delivery.recipient_id,
                                now=current_time,
                            )
                        )
                        .order_by(WebPushSubscription.created_at, WebPushSubscription.id)
                    )
                ).all()
            )
            subject = None
            if any(device.show_mail_subject for device in subscriptions):
                subject = await mail_subject_for_push(session, delivery)
        return subscriptions, subject

    def _decrypt_subscription(self, subscription: WebPushSubscription) -> dict[str, Any]:
        raw = self.cipher.decrypt(
            subscription.encrypted_subscription,
            associated_data=subscription_aad(
                workspace_id=subscription.workspace_id,
                user_id=subscription.user_id,
                endpoint_digest=subscription.endpoint_hash,
            ),
        )
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("invalid encrypted web push subscription")
        endpoint = parsed.get("endpoint")
        keys = parsed.get("keys")
        if not isinstance(endpoint, str) or not isinstance(keys, Mapping):
            raise ValueError("invalid encrypted web push subscription")
        p256dh = keys.get("p256dh")
        auth = keys.get("auth")
        if not isinstance(p256dh, str) or not isinstance(auth, str):
            raise ValueError("invalid encrypted web push subscription")
        return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}

    async def _record_subscription_results(
        self,
        outcomes: tuple[tuple[WebPushSubscription, bool, bool, str | None], ...]
        | list[tuple[WebPushSubscription, bool, bool, str | None]],
    ) -> None:
        current_time = self.now()
        async with self.session_factory() as session:
            async with session.begin():
                for subscription, succeeded, retryable, error in outcomes:
                    active = succeeded or retryable
                    values: dict[str, Any] = {
                        "is_active": active,
                        "disabled_at": None if active else current_time,
                        "last_error": error,
                        "updated_at": current_time,
                    }
                    if succeeded:
                        values["last_success_at"] = current_time
                    if not active:
                        values["show_mail_subject"] = False
                    await session.execute(
                        sa.update(WebPushSubscription)
                        .where(
                            WebPushSubscription.id == subscription.id,
                            WebPushSubscription.workspace_id == subscription.workspace_id,
                            WebPushSubscription.user_id == subscription.user_id,
                            WebPushSubscription.encrypted_subscription
                            == subscription.encrypted_subscription,
                        )
                        .values(**values)
                    )


type WebPushDeliverySender = Callable[[NotificationDelivery], Awaitable[SendResult]]


__all__ = [
    "MAX_ACTIVE_SUBSCRIPTIONS_PER_USER",
    "MAX_WEB_PUSH_PAYLOAD_BYTES",
    "QueuedWebPushDelivery",
    "DEFAULT_WEB_PUSH_URL",
    "PERSONAL_MAIL_PUSH_BODY",
    "PERSONAL_MAIL_PUSH_PREFIX",
    "PERSONAL_MAIL_PUSH_SUBJECT",
    "TEST_PUSH_BODY",
    "TEST_PUSH_SUBJECT",
    "WebPushDeliveryError",
    "WebPushDeliverySender",
    "WebPushSender",
    "build_web_push_payload",
    "delete_subscription",
    "endpoint_hash",
    "enqueue_web_push_delivery",
    "enqueue_personal_mail_push_delivery",
    "enqueue_rule_push_delivery",
    "has_active_subscription",
    "is_trusted_test_push_delivery",
    "mail_subject_for_push",
    "mirror_delivered_in_app_notification",
    "register_subscription",
    "subscription_aad",
    "trusted_personal_mail_push_ids",
]
