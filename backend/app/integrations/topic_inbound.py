"""Route MAX updates under a chat lock. An external chat never implies access to a topic."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.channels.base import NormalizedInboundMessage as Update
from app.integrations.identity import match_external_identity
from app.integrations.inbound import _connection_route, _create_deal
from app.integrations.max_media import clear_media, register_media, register_outbound
from app.integrations.models import (
    Attachment,
    ChannelConnection,
    Conversation,
    ConversationStatus,
    ExternalIdentity,
    InboundEvent,
    Message,
    MessageDirection,
    MessageStatus,
)
from app.integrations.topic_models import (
    ConversationTopic as Topic,
)
from app.integrations.topic_models import (
    MaxAction,
    MaxRevision,
    SupportQueue,
)
from app.integrations.topic_models import (
    SupportTicket as Ticket,
)
from app.integrations.topics import (
    aware,
    bot_reply,
    clear_review_access,
    notify_topic,
    open_ticket,
    ticket_for,
    ticket_notice,
)
from app.models import ActivityEvent, Contact, Deal, DealContact, Stage, StageType, utcnow
from app.services.events import record_domain_event


async def make_topic(
    db: AsyncSession,
    chat: Conversation,
    kind: str,
    *,
    deal_id: UUID | None = None,
    assignee: UUID | None = None,
    at: datetime | None = None,
) -> Topic:
    topic = Topic(
        workspace_id=chat.workspace_id,
        conversation_id=chat.id,
        kind=kind,
        deal_id=deal_id,
        assignee_id=assignee,
        last_message_at=at or utcnow(),
    )
    db.add(topic)
    await db.flush()
    return topic


async def migrate_connection(db: AsyncSession, connection: ChannelConnection) -> None:
    """Recover provenance per message on opt-in. Never guess from the current deal."""
    chats = await db.scalars(
        sa.select(Conversation)
        .where(
            Conversation.workspace_id == connection.workspace_id,
            Conversation.channel_connection_id == connection.id,
        )
        .with_for_update()
    )
    for chat in chats:
        messages = list(
            await db.scalars(
                sa.select(Message)
                .where(
                    Message.conversation_id == chat.id,
                    Message.workspace_id == chat.workspace_id,
                    Message.topic_id.is_(None),
                )
                .order_by(Message.created_at)
                .with_for_update()
            )
        )
        if any(m.status in (MessageStatus.queued, MessageStatus.sending) for m in messages):
            raise HTTPException(409, "Дождитесь завершения исходящих сообщений MAX")
        chat.deal_id = None
        if not messages:
            continue
        ids = [m.id for m in messages]
        links: dict[UUID, set[UUID]] = {}
        rows = await db.execute(
            sa.select(ActivityEvent.entity_id, ActivityEvent.payload)
            .join(Message, Message.id == ActivityEvent.entity_id)
            .where(
                ActivityEvent.workspace_id == chat.workspace_id,
                Message.conversation_id == chat.id,
                ActivityEvent.entity_type == "message",
                ActivityEvent.event_type.in_(
                    ["message.inbound.received", "message.outbound.queued"]
                ),
            )
        )
        for mid, payload in rows:
            if not isinstance(mid, UUID) or not isinstance(payload, dict):
                continue
            try:
                links.setdefault(mid, set()).add(UUID(str(payload["deal_id"])))
            except (KeyError, ValueError, TypeError):
                continue
        deals = set(
            await db.scalars(
                sa.select(Deal.id).where(
                    Deal.workspace_id == chat.workspace_id,
                    Deal.deleted_at.is_(None),
                    Deal.id.in_({k for group in links.values() for k in group}),
                )
            )
        )
        by_deal: dict[UUID | None, Topic] = {}
        for msg in messages:
            options = links.get(msg.id, set())
            target = next(iter(options)) if len(options) == 1 and options <= deals else None
            if target not in by_deal:
                by_deal[target] = await make_topic(
                    db,
                    chat,
                    "sale" if target else "review",
                    deal_id=target,
                    assignee=None if target else connection.default_assignee_id,
                )
            topic = by_deal[target]
            msg.topic_id = topic.id
            topic.last_message_at = msg.created_at
            msg.metadata_json = {"channel": "max", "imported": True}
        files = await db.scalars(
            sa.select(Attachment)
            .join(Message, Message.id == Attachment.message_id)
            .where(Message.conversation_id == chat.id, Attachment.workspace_id == chat.workspace_id)
        )
        by_id = dict(zip(ids, messages, strict=True))
        for file in files:
            if file.message_id in by_id:
                await register_outbound(db, by_id[file.message_id], file)
    await db.flush()


async def bind_contact(db: AsyncSession, chat: Conversation, contact: Contact) -> None:
    sender = str(chat.participant.get("recipient_id") or "")
    if (
        not sender
        or chat.workspace_id != contact.workspace_id
        or (chat.contact_id and chat.contact_id != contact.id)
    ):
        raise HTTPException(409, "Проверьте привязку клиента")
    current = await db.scalar(
        sa.select(ExternalIdentity).where(
            ExternalIdentity.workspace_id == chat.workspace_id,
            ExternalIdentity.provider == "max",
            ExternalIdentity.connection_scope == str(chat.channel_connection_id),
            ExternalIdentity.external_user_id == sender,
        )
    )
    if current and current.contact_id != contact.id:
        raise HTTPException(409, "Профиль уже связан с другим контактом")
    if not current:
        db.add(
            ExternalIdentity(
                workspace_id=chat.workspace_id,
                contact_id=contact.id,
                channel_connection_id=chat.channel_connection_id,
                provider="max",
                connection_scope=str(chat.channel_connection_id),
                external_user_id=sender,
            )
        )
    chat.contact_id = contact.id
    await db.flush()


async def sale_for(
    db: AsyncSession, chat: Conversation, channel: ChannelConnection, at: datetime
) -> Topic | None:
    if channel.settings["max_mode"] == "support":
        return None
    contact = await db.get(Contact, chat.contact_id) if chat.contact_id else None
    if not contact or contact.deleted_at or contact.workspace_id != chat.workspace_id:
        # Unknown customers are verified in the inbox before any record is linked.
        return None
    deals = list(
        await db.scalars(
            sa.select(Deal)
            .join(DealContact, DealContact.deal_id == Deal.id)
            .join(Stage, Stage.id == Deal.stage_id)
            .where(
                Deal.workspace_id == channel.workspace_id,
                Deal.deleted_at.is_(None),
                Deal.pipeline_id == channel.default_pipeline_id,
                Stage.stage_type == StageType.open,
                DealContact.contact_id == contact.id,
            )
            .limit(2)
        )
    )
    if len(deals) > 1:
        return None
    if not deals:
        route = await _connection_route(db, channel)
        deal = await _create_deal(
            db,
            workspace_id=chat.workspace_id,
            route=route,
            title=f"MAX · {contact.first_name}",
            contact=contact,
            custom_fields={},
        )
    else:
        deal = deals[0]
    return await db.scalar(
        sa.select(Topic)
        .where(
            Topic.conversation_id == chat.id, Topic.deal_id == deal.id, Topic.archived.is_(False)
        )
        .with_for_update()
    ) or await make_topic(db, chat, "sale", deal_id=deal.id, at=at)


async def active_topics(db: AsyncSession, chat: Conversation) -> list[Topic]:
    return list(
        await db.scalars(
            sa.select(Topic)
            .outerjoin(Ticket, Ticket.topic_id == Topic.id)
            .outerjoin(Deal, Deal.id == Topic.deal_id)
            .outerjoin(Stage, Stage.id == Deal.stage_id)
            .where(
                Topic.conversation_id == chat.id,
                Topic.archived.is_(False),
                sa.or_(
                    sa.and_(Topic.kind == "support", Ticket.status != "closed"),
                    sa.and_(
                        Topic.kind == "sale",
                        Deal.deleted_at.is_(None),
                        Stage.stage_type == StageType.open,
                    ),
                ),
            )
            .order_by(Topic.last_message_at.desc())
            .with_for_update(of=Topic)
        )
    )


async def menu(
    db: AsyncSession,
    chat: Conversation,
    channel: ChannelConnection,
    *,
    pending: Topic | None = None,
    callback: str | None = None,
    previous: Ticket | None = None,
) -> None:
    home = await db.scalar(
        sa.select(Topic).where(Topic.conversation_id == chat.id, Topic.kind == "menu")
    )
    if not home:
        home = await make_topic(db, chat, "menu")
    options: list[tuple[str, dict[str, Any]]] = []
    if channel.settings["max_mode"] != "support":
        options.append(("Покупка и заказ", {"intent": "sale"}))
    if channel.settings["max_mode"] != "sales":
        tickets = await db.execute(
            sa.select(Ticket.number, Ticket.topic_id)
            .join(Topic, Topic.id == Ticket.topic_id)
            .where(Topic.conversation_id == chat.id, Ticket.status != "closed")
            .order_by(Ticket.updated_at.desc())
            .limit(8)
        )
        for number, topic_id in tickets:
            options.append((f"Заявка №{number}", {"topic": str(topic_id)}))
        options.append(
            (
                "Новая заявка в поддержку",
                {"intent": "support", "previous": str(previous.id) if previous else None},
            )
        )
    for _, choice in options:
        choice["pending"] = str(pending.id) if pending else None
        choice["generation"] = chat.participant.get("generation", 0)
    body = (
        "К какой теме добавить сообщение?"
        if pending
        else "Здравствуйте! Выберите тему или отправьте сообщение. Для смены темы напишите /menu."
    )
    await bot_reply(db, home, body, options=options, callback_id=callback)


async def continue_ticket(db: AsyncSession, ticket: Ticket) -> None:
    if ticket.status in ("resolved", "waiting"):
        ticket.status = "in_progress" if ticket.assignee_id else "new"
        ticket.resolved_at = ticket.close_after = None
        ticket.result = None
    ticket.version += 1
    await ticket_notice(db, ticket, "Сообщение клиента", f"update:{ticket.version}")


def remember(
    chat: Conversation,
    at: datetime,
    *,
    topic: Topic | None = None,
    intent: str | None = None,
    previous: str | None = None,
) -> None:
    prior = chat.participant.get("choice") or {}
    if prior.get("at") and aware(at) < datetime.fromisoformat(prior["at"]):
        return
    chat.participant = {
        **chat.participant,
        "choice": {
            "topic": str(topic.id) if topic else None,
            "intent": intent,
            "at": aware(at).isoformat(),
            "previous": previous,
        },
    }


async def support_queue(db: AsyncSession, channel: ChannelConnection) -> SupportQueue | None:
    try:
        queue_id = UUID(str(channel.settings.get("max_queue_id")))
    except ValueError:
        return None
    return (
        await db.scalars(
            sa.select(SupportQueue).where(
                SupportQueue.id == queue_id, SupportQueue.workspace_id == channel.workspace_id
            )
        )
    ).one_or_none()


async def attachment_title(db: AsyncSession, message: Message) -> str:
    from app.integrations.max_media_models import MaxMedia

    audio = await db.scalar(
        sa.select(MaxMedia.id)
        .where(MaxMedia.message_id == message.id, MaxMedia.kind == "audio")
        .limit(1)
    )
    return "Аудио от клиента" if audio else "Вложение от клиента"


async def handle_choice(
    db: AsyncSession,
    chat: Conversation,
    channel: ChannelConnection,
    update: Update,
    active: list[Topic],
    review: Topic | None,
) -> None:
    callback = str(update.metadata["callback_id"])
    key = hashlib.sha256(str(update.metadata.get("payload", "")).encode()).hexdigest()
    action = await db.scalar(
        sa.select(MaxAction)
        .where(
            MaxAction.conversation_id == chat.id,
            MaxAction.workspace_id == chat.workspace_id,
            MaxAction.token_hash == key,
            MaxAction.expires_at > utcnow(),
        )
        .with_for_update()
    )
    if not action:
        await menu(db, chat, channel, pending=review, callback=callback)
        return
    data = action.data
    await db.delete(action)
    dest = next((t for t in active if str(t.id) == data.get("topic")), None)
    intent = data.get("intent")
    if data.get("resolution"):
        ticket = await ticket_for(db, dest, lock=True) if dest else None
        if (
            not ticket
            or not dest
            or ticket.status != "resolved"
            or ticket.version != data["version"]
        ):
            await menu(db, chat, channel, pending=review, callback=callback)
            return
        if data["resolution"] == "close":
            ticket.closed_at = utcnow()
            ticket.status = "closed"
            ticket.version += 1
            text = f"Заявка №{ticket.number} закрыта."
        else:
            await continue_ticket(db, ticket)
            remember(chat, update.occurred_at, topic=dest)
            text = f"Продолжаем работу по заявке №{ticket.number}."
        await bot_reply(db, dest, text, callback_id=callback)
        return
    if intent == "new":
        remember(chat, update.occurred_at, intent="new")
    if (
        (data.get("pending") and (not review or data["pending"] != str(review.id)))
        or (review and not data.get("pending"))
        or ("generation" in data and data["generation"] != chat.participant.get("generation", 0))
        or (not dest and not intent)
        or intent == "new"
    ):
        await menu(db, chat, channel, pending=review, callback=callback)
        return
    if not review:
        remember(chat, update.occurred_at, topic=dest, intent=intent, previous=data.get("previous"))
        home = await db.scalar(
            sa.select(Topic).where(Topic.conversation_id == chat.id, Topic.kind == "menu")
        )
        await bot_reply(
            db,
            dest or home or await make_topic(db, chat, "menu"),
            "Опишите вопрос. Можно отправить голосовое, фото или документ.",
            callback_id=callback,
        )
        return
    incoming = list(
        await db.scalars(
            sa.select(Message)
            .where(Message.topic_id == review.id, Message.direction == MessageDirection.inbound)
            .order_by(Message.created_at)
            .with_for_update()
        )
    )
    if not incoming:
        remember(chat, update.occurred_at, intent=intent, topic=dest)
        await bot_reply(db, review, "Напишите вопрос, чтобы продолжить.", callback_id=callback)
        return
    start = incoming[0].received_at or incoming[0].created_at
    if intent == "support" and (queue := await support_queue(db, channel)):
        await open_ticket(
            db,
            review,
            queue,
            incoming[0].body or await attachment_title(db, incoming[0]),
            start,
            previous=UUID(data["previous"]) if data.get("previous") else None,
            callback_id=callback,
        )
        remember(chat, update.occurred_at, topic=review)
        return
    if intent == "sale":
        dest = await sale_for(db, chat, channel, start)
    if not dest:
        chat.participant = {**chat.participant, "manual_review": str(review.id)}
        await bot_reply(
            db, review, "Передали вопрос сотруднику для уточнения.", callback_id=callback
        )
        return
    for msg in incoming:
        msg.topic_id = dest.id
        if dest.kind == "sale" and not msg.metadata_json.get("removed"):
            await account_sale_message(db, dest, msg)
    await clear_review_access(db, review)
    review.archived = True
    review.version += 1
    dest.last_message_at = max(aware(review.last_message_at), aware(dest.last_message_at))
    dest.version += 1
    if ticket := await ticket_for(db, dest, lock=True):
        await continue_ticket(db, ticket)
    remember(chat, update.occurred_at, topic=dest)
    await notify_topic(db, review.id)
    await bot_reply(db, dest, "Сообщение добавлено в выбранную тему.", callback_id=callback)


async def account_sale_message(db: AsyncSession, target: Topic, msg: Message) -> None:
    at = aware(msg.received_at or msg.created_at)
    deal = await db.get(Deal, target.deal_id, with_for_update=True)
    if deal and at > aware(deal.last_activity_at):
        target.previous_activity_at = deal.last_activity_at
        deal.last_activity_at = at
        deal.version += 1
    record_domain_event(
        db,
        workspace_id=target.workspace_id,
        event_type="message.inbound.received",
        entity_type="message",
        entity_id=msg.id,
        actor_id=None,
        payload={"deal_id": str(target.deal_id)},
    )


async def apply_revision(
    db: AsyncSession,
    chat: Conversation,
    channel: ChannelConnection,
    update: Update,
    event: InboundEvent,
    msg: Message | None,
) -> bool:
    kind = update.metadata.get("update_type")
    if kind not in ("message_created", "message_removed", "message_edited"):
        return False
    rev = await db.scalar(
        sa.select(MaxRevision)
        .where(MaxRevision.connection_id == channel.id, MaxRevision.mid == update.message_id)
        .with_for_update()
    )
    if rev and (rev.removed or aware(rev.occurred_at) >= aware(update.occurred_at)):
        return True
    if kind == "message_created":
        return msg is not None
    if msg and (msg.direction != MessageDirection.inbound or msg.conversation_id != chat.id):
        return True
    if not rev:
        rev = MaxRevision(
            connection_id=channel.id, workspace_id=chat.workspace_id, mid=update.message_id
        )
        db.add(rev)
    rev.occurred_at = update.occurred_at
    rev.removed = kind == "message_removed"
    if msg:
        if msg.topic_id:
            topic = await db.get(Topic, msg.topic_id, with_for_update=True)
            if topic:
                topic.version += 1
                ticket = await ticket_for(db, topic, lock=True)
                if ticket:
                    ticket.version += 1
                    first = await db.scalar(
                        sa.select(Message.id)
                        .where(
                            Message.topic_id == topic.id,
                            Message.direction == MessageDirection.inbound,
                        )
                        .order_by(Message.created_at, Message.id)
                        .limit(1)
                    )
                    if first == msg.id and ticket.title == msg.body.strip()[:240]:
                        ticket.title = (
                            "Обращение из MAX"
                            if rev.removed
                            else update.text.strip()[:240] or "Вложение от клиента"
                        )
        await clear_media(db, msg)
        msg.body = "" if rev.removed else update.text
        msg.metadata_json = {"channel": "max", "edited": not rev.removed, "removed": rev.removed}
        if not rev.removed:
            await register_media(db, msg, update, channel, event=event)
        if msg.topic_id:
            await notify_topic(db, msg.topic_id)
        return True
    return rev.removed


async def route_max(
    db: AsyncSession, event: InboundEvent, channel: ChannelConnection, update: Update
) -> None:
    if event.workspace_id != channel.workspace_id or event.channel_connection_id != channel.id:
        raise PermissionError("invalid MAX scope")
    # Serialize concurrent first messages for one sender without a lock on all incoming chats.
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(
            sa.select(
                sa.func.pg_advisory_xact_lock(
                    sa.func.hashtextextended(
                        f"{channel.id}:{update.sender_id or update.thread_id}", 0
                    )
                )
            )
        )
    at = aware(update.occurred_at)
    chat = await db.scalar(
        sa.select(Conversation)
        .where(
            Conversation.workspace_id == channel.workspace_id,
            Conversation.channel_connection_id == channel.id,
            Conversation.external_thread_id == update.thread_id,
        )
        .with_for_update()
    )
    kind = update.metadata.get("update_type", "message_created")
    if not chat and update.sender_id:
        fallback = "user:" + update.sender_id
        other = sa.select(Conversation).where(
            Conversation.workspace_id == channel.workspace_id,
            Conversation.channel_connection_id == channel.id,
            Conversation.participant["recipient_id"].as_string() == update.sender_id,
        )
        if update.thread_id != fallback:
            other = other.where(Conversation.external_thread_id == fallback)
        chat = await db.scalar(other.with_for_update())
        if chat and update.thread_id != fallback:
            chat.external_thread_id = update.thread_id
    if not chat:
        if not update.sender_id:
            return
        identity = await match_external_identity(
            db,
            workspace_id=channel.workspace_id,
            provider="max",
            external_user_id=update.sender_id,
            channel_connection_id=channel.id,
        )
        chat = Conversation(
            workspace_id=channel.workspace_id,
            channel_connection_id=channel.id,
            external_thread_id=update.thread_id,
            contact_id=identity.contact_id,
            participant={
                "recipient_id": update.sender_id,
                "display_name": update.sender_display_name,
            },
        )
        db.add(chat)
        await db.flush()
    if update.sender_id and str(chat.participant.get("recipient_id")) != update.sender_id:
        raise ValueError("MAX participant mismatch")
    if kind in ("bot_started", "bot_stopped", "dialog_removed", "dialog_cleared"):
        if float(chat.participant.get("last_control", 0)) > at.timestamp():
            return
        chat.participant = {
            **chat.participant,
            "last_control": at.timestamp(),
            "choice": {},
            "generation": chat.participant.get("generation", 0) + 1,
        }
        await db.execute(sa.delete(MaxAction).where(MaxAction.conversation_id == chat.id))
        if kind != "dialog_cleared":
            chat.status = (
                ConversationStatus.active if kind == "bot_started" else ConversationStatus.closed
            )
        if chat.status == ConversationStatus.closed:
            await db.execute(
                sa.update(Message)
                .where(Message.conversation_id == chat.id, Message.status == MessageStatus.queued)
                .values(status=MessageStatus.failed, last_error="Клиент остановил бота")
            )
        if kind == "bot_started":
            from app.integrations.max_transport_invites import accept_invite

            if await accept_invite(db, chat, channel, update):
                return
            await menu(db, chat, channel)
        return
    msg = await db.scalar(
        sa.select(Message)
        .where(Message.conversation_id == chat.id, Message.provider_message_id == update.message_id)
        .with_for_update()
    )
    if await apply_revision(db, chat, channel, update, event, msg):
        return
    active = await active_topics(db, chat)
    review = await db.scalar(
        sa.select(Topic)
        .where(Topic.conversation_id == chat.id, Topic.kind == "review", Topic.archived.is_(False))
        .order_by(Topic.created_at.desc())
        .with_for_update()
    )
    if kind == "message_callback":
        if chat.status == ConversationStatus.active:
            await handle_choice(db, chat, channel, update, active, review)
        return
    if kind not in ("message_created", "message_edited"):
        return
    if (
        kind == "message_created"
        and not update.attachments
        and not update.reply_to_message_id
        and update.text.strip().casefold() in ("/menu", "/start")
        and chat.status == ConversationStatus.active
    ):
        remember(chat, at, intent="new")
        await menu(db, chat, channel, pending=review)
        return
    reply = (
        await db.scalar(
            sa.select(Message).where(
                Message.conversation_id == chat.id,
                Message.provider_message_id == update.reply_to_message_id,
            )
        )
        if update.reply_to_message_id
        else None
    )
    choice = chat.participant.get("choice") or {}
    delta = at - datetime.fromisoformat(choice["at"]) if choice.get("at") else timedelta(days=1)
    if not timedelta(0) <= delta <= timedelta(minutes=2 if choice.get("topic") else 30):
        choice = {}
    target = next((t for t in active if str(t.id) == choice.get("topic")), None)
    prior = None
    mode = channel.settings["max_mode"]
    intent = choice.get("intent")
    if update.reply_to_message_id:
        cited = next((t for t in active if reply and reply.topic_id == t.id), None)
        if reply and not cited:
            prior = await db.scalar(
                sa.select(Ticket).where(
                    Ticket.topic_id == reply.topic_id, Ticket.status == "closed"
                )
            )
        target = cited if not intent and (not target or target == cited) else None
        intent = None
    elif not target and not review and not intent:
        if len(active) == 1 and timedelta(0) <= at - aware(active[0].last_message_at) <= timedelta(
            minutes=30
        ):
            target = active[0]
        elif not active and mode != "mixed":
            intent = mode if mode == "support" else "sale"
    if intent == "sale":
        target = await sale_for(db, chat, channel, at)
    if intent == "support" and (queue := await support_queue(db, channel)):
        target = await make_topic(db, chat, "support", at=at)
        title = update.text or (
            "Аудио от клиента"
            if any(a.provider_type == "audio" for a in update.attachments)
            else "Вложение от клиента"
        )
        await open_ticket(
            db,
            target,
            queue,
            title,
            at,
            callback_id=None,
            previous=UUID(choice["previous"]) if choice.get("previous") else None,
        )
    elif target and (ticket := await ticket_for(db, target, lock=True)):
        await continue_ticket(db, ticket)
    if not target:
        target = review or await make_topic(
            db, chat, "review", at=at, assignee=channel.default_assignee_id
        )
    if choice and target.kind != "review":
        remember(chat, at, topic=target)
    elif intent or update.reply_to_message_id:
        remember(chat, at)
    chat.last_message_at = max(at, aware(chat.last_message_at)) if chat.last_message_at else at
    chat.version += 1
    target.last_message_at = max(at, aware(target.last_message_at))
    target.version += 1
    new = Message(
        workspace_id=channel.workspace_id,
        conversation_id=chat.id,
        topic_id=target.id,
        provider_message_id=update.message_id,
        sender_external_id=update.sender_id,
        direction=MessageDirection.inbound,
        status=MessageStatus.received,
        body=update.text,
        reply_to_id=reply.id if reply and reply.topic_id == target.id else None,
        metadata_json={"channel": "max", "edited": kind == "message_edited"},
        received_at=at,
    )
    db.add(new)
    await db.flush()
    await register_media(db, new, update, channel, event=event)
    if target.kind == "sale":
        await account_sale_message(db, target, new)
    if target.kind == "review" and not review and chat.status == ConversationStatus.active:
        if intent == "sale":
            await bot_reply(db, target, "Передали вопрос сотруднику для уточнения.")
        else:
            await menu(db, chat, channel, pending=target, previous=prior)
    await notify_topic(db, target.id)
