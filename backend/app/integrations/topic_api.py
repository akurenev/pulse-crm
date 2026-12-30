"""Inbox, explicit routing and operator replies in a scoped MAX topic."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Any, Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.integrations.api import _message_read
from app.integrations.attachments_api import _read_attachment, _storage
from app.integrations.inbound import _connection_route, _create_deal, _insert_for
from app.integrations.max_media import media_by_message, register_outbound
from app.integrations.models import (
    Attachment,
    ChannelConnection,
    ChannelKind,
    ConnectionStatus,
    Conversation,
    ConversationStatus,
    Message,
    MessageDirection,
    MessageStatus,
)
from app.integrations.s3 import AttachmentValidationError
from app.integrations.topic_inbound import bind_contact, make_topic, remember
from app.integrations.topic_models import (
    ConversationTopic as Topic,
)
from app.integrations.topic_models import (
    QueueMember,
    SupportQueue,
    TopicRead,
)
from app.integrations.topic_models import (
    SupportTicket as Ticket,
)
from app.integrations.topics import (
    aware,
    clear_review_access,
    conflict,
    enqueue,
    notify_topic,
    open_ticket,
    queue_message,
    require_topic,
    ticket_access,
    ticket_for,
    topic_access,
)
from app.models import Contact, Deal, DealContact, RealtimeEvent, Role, Stage, StageType, utcnow
from app.pagination import decode_cursor, encode_cursor
from app.security import AuthContext, CurrentMutationUser, CurrentUser
from app.services.access import contact_access_condition, ensure_contact_access, ensure_deal_access
from app.services.data_access import enforce_cursor_page_budget
from app.services.events import record_access_change, record_audit_event, record_domain_event

router = APIRouter(prefix="/topics", tags=["max-dialogs"])
type Priority = Literal["normal", "urgent", "low", "high"]


class Versioned(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_version: int = Field(ge=1)


class Resolve(Versioned):
    contact_id: UUID | None = None
    new_contact_name: str | None = Field(None, min_length=1, max_length=160)
    deal_id: UUID | None = None
    new_deal_title: str | None = Field(None, min_length=1, max_length=240)
    ticket_title: str | None = Field(None, min_length=1, max_length=240)
    queue_id: UUID | None = None
    priority: Priority = "normal"


class Split(Versioned):
    message_ids: list[UUID] = Field(min_length=1, max_length=100)
    ticket_title: str = Field(min_length=1, max_length=240)
    priority: Priority = "normal"
    queue_id: UUID
    link_deal: bool = False


class ReadPosition(BaseModel):
    message_id: UUID


def cursor_filter(cursor: str | None, column: Any, pk: Any) -> Any:
    marker = decode_cursor(cursor)
    if not marker:
        return sa.true()
    return sa.or_(
        column < marker.created_at, sa.and_(column == marker.created_at, pk < marker.entity_id)
    )


def read_position(context: AuthContext) -> Any:
    return sa.and_(
        TopicRead.topic_id == Topic.id,
        TopicRead.workspace_id == context.workspace_id,
        TopicRead.user_id == context.user_id,
    )


def unread_messages() -> Any:
    return (
        sa.select(sa.func.count(Message.id))
        .where(
            Message.topic_id == Topic.id,
            Message.direction == MessageDirection.inbound,
            Message.metadata_json["removed"].as_boolean().is_not(True),
            sa.or_(TopicRead.read_at.is_(None), Message.created_at > TopicRead.read_at),
        )
        .correlate(Topic, TopicRead)
        .scalar_subquery()
    )


def topic_query(context: AuthContext) -> Any:
    preview = (
        sa.select(Message.body)
        .where(Message.topic_id == Topic.id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
        .correlate(Topic)
        .scalar_subquery()
    )
    return (
        sa.select(
            Topic,
            Conversation,
            ChannelConnection,
            Deal,
            Contact,
            Ticket,
            Stage.stage_type,
            preview,
            unread_messages(),
        )
        .select_from(Topic)
        .join(Conversation, Conversation.id == Topic.conversation_id)
        .join(ChannelConnection, ChannelConnection.id == Conversation.channel_connection_id)
        .outerjoin(TopicRead, read_position(context))
        .outerjoin(Deal, Deal.id == Topic.deal_id)
        .outerjoin(Stage, Stage.id == Deal.stage_id)
        .outerjoin(Ticket, Ticket.topic_id == Topic.id)
        .outerjoin(
            Contact,
            sa.and_(
                Contact.id == Conversation.contact_id,
                Contact.workspace_id == context.workspace_id,
                Contact.deleted_at.is_(None),
                contact_access_condition(context),
            ),
        )
        .where(
            Conversation.workspace_id == context.workspace_id,
            ChannelConnection.workspace_id == context.workspace_id,
            ChannelConnection.kind == ChannelKind.max,
            topic_access(context),
        )
    )


def topic_item(row: Any, context: AuthContext) -> dict[str, Any]:
    topic, chat, channel, deal, contact, ticket, stage, preview, unread = row
    name = f"{contact.first_name} {contact.last_name}".strip() if contact else None
    return dict(
        id=topic.id,
        kind=topic.kind,
        channel="max",
        connection_name=channel.name,
        contact_id=contact.id if contact else None,
        contact_name=name,
        display_name=name or chat.participant.get("display_name") or "Клиент MAX",
        deal_id=topic.deal_id,
        deal_title=deal.title if deal else None,
        ticket_id=ticket.id if ticket else None,
        ticket_number=ticket.number if ticket else None,
        version=topic.version,
        last_message_at=topic.last_message_at,
        preview=(preview or "Вложение")[:180],
        unread=unread,
        transfer_count=topic.transfer_count,
        can_reply=channel.status == ConnectionStatus.active
        and chat.status == ConversationStatus.active
        and (
            stage == StageType.open
            or bool(ticket and ticket.assignee_id == context.user_id and ticket.status != "closed")
        ),
        can_transfer=bool(deal and channel.settings.get("max_queue_id")),
        queue_id=channel.settings.get("max_queue_id") if context.role == Role.employee else None,
    )


@router.get("/summary")
async def summary(context: CurrentUser, db: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    ws = context.workspace_id
    # Count messages across all accessible pages. Support may also be linked to
    # a deal, but its messages belong exclusively to the support counter.
    totals = await db.execute(
        sa.select(
            Topic.kind,
            sa.func.count().label("topic_count"),
            sa.func.sum(unread_messages()).label("unread"),
        )
        .select_from(Topic)
        .join(Conversation, Conversation.id == Topic.conversation_id)
        .join(ChannelConnection, ChannelConnection.id == Conversation.channel_connection_id)
        .outerjoin(TopicRead, read_position(context))
        .where(
            Conversation.workspace_id == ws,
            ChannelConnection.workspace_id == ws,
            ChannelConnection.kind == ChannelKind.max,
            topic_access(context),
        )
        .group_by(Topic.kind)
    )
    review = dialogs_unread = support_unread = 0
    for row in totals:
        if row.kind == "review":
            review = row.topic_count
        if row.kind == "support":
            support_unread = int(row.unread)
        else:
            dialogs_unread += int(row.unread)
    free = await db.scalar(
        sa.select(sa.func.count())
        .select_from(Ticket)
        .where(
            ticket_access(ws, context.user_id, list_free=True),
            Ticket.assignee_id.is_(None),
            Ticket.status == "new",
        )
    )
    member = await db.scalar(
        sa.select(QueueMember.id)
        .where(QueueMember.workspace_id == ws, QueueMember.user_id == context.user_id)
        .limit(1)
    )
    channel = await db.scalar(
        sa.select(ChannelConnection.id)
        .where(
            ChannelConnection.workspace_id == ws,
            ChannelConnection.kind == ChannelKind.max,
            ChannelConnection.settings["max_mode"].as_string().in_(["sales", "support", "mixed"]),
        )
        .limit(1)
    )
    return dict(
        review=review,
        unassigned=free,
        support=bool(member),
        dialogs=bool(channel),
        dialogs_unread=dialogs_unread,
        support_unread=support_unread,
    )


@router.get("")
async def list_topics(
    context: CurrentUser,
    db: AsyncSession = Depends(get_session),
    deal_id: UUID | None = None,
    contact_id: UUID | None = None,
    kind: Literal["sale", "support", "review"] | None = None,
    scope: Literal["mine", "all", "unread"] = "all",
    q: str = Query("", max_length=120),
    cursor: str | None = None,
    limit: int = Query(40, ge=1, le=100),
) -> dict[str, Any]:
    await enforce_cursor_page_budget(
        db,
        workspace_id=context.workspace_id,
        user_id=context.user_id,
        resource="topics",
        cursor=cursor,
    )
    stmt = topic_query(context)
    if deal_id:
        await ensure_deal_access(db, context, deal_id)
        stmt = stmt.where(Topic.deal_id == deal_id)
    if contact_id:
        await ensure_contact_access(db, context, contact_id)
        stmt = stmt.where(Contact.id == contact_id)
    if scope == "mine":
        stmt = stmt.where(
            sa.or_(
                Ticket.assignee_id == context.user_id,
                Deal.assignee_id == context.user_id,
                Topic.assignee_id == context.user_id,
            )
        )
    if scope == "unread":
        stmt = stmt.where(Topic.kind.in_(["sale", "review"]), unread_messages() > 0)
    if kind:
        stmt = stmt.where(Topic.kind == kind)
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            sa.or_(
                Conversation.participant["display_name"].as_string().ilike(pattern),
                Contact.first_name.ilike(pattern),
                Contact.last_name.ilike(pattern),
                Deal.title.ilike(pattern),
                Ticket.title.ilike(pattern),
                sa.exists(
                    sa.select(Message.id).where(
                        Message.topic_id == Topic.id, Message.body.ilike(pattern)
                    )
                ),
            )
        )
    rows = (
        await db.execute(
            stmt.where(cursor_filter(cursor, Topic.last_message_at, Topic.id))
            .order_by(Topic.last_message_at.desc(), Topic.id.desc())
            .limit(limit + 1)
        )
    ).all()
    return {
        "items": [topic_item(row, context) for row in rows[:limit]],
        "next_cursor": encode_cursor(rows[limit - 1][0].last_message_at, rows[limit - 1][0].id)
        if len(rows) > limit
        else None,
    }


@router.get("/{topic_id}")
async def get_topic(
    topic_id: UUID, context: CurrentUser, db: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    row = (await db.execute(topic_query(context).where(Topic.id == topic_id))).one_or_none()
    if not row:
        raise HTTPException(404, "Диалог не найден")
    return topic_item(row, context)


def message_item(
    msg: Message, channel: ChannelConnection, media: list[dict[str, Any]]
) -> dict[str, Any]:
    data = _message_read(msg, channel).model_dump()
    data.update(
        topic_id=msg.topic_id,
        bot=bool(msg.metadata_json.get("bot")),
        reply_to_id=msg.reply_to_id,
        media=media,
    )
    if msg.metadata_json.get("removed"):
        data.update(body="Сообщение удалено", media=[], reply_to_id=None)
    if msg.last_error:
        data["last_error"] = (
            "Проверьте результат отправки"
            if msg.status == MessageStatus.unknown
            else "Ошибка отправки MAX"
        )
    return data


@router.get("/{topic_id}/messages")
async def list_messages(
    topic_id: UUID,
    context: CurrentUser,
    db: AsyncSession = Depends(get_session),
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=100),
) -> dict[str, Any]:
    await enforce_cursor_page_budget(
        db,
        workspace_id=context.workspace_id,
        user_id=context.user_id,
        resource="topic_messages",
        cursor=cursor,
    )
    topic = await require_topic(db, context, topic_id)
    _, channel = await origin(db, topic)
    rows = list(
        await db.scalars(
            sa.select(Message)
            .where(
                Message.workspace_id == context.workspace_id,
                Message.topic_id == topic_id,
                cursor_filter(cursor, Message.created_at, Message.id),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit + 1)
        )
    )
    visible = rows[:limit]
    media = await media_by_message(db, [m.id for m in visible])
    return dict(
        items=[message_item(m, channel, media.get(m.id, [])) for m in reversed(visible)],
        next_cursor=encode_cursor(visible[-1].created_at, visible[-1].id)
        if len(rows) > limit
        else None,
    )


async def origin(
    db: AsyncSession, topic: Topic, *, lock: bool = False
) -> tuple[Conversation, ChannelConnection]:
    stmt = (
        sa.select(Conversation, ChannelConnection)
        .join(ChannelConnection, ChannelConnection.id == Conversation.channel_connection_id)
        .where(
            Conversation.id == topic.conversation_id,
            Conversation.workspace_id == topic.workspace_id,
            ChannelConnection.workspace_id == topic.workspace_id,
            ChannelConnection.kind == ChannelKind.max,
        )
    )
    if lock:
        stmt = stmt.with_for_update(of=Conversation)
    chat, channel = (await db.execute(stmt)).one()
    return chat, channel


@router.post("/{topic_id}/read", status_code=204)
async def mark_read(
    topic_id: UUID,
    position: ReadPosition,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> None:
    await require_topic(db, context, topic_id)
    at = await db.scalar(
        sa.select(Message.created_at).where(
            Message.topic_id == topic_id, Message.id == position.message_id
        )
    )
    if not at:
        raise HTTPException(404, "Сообщение не найдено")
    stmt = _insert_for(db, TopicRead).values(
        topic_id=topic_id, user_id=context.user_id, workspace_id=context.workspace_id, read_at=at
    )
    advanced = await db.scalar(
        stmt.on_conflict_do_update(
            index_elements=[TopicRead.topic_id, TopicRead.user_id],
            set_={"read_at": at},
            where=TopicRead.read_at < at,
        ).returning(TopicRead.id)
    )
    if advanced:
        db.add(
            RealtimeEvent(
                workspace_id=context.workspace_id,
                event_type="topic.read",
                payload={"recipient_id": str(context.user_id)},
            )
        )
    await db.commit()


async def locked_origin(
    db: AsyncSession, context: AuthContext, topic_id: UUID
) -> tuple[Topic, Conversation, ChannelConnection]:
    topic = await require_topic(db, context, topic_id)
    chat, channel = await origin(db, topic, lock=True)
    topic = await require_topic(db, context, topic_id, write=True, lock=True)
    if channel.status != ConnectionStatus.active or chat.status != ConversationStatus.active:
        raise HTTPException(409, "Канал или диалог остановлен")
    return topic, chat, channel


@router.post("/{topic_id}/messages", status_code=202)
async def send(
    topic_id: UUID,
    request: Request,
    context: CurrentMutationUser,
    expected_version: int = Form(ge=1),
    client_key: str = Form(min_length=1, max_length=120),
    body: str = Form("", max_length=4000),
    file: UploadFile | None = File(None),
    reply_to_id: UUID | None = Form(None),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    topic = await require_topic(db, context, topic_id, write=True)
    if topic.kind == "review":
        raise HTTPException(409, "Сначала выберите тему")
    content = await _read_attachment(file) if file else b""
    body = body.strip()
    if not content and not body:
        raise HTTPException(422, "Добавьте сообщение или файл")
    fingerprint = hashlib.sha256(
        repr(
            (
                context.user_id,
                body,
                reply_to_id,
                file.filename if file else None,
                hashlib.sha256(content).hexdigest(),
            )
        ).encode()
    ).hexdigest()
    # Stage the private object before locking. Delete if the transaction loses a race.
    stored = None
    storage = _storage(request) if file else None
    if file and storage:
        try:
            stored = await storage.store(
                workspace_id=context.workspace_id,
                filename=file.filename or "",
                content_type=file.content_type or "application/octet-stream",
                content=content,
            )
        except AttachmentValidationError as exc:
            raise HTTPException(422, "Недопустимый файл") from exc
    try:
        topic, chat, channel = await locked_origin(db, context, topic_id)
        old = await db.scalar(
            sa.select(Message).where(Message.topic_id == topic_id, Message.client_key == client_key)
        )
        if old:
            if old.metadata_json.get("fingerprint") != fingerprint:
                raise conflict()
            return message_item(
                old, channel, (await media_by_message(db, [old.id])).get(old.id, [])
            )
        if topic.version != expected_version:
            raise conflict()
        if ticket := await ticket_for(db, topic, lock=True):
            if ticket.assignee_id != context.user_id:
                raise HTTPException(403, "Возьмите заявку в работу")
            body = f"№{ticket.number} · Поддержка\n{body}".strip()
        elif topic.deal_id:
            deal = await ensure_deal_access(db, context, topic.deal_id, for_update=True)
            if not await db.scalar(
                sa.select(Stage.id).where(
                    Stage.id == deal.stage_id, Stage.stage_type == StageType.open
                )
            ):
                raise HTTPException(409, "Сделка закрыта")
        else:
            raise HTTPException(409, "Уточните тему")
        if reply_to_id:
            reply = await db.scalar(
                sa.select(Message).where(
                    Message.id == reply_to_id,
                    Message.topic_id == topic_id,
                    Message.provider_message_id.is_not(None),
                )
            )
            if not reply or reply.metadata_json.get("removed"):
                raise HTTPException(404, "Цитата недоступна")
        msg = queue_message(
            db,
            topic,
            body,
            actor_id=context.user_id,
            reply_to_id=reply_to_id,
            client_key=client_key,
            extra={"fingerprint": fingerprint},
        )
        await db.flush()
        if stored:
            attachment = Attachment(
                workspace_id=context.workspace_id,
                message_id=msg.id,
                object_key=stored.object_key,
                original_filename=stored.attachment.filename,
                content_type=stored.attachment.content_type,
                size_bytes=stored.attachment.size_bytes,
                sha256=stored.attachment.sha256,
            )
            db.add(attachment)
            await db.flush()
            await register_outbound(db, msg, attachment)
        await enqueue(db, topic, msg)
        result = message_item(msg, channel, (await media_by_message(db, [msg.id])).get(msg.id, []))
        await db.commit()
        stored = None
        return result
    finally:
        if stored and storage:
            await storage.delete(workspace_id=context.workspace_id, object_key=stored.object_key)


async def linked_deal(
    db: AsyncSession, context: AuthContext, chat: Conversation, deal_id: UUID
) -> Deal:
    deal = await ensure_deal_access(db, context, deal_id, for_update=True)
    if not await db.scalar(
        sa.select(Stage.id).where(Stage.id == deal.stage_id, Stage.stage_type == StageType.open)
    ):
        raise HTTPException(409, "Сделка закрыта")
    contacts = set(
        await db.scalars(
            sa.select(DealContact.contact_id).where(
                DealContact.deal_id == deal.id, DealContact.workspace_id == chat.workspace_id
            )
        )
    )
    if contacts:
        if chat.contact_id and chat.contact_id not in contacts:
            raise HTTPException(409, "У сделки другой контакт")
        if not chat.contact_id:
            if len(contacts) != 1:
                raise HTTPException(409, "Уточните контакт")
            contact = await ensure_contact_access(db, context, next(iter(contacts)))
            await bind_contact(db, chat, contact)
    elif chat.contact_id:
        await ensure_contact_access(db, context, chat.contact_id)
        db.add(
            DealContact(
                workspace_id=chat.workspace_id,
                deal_id=deal.id,
                contact_id=chat.contact_id,
                is_primary=True,
            )
        )
    return deal


async def transfer_queue(
    db: AsyncSession, context: AuthContext, channel: ChannelConnection, queue_id: UUID | None
) -> SupportQueue:
    queue = await db.scalar(
        sa.select(SupportQueue).where(
            SupportQueue.id == queue_id, SupportQueue.workspace_id == context.workspace_id
        )
    )
    if not queue or (
        context.role == Role.employee and str(queue_id) != channel.settings.get("max_queue_id")
    ):
        raise HTTPException(404, "Очередь недоступна")
    return queue


async def result_for(
    db: AsyncSession, context: AuthContext, topic: Topic
) -> dict[str, UUID | None]:
    ticket = await ticket_for(db, topic)
    allowed = await db.scalar(
        sa.select(Topic.id).where(Topic.id == topic.id, topic_access(context))
    )
    return {
        "topic_id": allowed,
        "deal_id": topic.deal_id,
        "ticket_id": ticket.id if ticket and allowed else None,
    }


@router.post("/{topic_id}/resolve")
async def resolve(
    topic_id: UUID,
    payload: Resolve,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> dict[str, UUID | None]:
    topic, chat, channel = await locked_origin(db, context, topic_id)
    if topic.version != payload.expected_version or topic.kind != "review":
        raise conflict()
    if sum(bool(v) for v in (payload.ticket_title, payload.deal_id, payload.new_deal_title)) != 1:
        raise HTTPException(422, "Выберите сделку или заявку")
    if payload.contact_id:
        await bind_contact(db, chat, await ensure_contact_access(db, context, payload.contact_id))
    elif payload.new_contact_name or (payload.new_deal_title and not chat.contact_id):
        if chat.contact_id:
            raise conflict()
        name = payload.new_contact_name or str(chat.participant.get("display_name") or "Клиент MAX")
        contact = Contact(
            workspace_id=chat.workspace_id, first_name=name[:120], assignee_id=context.user_id
        )
        db.add(contact)
        await db.flush()
        await bind_contact(db, chat, contact)
        record_domain_event(
            db,
            workspace_id=chat.workspace_id,
            event_type="contact.created",
            entity_type="contact",
            entity_id=contact.id,
            actor_id=context.user_id,
        )
    if payload.ticket_title:
        queue = await transfer_queue(db, context, channel, payload.queue_id)
        first = await db.scalar(
            sa.select(sa.func.min(Message.received_at)).where(Message.topic_id == topic.id)
        )
        await open_ticket(
            db,
            topic,
            queue,
            payload.ticket_title,
            first or topic.last_message_at,
            priority=payload.priority,
        )
    else:
        if payload.deal_id:
            deal = await linked_deal(db, context, chat, payload.deal_id)
        else:
            if not channel.default_pipeline_id or not channel.default_stage_id:
                raise HTTPException(409, "Настройте маршрут продаж")
            route = await _connection_route(db, channel)
            if context.role == Role.employee:
                route = replace(route, assignee_id=context.user_id)
            deal = await _create_deal(
                db,
                workspace_id=topic.workspace_id,
                route=route,
                title=payload.new_deal_title or "",
                custom_fields={},
                contact=await ensure_contact_access(db, context, chat.contact_id)
                if chat.contact_id
                else None,
            )
        await clear_review_access(db, topic)
        topic.deal_id = deal.id
        topic.kind = "sale"
        topic.version += 1
        topic.previous_activity_at = deal.last_activity_at
        deal.last_activity_at = max(aware(deal.last_activity_at), aware(topic.last_message_at))
        deal.version += 1
        await notify_topic(db, topic.id)
    remember(chat, utcnow(), topic=topic)
    record_audit_event(
        db,
        workspace_id=topic.workspace_id,
        event_type="topic.resolved",
        entity_type="topic",
        entity_id=topic.id,
        actor_id=context.user_id,
    )
    await db.flush()
    result = await result_for(db, context, topic)
    await db.commit()
    return result


@router.post("/{topic_id}/split-to-ticket")
async def split(
    topic_id: UUID,
    payload: Split,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> dict[str, UUID | None]:
    source, chat, channel = await locked_origin(db, context, topic_id)
    if source.kind != "sale" or not source.deal_id or source.version != payload.expected_version:
        raise conflict()
    queue = await transfer_queue(db, context, channel, payload.queue_id)
    deal = await ensure_deal_access(db, context, source.deal_id, for_update=True)
    rows = list(
        await db.scalars(
            sa.select(Message)
            .where(
                Message.topic_id == topic_id,
                Message.direction == MessageDirection.inbound,
                Message.id.in_(payload.message_ids),
            )
            .order_by(Message.id)
            .with_for_update()
        )
    )
    if len(rows) != len(payload.message_ids) or any(m.metadata_json.get("removed") for m in rows):
        raise conflict()
    if await db.scalar(
        sa.select(Message.id)
        .where(
            Message.reply_to_id.in_(payload.message_ids),
            Message.status.in_(
                [MessageStatus.queued, MessageStatus.sending, MessageStatus.unknown]
            ),
        )
        .limit(1)
    ):
        raise HTTPException(409, "Сначала проверьте отправку ответа с цитатой")
    start = min(aware(m.received_at or m.created_at) for m in rows)
    target = await make_topic(
        db, chat, "support", at=max(aware(m.received_at or m.created_at) for m in rows)
    )
    for msg in rows:
        msg.topic_id = target.id
        if msg.reply_to_id not in payload.message_ids:
            msg.reply_to_id = None
    await db.execute(
        sa.update(Message)
        .where(
            Message.topic_id == topic_id,
            Message.reply_to_id.in_(payload.message_ids),
            Message.id.not_in(payload.message_ids),
        )
        .values(reply_to_id=None)
    )
    source.transfer_count += len(rows)
    source.version += 1
    await db.flush()
    prev = await db.scalar(
        sa.select(
            sa.func.max(sa.func.coalesce(Message.received_at, Message.sent_at, Message.created_at))
        ).where(Message.topic_id == topic_id)
    )
    if source.previous_activity_at and aware(deal.last_activity_at) == aware(
        source.last_message_at
    ):
        deal.last_activity_at = (
            max(aware(source.previous_activity_at), aware(prev))
            if prev
            else source.previous_activity_at
        )
        deal.version += 1
    source.last_message_at = prev or source.created_at
    await open_ticket(
        db,
        target,
        queue,
        payload.ticket_title,
        start,
        priority=payload.priority,
        deal_id=deal.id if payload.link_deal else None,
    )
    remember(chat, utcnow(), topic=target)
    record_audit_event(
        db,
        workspace_id=context.workspace_id,
        event_type="topic.transfer",
        entity_type="topic",
        entity_id=source.id,
        actor_id=context.user_id,
        payload={"to": str(target.id), "messages": [str(m.id) for m in rows]},
    )
    record_audit_event(
        db,
        workspace_id=context.workspace_id,
        event_type="deal.sent_to_support",
        entity_type="deal",
        entity_id=deal.id,
        actor_id=context.user_id,
        payload={"count": len(rows)},
    )
    record_access_change(
        db,
        workspace_id=context.workspace_id,
        recipient_ids={deal.assignee_id, context.user_id},
        resource="topic",
    )
    await notify_topic(db, source.id)
    result = await result_for(db, context, target)
    await db.commit()
    return result
