"""Queue membership, protected support inbox and explicit ticket transitions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.integrations.models import ChannelConnection, ChannelKind, Conversation, Message
from app.integrations.topic_api import (
    Priority,
    Versioned,
    cursor_filter,
    linked_deal,
    locked_origin,
    read_position,
    unread_messages,
)
from app.integrations.topic_models import ConversationTopic as Topic
from app.integrations.topic_models import QueueMember, SupportQueue, TicketNote, TopicRead
from app.integrations.topic_models import SupportTicket as Ticket
from app.integrations.topics import (
    conflict,
    enqueue,
    make_buttons,
    notify_topic,
    queue_message,
    ticket_access,
    ticket_notice,
)
from app.models import Contact, Deal, Membership, Role, User, utcnow
from app.pagination import decode_cursor, encode_cursor
from app.security import AuthContext, CurrentAdmin, CurrentMutationUser, CurrentUser
from app.services.access import contact_access_condition, deal_access_condition
from app.services.data_access import enforce_cursor_page_budget
from app.services.events import record_access_change, record_audit_event

router = APIRouter(tags=["support"])


class Member(BaseModel):
    user_id: UUID
    role: Literal["dispatcher", "agent", "duty"]


class QueueSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    members: list[Member] = Field(min_length=1, max_length=500)
    sla_minutes: dict[Priority, int]
    close_hours: int = Field(ge=1, le=8760)


class EditQueue(QueueSettings, Versioned):
    pass


class EditTicket(Versioned):
    title: str | None = Field(None, min_length=1, max_length=240)
    assignee_id: UUID | None = None
    queue_id: UUID | None = None
    deal_id: UUID | None = None
    priority: Priority | None = None
    status: Literal["in_progress", "waiting", "closed"] | None = None
    reason: str | None = Field(None, min_length=1, max_length=240)


class Note(Versioned):
    body: str = Field(min_length=1, max_length=4000)


class Resolution(Note):
    result: str = Field(min_length=1, max_length=500)
    client_key: str = Field(min_length=1, max_length=120)


def queue_info(queue: SupportQueue, members: list[Any]) -> dict[str, Any]:
    return dict(
        id=queue.id,
        version=queue.version,
        name=queue.name,
        sla_minutes=queue.sla_minutes,
        close_hours=queue.close_hours,
        members=[dict(user_id=m.user_id, role=m.role) for m in members],
    )


@router.get("/support/queues")
async def queue_names(
    context: CurrentUser, db: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    ws = context.workspace_id
    roles = {
        key: role
        for key, role in await db.execute(
            sa.select(QueueMember.queue_id, QueueMember.role).where(
                QueueMember.workspace_id == ws, QueueMember.user_id == context.user_id
            )
        )
    }
    stmt = sa.select(SupportQueue).where(SupportQueue.workspace_id == ws)
    if context.role == Role.employee:
        destinations = set(roles)
        queue_id: str | None
        for queue_id in await db.scalars(
            sa.select(ChannelConnection.settings["max_queue_id"].as_string()).where(
                ChannelConnection.workspace_id == ws, ChannelConnection.kind == ChannelKind.max
            )
        ):
            if queue_id:
                try:
                    destinations.add(UUID(str(queue_id)))
                except ValueError:
                    continue
        stmt = stmt.where(SupportQueue.id.in_(destinations))
    rows = await db.scalars(stmt.order_by(SupportQueue.name))
    return {
        "items": [
            dict(id=q.id, name=q.name, can_manage=roles.get(q.id) == "dispatcher") for q in rows
        ]
    }


@router.get("/admin/support/queues")
async def queues(context: CurrentAdmin, db: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    rows = await db.scalars(
        sa.select(SupportQueue)
        .where(SupportQueue.workspace_id == context.workspace_id)
        .order_by(SupportQueue.name)
    )
    members: dict[UUID, list[Any]] = {}
    for m in await db.scalars(
        sa.select(QueueMember).where(QueueMember.workspace_id == context.workspace_id)
    ):
        members.setdefault(m.queue_id, []).append(m)
    return {"items": [queue_info(q, members.get(q.id, [])) for q in rows]}


async def save_queue(
    db: AsyncSession, context: AuthContext, payload: QueueSettings, queue: SupportQueue
) -> dict[str, Any]:
    ws = context.workspace_id
    ids = {m.user_id for m in payload.members}
    if (
        len(ids) != len(payload.members)
        or not any(m.role == "dispatcher" for m in payload.members)
        or len(payload.sla_minutes) != 4
        or any(not 1 <= n <= 525600 for n in payload.sla_minutes.values())
    ):
        raise HTTPException(422, "Проверьте участников, диспетчера и сроки ответа")
    valid = set(
        await db.scalars(
            sa.select(Membership.user_id)
            .join(User, User.id == Membership.user_id)
            .where(Membership.workspace_id == ws, Membership.user_id.in_(ids), User.is_active)
        )
    )
    if valid != ids:
        raise HTTPException(422, "Сотрудник недоступен")
    queue.name = payload.name
    queue.sla_minutes = {key: value for key, value in payload.sla_minutes.items()}
    queue.close_hours = payload.close_hours
    db.add(queue)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise HTTPException(409, "Очередь с таким именем уже есть") from exc
    old = {
        m.user_id: m.role
        for m in await db.scalars(
            sa.select(QueueMember).where(
                QueueMember.queue_id == queue.id, QueueMember.workspace_id == ws
            )
        )
    }
    await db.execute(sa.delete(QueueMember).where(QueueMember.queue_id == queue.id))
    for entry in payload.members:
        db.add(
            QueueMember(workspace_id=ws, queue_id=queue.id, user_id=entry.user_id, role=entry.role)
        )
    await db.flush()
    if removed := old.keys() - ids:
        for ticket in await db.scalars(
            sa.select(Ticket)
            .where(
                Ticket.workspace_id == ws,
                Ticket.queue_id == queue.id,
                Ticket.assignee_id.in_(removed),
                Ticket.status != "closed",
            )
            .with_for_update()
        ):
            ticket.assignee_id = None
            ticket.status = "new"
            ticket.resolved_at = ticket.close_after = None
            ticket.version += 1
            await ticket_notice(db, ticket, "Нужен исполнитель", f"queue:{ticket.version}")
            await notify_topic(db, ticket.topic_id)
    record_access_change(db, workspace_id=ws, recipient_ids={*old, *ids}, resource="topic")
    record_audit_event(
        db,
        workspace_id=ws,
        actor_id=context.user_id,
        event_type="support.queue.saved",
        entity_type="support_queue",
        entity_id=queue.id,
    )
    result = queue_info(queue, list(payload.members))
    await db.commit()
    return result


@router.post("/admin/support/queues", status_code=201)
async def create_queue(
    payload: QueueSettings, context: CurrentAdmin, db: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    return await save_queue(db, context, payload, SupportQueue(workspace_id=context.workspace_id))


@router.patch("/admin/support/queues/{queue_id}")
async def edit_queue(
    queue_id: UUID,
    payload: EditQueue,
    context: CurrentAdmin,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    queue = await db.scalar(
        sa.select(SupportQueue)
        .where(SupportQueue.id == queue_id, SupportQueue.workspace_id == context.workspace_id)
        .with_for_update()
    )
    if not queue:
        raise HTTPException(404, "Очередь не найдена")
    if queue.version != payload.expected_version:
        raise conflict()
    queue.version += 1
    return await save_queue(db, context, payload, queue)


def ticket_query(context: AuthContext) -> Any:
    ws = context.workspace_id
    return (
        sa.select(
            Ticket,
            Topic,
            SupportQueue,
            QueueMember.role,
            User.full_name,
            Contact,
            Deal,
            Conversation.participant,
            unread_messages(),
        )
        .select_from(Ticket)
        .join(Topic, Topic.id == Ticket.topic_id)
        .outerjoin(TopicRead, read_position(context))
        .join(Conversation, Conversation.id == Topic.conversation_id)
        .join(SupportQueue, SupportQueue.id == Ticket.queue_id)
        .join(
            QueueMember,
            sa.and_(
                QueueMember.queue_id == Ticket.queue_id,
                QueueMember.workspace_id == ws,
                QueueMember.user_id == context.user_id,
            ),
        )
        .outerjoin(User, User.id == Ticket.assignee_id)
        .outerjoin(
            Contact,
            sa.and_(
                Contact.id == Conversation.contact_id,
                Contact.deleted_at.is_(None),
                Contact.workspace_id == ws,
                contact_access_condition(context),
            ),
        )
        .outerjoin(
            Deal,
            sa.and_(
                Deal.id == Ticket.deal_id,
                Deal.workspace_id == ws,
                Deal.deleted_at.is_(None),
                deal_access_condition(context),
            ),
        )
        .where(
            Topic.workspace_id == ws,
            Topic.archived.is_(False),
            Conversation.workspace_id == ws,
            SupportQueue.workspace_id == ws,
            ticket_access(ws, context.user_id, list_free=True),
        )
    )


def ticket_item(row: Any, context: AuthContext) -> dict[str, Any]:
    ticket, topic, queue, role, agent, contact, deal, participant, unread = row
    manage = role == "dispatcher"
    mine = ticket.assignee_id == context.user_id
    visible = mine or manage
    name = (
        f"{contact.first_name} {contact.last_name}".strip()
        if contact
        else participant.get("display_name") or "Клиент MAX"
    )
    return dict(
        id=ticket.id,
        number=ticket.number,
        title=ticket.title if visible else "Новая заявка",
        unread=unread if visible else 0,
        topic_id=topic.id,
        queue_id=queue.id,
        queue_name=queue.name,
        display_name=name if visible else "Клиент MAX",
        contact_id=contact.id if contact and visible else None,
        deal_id=deal.id if deal and visible else None,
        deal_title=deal.title if deal and visible else None,
        status=ticket.status,
        priority=ticket.priority,
        assignee_id=ticket.assignee_id,
        assignee_name=agent,
        can_manage=manage,
        can_reply=mine and ticket.status != "closed",
        can_claim=ticket.assignee_id is None
        and ticket.status == "new"
        and role in ("dispatcher", "duty"),
        version=ticket.version,
        created_at=ticket.opened_at,
        first_response_due_at=ticket.first_response_due_at,
        first_response_at=ticket.first_response_at,
        last_message_at=topic.last_message_at,
        notes=[],
        members=[],
    )


@router.get("/tickets")
async def inbox(
    context: CurrentUser,
    db: AsyncSession = Depends(get_session),
    status: Literal["new", "in_progress", "waiting", "resolved", "closed", "open", "all"] = "open",
    priority: Priority | None = None,
    scope: Literal["all", "mine", "unassigned", "unread"] = "all",
    sort: Literal["due", "reverse", "recent"] = "recent",
    q: str = Query("", max_length=120),
    queue_id: UUID | None = None,
    deal_id: UUID | None = None,
    contact_id: UUID | None = None,
    cursor: str | None = None,
    limit: int = Query(40, ge=1, le=100),
) -> dict[str, Any]:
    await enforce_cursor_page_budget(
        db,
        workspace_id=context.workspace_id,
        user_id=context.user_id,
        resource="tickets",
        cursor=cursor,
    )
    stmt = ticket_query(context)
    if status == "open":
        stmt = stmt.where(Ticket.status.in_(["new", "in_progress", "waiting"]))
    elif status != "all":
        stmt = stmt.where(Ticket.status == status)
    if priority:
        stmt = stmt.where(Ticket.priority == priority)
    if scope == "mine":
        stmt = stmt.where(Ticket.assignee_id == context.user_id)
    if scope == "unassigned":
        stmt = stmt.where(Ticket.assignee_id.is_(None))
    if queue_id:
        stmt = stmt.where(Ticket.queue_id == queue_id)
    if deal_id or contact_id or q or scope == "unread":
        stmt = stmt.where(ticket_access(context.workspace_id, context.user_id))
    if scope == "unread":
        stmt = stmt.where(unread_messages() > 0)
    if deal_id:
        stmt = stmt.where(Deal.id == deal_id)
    if contact_id:
        stmt = stmt.where(Contact.id == contact_id)
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(
            sa.or_(
                Ticket.title.ilike(pattern),
                Contact.first_name.ilike(pattern),
                Contact.last_name.ilike(pattern),
                Conversation.participant["display_name"].as_string().ilike(pattern),
                sa.cast(Ticket.number, sa.String) == q.lstrip("№").strip(),
            )
        )
    ordering: Any = Topic.last_message_at
    if sort != "recent":
        ordering = sa.case(
            (Ticket.first_response_at.is_not(None), datetime(9999, 1, 1, tzinfo=UTC)),
            else_=Ticket.first_response_due_at,
        )
    if sort == "due":
        marker = decode_cursor(cursor)
        if marker:
            stmt = stmt.where(
                sa.or_(
                    ordering > marker.created_at,
                    sa.and_(ordering == marker.created_at, Ticket.id > marker.entity_id),
                )
            )
        stmt = stmt.order_by(ordering, Ticket.id)
    else:
        stmt = stmt.where(cursor_filter(cursor, ordering, Ticket.id)).order_by(
            ordering.desc(), Ticket.id.desc()
        )
    rows = (await db.execute(stmt.add_columns(ordering).limit(limit + 1))).all()
    return {
        "items": [ticket_item(r[:-1], context) for r in rows[:limit]],
        "next_cursor": encode_cursor(rows[limit - 1][-1], rows[limit - 1][0].id)
        if len(rows) > limit
        else None,
    }


def valid_members(ws: UUID, queue_id: UUID) -> Any:
    return (
        sa.select(User.id, User.full_name)
        .join(QueueMember, QueueMember.user_id == User.id)
        .join(Membership, Membership.user_id == User.id)
        .where(
            Membership.workspace_id == ws,
            QueueMember.workspace_id == ws,
            QueueMember.queue_id == queue_id,
            User.is_active,
        )
    )


@router.get("/tickets/{ticket_id}")
async def detail(
    ticket_id: UUID, context: CurrentUser, db: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    row = (await db.execute(ticket_query(context).where(Ticket.id == ticket_id))).one_or_none()
    if not row:
        raise HTTPException(404, "Заявка не найдена")
    item = ticket_item(row, context)
    if item["can_manage"]:
        item["members"] = [
            dict(user_id=user_id, name=name)
            for user_id, name in (
                await db.execute(
                    valid_members(context.workspace_id, item["queue_id"]).order_by(User.full_name)
                )
            )
        ]
    if item["can_manage"] or item["assignee_id"] == context.user_id:
        notes = await db.execute(
            sa.select(TicketNote, User.full_name)
            .join(User, User.id == TicketNote.author_id)
            .where(
                TicketNote.workspace_id == context.workspace_id, TicketNote.ticket_id == ticket_id
            )
            .order_by(TicketNote.created_at)
        )
        item["notes"] = [
            dict(id=note.id, created_at=note.created_at, body=note.body, author_name=name)
            for note, name in notes
        ]
    return item


async def lock_ticket(
    db: AsyncSession, context: AuthContext, ticket_id: UUID, *, claim: bool = False
) -> tuple[Ticket, bool]:
    ws = context.workspace_id
    queue_id = await db.scalar(
        sa.select(Ticket.queue_id).where(
            Ticket.id == ticket_id, ticket_access(ws, context.user_id, list_free=claim)
        )
    )
    if queue_id:
        await db.scalar(
            sa.select(SupportQueue.id).where(SupportQueue.id == queue_id).with_for_update(read=True)
        )
    row = (
        await db.execute(
            sa.select(Ticket, QueueMember.role)
            .join(QueueMember, QueueMember.queue_id == Ticket.queue_id)
            .where(
                Ticket.id == ticket_id,
                Ticket.queue_id == queue_id,
                QueueMember.user_id == context.user_id,
                QueueMember.workspace_id == ws,
                ticket_access(ws, context.user_id, list_free=claim),
            )
            .with_for_update(of=Ticket)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not row:
        raise HTTPException(404, "Заявка не найдена")
    if row[0].status == "closed":
        raise HTTPException(409, "Заявка закрыта")
    return row[0], row[1] == "dispatcher"


async def finish(
    db: AsyncSession, context: AuthContext, ticket: Ticket, event: str
) -> dict[str, Any]:
    ticket.version += 1
    record_audit_event(
        db,
        workspace_id=ticket.workspace_id,
        actor_id=context.user_id,
        entity_type="ticket",
        entity_id=ticket.id,
        event_type="ticket." + event,
    )
    await notify_topic(db, ticket.topic_id)
    await db.flush()
    result = (
        await detail(ticket.id, context, db)
        if await db.scalar(
            sa.select(Ticket.id).where(
                Ticket.id == ticket.id, ticket_access(context.workspace_id, context.user_id)
            )
        )
        else {"moved": True}
    )
    await db.commit()
    return result


@router.post("/tickets/{ticket_id}/claim")
async def claim(
    ticket_id: UUID,
    payload: Versioned,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ticket, _ = await lock_ticket(db, context, ticket_id, claim=True)
    if ticket.version != payload.expected_version or ticket.assignee_id or ticket.status != "new":
        raise conflict()
    ticket.assignee_id = context.user_id
    ticket.status = "in_progress"
    return await finish(db, context, ticket, "claimed")


@router.post("/tickets/{ticket_id}/notes")
async def note(
    ticket_id: UUID,
    payload: Note,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ticket, _ = await lock_ticket(db, context, ticket_id)
    if ticket.version != payload.expected_version:
        raise conflict()
    db.add(
        TicketNote(
            workspace_id=context.workspace_id,
            ticket_id=ticket.id,
            author_id=context.user_id,
            body=payload.body,
        )
    )
    return await finish(db, context, ticket, "note")


@router.patch("/tickets/{ticket_id}")
async def edit(
    ticket_id: UUID,
    payload: EditTicket,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    chat = None
    ws = context.workspace_id
    if payload.deal_id:
        # Lock chat before ticket, just as on inbound processing.
        chat = await db.scalar(
            sa.select(Conversation)
            .join(Topic, Topic.conversation_id == Conversation.id)
            .join(Ticket, Ticket.topic_id == Topic.id)
            .where(
                Ticket.id == ticket_id,
                ticket_access(ws, context.user_id),
                Conversation.workspace_id == ws,
            )
            .with_for_update(of=Conversation)
        )
    ticket, manage = await lock_ticket(db, context, ticket_id)
    if ticket.version != payload.expected_version:
        raise conflict()
    if not manage and (
        payload.model_fields_set - {"expected_version", "status"} or payload.status == "closed"
    ):
        raise HTTPException(403, "Требуются права диспетчера")
    if payload.title:
        ticket.title = payload.title
    if "deal_id" in payload.model_fields_set:
        if payload.deal_id:
            if not chat:
                raise conflict()
            await linked_deal(db, context, chat, payload.deal_id)
        ticket.deal_id = payload.deal_id
    old_queue = ticket.queue_id
    old_agent = ticket.assignee_id
    queue = await db.scalar(
        sa.select(SupportQueue).where(
            SupportQueue.workspace_id == ws, SupportQueue.id == (payload.queue_id or old_queue)
        )
    )
    if not queue:
        raise HTTPException(404, "Очередь не найдена")
    if queue.id != old_queue and not await db.scalar(
        sa.select(QueueMember.id).where(
            QueueMember.workspace_id == ws,
            QueueMember.queue_id == queue.id,
            QueueMember.user_id == context.user_id,
            QueueMember.role == "dispatcher",
        )
    ):
        raise HTTPException(403, "Нужны права диспетчера принимающей очереди")
    ticket.queue_id = queue.id
    if payload.priority:
        ticket.priority = payload.priority
    if (old_queue != queue.id or payload.priority) and not ticket.first_response_at:
        ticket.first_response_due_at = min(
            ticket.first_response_due_at,
            ticket.opened_at + timedelta(minutes=queue.sla_minutes[ticket.priority]),
        )
    if old_queue != queue.id or "assignee_id" in payload.model_fields_set:
        if payload.assignee_id and (
            old_queue != queue.id
            or not await db.scalar(
                valid_members(ws, queue.id).where(User.id == payload.assignee_id)
            )
        ):
            raise HTTPException(422, "Выберите участника очереди")
        ticket.assignee_id = payload.assignee_id
        ticket.status = "in_progress" if ticket.assignee_id else "new"
        ticket.resolved_at = ticket.close_after = None
        former = set(
            await db.scalars(
                sa.select(QueueMember.user_id).where(QueueMember.queue_id == old_queue)
            )
        )
        record_access_change(
            db, workspace_id=ws, recipient_ids={old_agent, *former}, resource="topic"
        )
        await ticket_notice(db, ticket, "Изменено назначение", f"assigned:{ticket.version}")
    if payload.status:
        if payload.status == "closed":
            if not payload.reason:
                raise HTTPException(422, "Укажите причину закрытия")
            ticket.closed_at = utcnow()
            ticket.result = payload.reason
        elif not ticket.assignee_id or (
            payload.status == "waiting"
            and (not ticket.first_response_at or ticket.assignee_id != context.user_id)
        ):
            raise HTTPException(409, "Нужен исполнитель и ответ клиенту")
        ticket.status = payload.status
        ticket.close_after = ticket.resolved_at = None
    return await finish(db, context, ticket, "updated")


@router.post("/tickets/{ticket_id}/resolve", status_code=202)
async def resolve(
    ticket_id: UUID,
    payload: Resolution,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    topic_id = await db.scalar(
        sa.select(Ticket.topic_id).where(
            Ticket.id == ticket_id, ticket_access(context.workspace_id, context.user_id)
        )
    )
    if not topic_id:
        raise HTTPException(404, "Заявка не найдена")
    topic, _, _ = await locked_origin(db, context, topic_id)
    ticket, _manage = await lock_ticket(db, context, ticket_id)
    if ticket.assignee_id != context.user_id:
        raise HTTPException(403, "Ответить может только исполнитель")
    body = f"№{ticket.number} · Поддержка\n{payload.body}"
    prior = await db.scalar(
        sa.select(Message).where(
            Message.topic_id == topic.id, Message.client_key == payload.client_key
        )
    )
    if prior:
        if (
            prior.body != body
            or prior.metadata_json.get("result") != payload.result
            or prior.metadata_json.get("actor_id") != str(context.user_id)
        ):
            raise conflict()
        return await detail(ticket.id, context, db)
    if ticket.version != payload.expected_version or ticket.status == "resolved":
        raise conflict()
    hours = await db.scalar(
        sa.select(SupportQueue.close_hours).where(SupportQueue.id == ticket.queue_id)
    )
    # Confirmation is valid only after this version of the resolution has been sent.
    buttons = make_buttons(
        db,
        topic,
        [
            (label, dict(topic=str(topic.id), resolution=action, version=ticket.version + 2))
            for label, action in (("Вопрос решён", "close"), ("Нужна помощь", "reopen"))
        ],
        hours or 48,
    )
    message = queue_message(
        db,
        topic,
        body,
        actor_id=context.user_id,
        client_key=payload.client_key,
        extra={
            "resolve": True,
            "result": payload.result,
            "ticket_version": ticket.version + 1,
            "buttons": buttons,
        },
    )
    await enqueue(db, topic, message)
    return await finish(db, context, ticket, "resolution_queued")
