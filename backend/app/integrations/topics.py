"""Authorization and state transitions shared by MAX ingress, HTTP and delivery."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.inbound import _insert_for
from app.integrations.models import (
    Conversation,
    ConversationStatus,
    InboundEvent,
    InboundStatus,
    Message,
    MessageDirection,
    MessageStatus,
    NotificationAudience,
    NotificationDelivery,
)
from app.integrations.topic_models import (
    ConversationTopic as Topic,
)
from app.integrations.topic_models import (
    MaxAction,
    QueueMember,
    SupportQueue,
)
from app.integrations.topic_models import (
    SupportTicket as Ticket,
)
from app.integrations.web_push import enqueue_web_push_delivery
from app.models import (
    Deal,
    DeliveryStatus,
    Membership,
    RealtimeEvent,
    Role,
    Stage,
    StageType,
    User,
    Workspace,
    utcnow,
)
from app.security import AuthContext
from app.services.events import record_access_change, record_audit_event, record_domain_event


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def conflict() -> HTTPException:
    return HTTPException(409, "Данные изменились. Обновите карточку.")


def ticket_access(workspace: UUID, user: UUID, *, list_free: bool = False) -> Any:
    return sa.and_(
        Ticket.workspace_id == workspace,
        sa.exists(
            sa.select(QueueMember.id)
            .where(
                QueueMember.workspace_id == workspace,
                QueueMember.user_id == user,
                QueueMember.queue_id == Ticket.queue_id,
                sa.or_(
                    QueueMember.role == "dispatcher",
                    Ticket.assignee_id == user,
                    sa.and_(QueueMember.role == "duty", Ticket.assignee_id.is_(None))
                    if list_free
                    else sa.false(),
                ),
            )
            .correlate(Ticket)
        ),
    )


def topic_scope(workspace: UUID, user: UUID, role: Role) -> Any:
    sale = sa.exists(
        sa.select(Deal.id)
        .where(
            Deal.id == Topic.deal_id,
            Deal.workspace_id == workspace,
            Deal.deleted_at.is_(None),
            Deal.assignee_id == user if role == Role.employee else sa.true(),
        )
        .correlate(Topic)
    )
    support = sa.exists(
        sa.select(Ticket.id)
        .where(Ticket.topic_id == Topic.id, ticket_access(workspace, user))
        .correlate(Topic)
    )
    return sa.and_(
        Topic.workspace_id == workspace,
        Topic.archived.is_(False),
        sa.or_(
            sa.and_(Topic.kind == "sale", sale),
            sa.and_(Topic.kind == "support", support),
            sa.and_(
                Topic.kind == "review",
                sa.or_(
                    Topic.assignee_id == user,
                    sa.true() if role in (Role.admin, Role.owner) else sa.false(),
                ),
            ),
        ),
    )


def topic_access(context: AuthContext) -> Any:
    return topic_scope(context.workspace_id, context.user_id, context.role)


async def require_topic(
    db: AsyncSession,
    context: AuthContext,
    topic_id: UUID,
    *,
    write: bool = False,
    lock: bool = False,
) -> Topic:
    stmt = sa.select(Topic).where(Topic.id == topic_id, topic_access(context))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    topic = await db.scalar(stmt)
    if not topic:
        raise HTTPException(404, "Диалог не найден")
    if write and topic.kind == "support":
        ticket = await ticket_for(db, topic)
        if not ticket or ticket.status == "closed":
            raise HTTPException(409, "Заявка закрыта")
    return topic


async def ticket_for(db: AsyncSession, topic: Topic, *, lock: bool = False) -> Ticket | None:
    if topic.kind != "support":
        return None
    stmt = sa.select(Ticket).where(
        Ticket.workspace_id == topic.workspace_id, Ticket.topic_id == topic.id
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await db.scalars(stmt)).one_or_none()


async def notify_topic(db: AsyncSession, topic_id: UUID | None) -> None:
    if not topic_id:
        return
    topic = await db.get(Topic, topic_id)
    if topic and topic.kind != "menu":
        # Authorize on SSE replay. Never put text, links, queue or deal IDs in the signal.
        db.add(
            RealtimeEvent(
                workspace_id=topic.workspace_id,
                event_type="ticket.updated" if topic.kind == "support" else "topic.updated",
                payload={"entity_type": "topic", "entity_id": str(topic.id)},
            )
        )


def queue_message(
    db: AsyncSession,
    topic: Topic,
    body: str,
    *,
    actor_id: UUID | None = None,
    reply_to_id: UUID | None = None,
    client_key: str | None = None,
    extra: dict[str, Any] | None = None,
) -> Message:
    if len(body) > 4000:
        raise HTTPException(422, "Сообщение с номером заявки длиннее 4000 символов")
    msg = Message(
        workspace_id=topic.workspace_id,
        conversation_id=topic.conversation_id,
        topic_id=topic.id,
        direction=MessageDirection.outbound,
        status=MessageStatus.queued,
        body=body,
        metadata_json={
            "channel": "max",
            "actor_id": str(actor_id) if actor_id else None,
            "bot": actor_id is None,
            **(extra or {}),
        },
        reply_to_id=reply_to_id,
        client_key=client_key,
    )
    db.add(msg)
    return msg


async def enqueue(db: AsyncSession, topic: Topic, msg: Message) -> None:
    await db.flush()
    actor = msg.metadata_json.get("actor_id")
    record_domain_event(
        db,
        workspace_id=topic.workspace_id,
        event_type="message.outbound.queued",
        entity_type="message",
        entity_id=msg.id,
        actor_id=UUID(actor) if actor else None,
        payload={"topic_id": str(topic.id)},
    )
    if actor:
        topic.last_message_at = msg.created_at
        topic.version += 1
    await notify_topic(db, topic.id)


async def bot_reply(
    db: AsyncSession,
    topic: Topic,
    body: str,
    *,
    options: list[tuple[str, dict[str, Any]]] | None = None,
    callback_id: str | None = None,
    hours: int = 24,
) -> None:
    buttons = make_buttons(db, topic, options, hours)
    msg = queue_message(db, topic, body, extra={"buttons": buttons, "callback_id": callback_id})
    await enqueue(db, topic, msg)


def make_buttons(
    db: AsyncSession, topic: Topic, options: list[tuple[str, dict[str, Any]]] | None, hours: int
) -> list[list[dict[str, str]]]:
    buttons = []
    for label, action in options or []:
        token = secrets.token_urlsafe(24)
        db.add(
            MaxAction(
                workspace_id=topic.workspace_id,
                conversation_id=topic.conversation_id,
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                data=action,
                expires_at=utcnow() + timedelta(hours=hours),
            )
        )
        buttons.append([{"type": "callback", "text": label, "payload": token}])
    return buttons


async def _notice(
    db: AsyncSession,
    *,
    workspace: UUID,
    user: UUID,
    kind: str,
    target: UUID,
    key: str,
    subject: str,
    body: str,
    now: datetime,
) -> None:
    # One bell per event, even on replay. Each subscribed transport gets its own retry job.
    delivery_id = await db.scalar(
        _insert_for(db, NotificationDelivery)
        .values(
            workspace_id=workspace,
            recipient_id=user,
            recipient_address="internal",
            audience=NotificationAudience.employee,
            channel="in_app_only",
            target_entity_type=kind,
            target_entity_id=target,
            dedupe_key=key,
            subject=subject,
            body=body,
            status=DeliveryStatus.delivered,
            delivered_at=now,
        )
        .on_conflict_do_nothing(index_elements=["workspace_id", "dedupe_key"])
        .returning(NotificationDelivery.id)
    )
    if not delivery_id:
        return
    db.add(
        RealtimeEvent(
            workspace_id=workspace,
            event_type="notification.delivered",
            payload={"recipient_id": str(user), "delivery_id": str(delivery_id)},
        )
    )
    await enqueue_web_push_delivery(
        db,
        workspace_id=workspace,
        user_id=user,
        subject="Поддержка MAX" if kind == "ticket" else "Диалоги MAX",
        body="Обновление заявки" if kind == "ticket" else "Выберите тему входящего сообщения",
        dedupe_key=f"push:max:{delivery_id}",
        target_entity_type=kind,
        target_entity_id=target,
        scheduled_at=now,
    )


async def ticket_notice(db: AsyncSession, ticket: Ticket, subject: str, key: str) -> None:
    # Notifications are materialized only for current queue members and scoped again on read.
    recipients = await db.scalars(
        sa.select(QueueMember.user_id).where(
            QueueMember.workspace_id == ticket.workspace_id,
            QueueMember.queue_id == ticket.queue_id,
            sa.or_(
                QueueMember.role == "dispatcher",
                QueueMember.user_id == ticket.assignee_id,
                sa.and_(QueueMember.role == "duty", sa.literal(ticket.assignee_id is None)),
            ),
        )
    )
    for user in recipients:
        await _notice(
            db,
            workspace=ticket.workspace_id,
            user=user,
            kind="ticket",
            target=ticket.id,
            key=f"support:{ticket.id}:{key}:{user}",
            subject=subject,
            body=f"Заявка №{ticket.number} в разделе «Поддержка»",
            now=utcnow(),
        )


async def open_ticket(
    db: AsyncSession,
    topic: Topic,
    queue: SupportQueue,
    title: str,
    opened_at: datetime,
    *,
    priority: str = "normal",
    deal_id: UUID | None = None,
    previous: UUID | None = None,
    callback_id: str | None = None,
) -> Ticket:
    if topic.workspace_id != queue.workspace_id or topic.kind not in ("support", "review"):
        raise HTTPException(409, "Недопустимая очередь")
    if topic.kind == "review":
        await clear_review_access(db, topic)
    topic.kind = "support"
    topic.assignee_id = None
    topic.version += 1
    await db.flush()
    # Serialize the counter for this workspace, including parallel first messages in two chats.
    await db.scalar(
        sa.select(Workspace.id).where(Workspace.id == topic.workspace_id).with_for_update()
    )
    last = await db.scalar(
        sa.select(sa.func.max(Ticket.number)).where(Ticket.workspace_id == topic.workspace_id)
    )
    ticket = Ticket(
        topic_id=topic.id,
        workspace_id=topic.workspace_id,
        queue_id=queue.id,
        number=(last or 0) + 1,
        title=title.strip()[:240] or "Обращение из MAX",
        priority=priority,
        deal_id=deal_id,
        previous_ticket_id=previous,
        opened_at=opened_at,
        first_response_due_at=opened_at + timedelta(minutes=queue.sla_minutes[priority]),
    )
    db.add(ticket)
    await db.flush()
    record_audit_event(
        db,
        workspace_id=ticket.workspace_id,
        event_type="ticket.created",
        entity_type="ticket",
        entity_id=ticket.id,
        actor_id=None,
    )
    await ticket_notice(db, ticket, "Новая заявка", "new")
    await bot_reply(
        db,
        topic,
        f"Заявка №{ticket.number} создана. Мы ответим здесь. "
        "Чтобы дополнить заявку, ответьте на это сообщение.",
        options=[
            (f"Дополнить №{ticket.number}", {"topic": str(topic.id)}),
            ("Новый вопрос", {"intent": "new"}),
        ],
        callback_id=callback_id,
    )
    return ticket


async def can_deliver(db: AsyncSession, message: Message) -> bool:
    if not message.topic_id:
        return False
    topic = await db.get(Topic, message.topic_id)
    chat = await db.get(Conversation, message.conversation_id)
    if (
        not topic
        or not chat
        or topic.archived
        or chat.status != ConversationStatus.active
        or topic.conversation_id != chat.id
        or topic.workspace_id != message.workspace_id
        or chat.workspace_id != message.workspace_id
        or not chat.participant.get("recipient_id")
    ):
        return False
    if message.metadata_json.get("bot"):
        return True
    actor = message.metadata_json.get("actor_id")
    if not actor or topic.kind not in ("sale", "support"):
        return False
    user = UUID(actor)
    role = await db.scalar(
        sa.select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == topic.workspace_id, User.id == user, User.is_active)
    )
    if not role or not await db.scalar(
        sa.select(Topic.id).where(Topic.id == topic.id, topic_scope(topic.workspace_id, user, role))
    ):
        return False
    if message.reply_to_id:
        original = await db.get(Message, message.reply_to_id)
        if not original or original.topic_id != topic.id or original.metadata_json.get("removed"):
            return False
    if topic.kind == "sale":
        return bool(
            await db.scalar(
                sa.select(Deal.id)
                .join(Stage, Deal.stage_id == Stage.id)
                .where(Deal.id == topic.deal_id, Stage.stage_type == StageType.open)
            )
        )
    ticket = await ticket_for(db, topic)
    return bool(
        ticket
        and ticket.status != "closed"
        and ticket.assignee_id == user
        and (
            not message.metadata_json.get("resolve")
            or message.metadata_json["ticket_version"] == ticket.version
        )
    )


async def on_sent(db: AsyncSession, message: Message) -> None:
    if not message.topic_id:
        return
    topic = await db.get(Topic, message.topic_id)
    if not topic:
        return
    await notify_topic(db, topic.id)
    if message.metadata_json.get("bot"):
        return
    sent = message.sent_at or utcnow()
    if ticket := await ticket_for(db, topic, lock=True):
        if ticket.first_response_at is None:
            ticket.first_response_at = sent
        if (
            message.metadata_json.get("resolve")
            and ticket.status != "closed"
            and ticket.version == message.metadata_json["ticket_version"]
        ):
            queue = await db.get(SupportQueue, ticket.queue_id)
            if queue:
                ticket.resolved_at = sent
                ticket.status = "resolved"
                ticket.close_after = sent + timedelta(hours=queue.close_hours)
                ticket.result = message.metadata_json["result"]
        ticket.version += 1
    elif topic.deal_id:
        await db.execute(
            sa.update(Deal)
            .where(Deal.id == topic.deal_id, Deal.last_activity_at < sent)
            .values(last_activity_at=sent, version=Deal.version + 1)
        )


async def clear_review_access(db: AsyncSession, topic: Topic) -> None:
    previous = await db.scalars(
        sa.select(Membership.user_id).where(
            Membership.workspace_id == topic.workspace_id,
            Membership.role.in_([Role.admin, Role.owner]),
        )
    )
    record_access_change(
        db,
        workspace_id=topic.workspace_id,
        recipient_ids={topic.assignee_id, *previous},
        resource="topic",
    )


async def remind_unrouted(db: AsyncSession, now: datetime) -> None:
    existing = sa.exists(
        sa.select(NotificationDelivery.id).where(
            NotificationDelivery.target_entity_type == "topic",
            NotificationDelivery.target_entity_id == Topic.id,
        )
    )
    rows = await db.scalars(
        sa.select(Topic)
        .where(
            Topic.kind == "review",
            Topic.archived.is_(False),
            Topic.created_at <= now - timedelta(minutes=5),
            ~existing,
        )
        .order_by(Topic.created_at)
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    for topic in rows:
        user = await db.scalar(
            sa.select(Membership.user_id)
            .join(User, Membership.user_id == User.id)
            .where(
                Membership.workspace_id == topic.workspace_id,
                User.is_active,
                sa.or_(Membership.user_id == topic.assignee_id, Membership.role == Role.owner),
            )
            .order_by(sa.case((Membership.user_id == topic.assignee_id, 0), else_=1))
            .limit(1)
        )
        if not user:
            continue
        await _notice(
            db,
            workspace=topic.workspace_id,
            user=user,
            kind="topic",
            target=topic.id,
            key=f"review:{topic.id}",
            subject="Выберите тему диалога MAX",
            body="Не разобрано входящее сообщение",
            now=now,
        )


async def check_support_sla(db: AsyncSession, now: datetime) -> None:
    await remind_unrouted(db, now)
    await db.execute(sa.delete(MaxAction).where(MaxAction.expires_at < now))
    due = sa.and_(
        Ticket.first_response_at.is_(None),
        Ticket.first_response_due_at <= now,
        Ticket.status != "closed",
        Ticket.overdue_notified_at.is_(None),
    )
    close = sa.and_(Ticket.status == "resolved", Ticket.close_after <= now)
    tickets = await db.scalars(
        sa.select(Ticket).where(sa.or_(due, close)).limit(100).with_for_update(skip_locked=True)
    )
    for ticket in tickets:
        if (
            ticket.status == "resolved"
            and ticket.close_after
            and aware(ticket.close_after) <= aware(now)
        ):
            # An accepted but unprocessed update could be the customer's "Нужна помощь".
            pending = await db.scalar(
                sa.select(InboundEvent.id)
                .join(
                    Conversation,
                    Conversation.channel_connection_id == InboundEvent.channel_connection_id,
                )
                .join(Topic, Topic.conversation_id == Conversation.id)
                .where(
                    Topic.id == ticket.topic_id,
                    InboundEvent.status.in_([InboundStatus.accepted, InboundStatus.processing]),
                )
                .limit(1)
            )
            if pending:
                continue
            ticket.status = "closed"
            ticket.closed_at = now
            ticket.version += 1
        else:
            ticket.overdue_notified_at = now
            await ticket_notice(db, ticket, "Просрочен первый ответ", "overdue")
        await notify_topic(db, ticket.topic_id)
