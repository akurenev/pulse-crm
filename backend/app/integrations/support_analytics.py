"""Queue-scoped support reporting. Aggregate in SQL, never fetch messages or ticket lists."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.integrations.models import Conversation
from app.integrations.topic_models import ConversationTopic as Topic
from app.integrations.topic_models import QueueMember, SupportQueue
from app.integrations.topic_models import SupportTicket as Ticket
from app.models import User, utcnow
from app.security import CurrentUser

router = APIRouter(tags=["support"])


@router.get("/support/analytics")
async def support_analytics(
    context: CurrentUser,
    db: AsyncSession = Depends(get_session),
    days: int = Query(7, ge=1, le=30),
    queue_id: UUID | None = None,
) -> dict[str, Any]:
    ws = context.workspace_id
    allowed = (
        sa.select(QueueMember.queue_id)
        .join(SupportQueue, SupportQueue.id == QueueMember.queue_id)
        .where(
            SupportQueue.workspace_id == ws,
            QueueMember.workspace_id == ws,
            QueueMember.user_id == context.user_id,
            QueueMember.role == "dispatcher",
        )
    )
    if queue_id is not None:
        allowed = allowed.where(QueueMember.queue_id == queue_id)
    if not await db.scalar(sa.select(allowed.exists())):
        raise HTTPException(403, "Аналитика доступна только диспетчерам своих очередей.")

    now = utcnow()
    try:
        zone = ZoneInfo(context.workspace.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    today = now.astimezone(zone).date()
    dates = [today - timedelta(days=offset) for offset in reversed(range(days))]
    # Each midnight is converted independently to handle both 23- and 25-hour days.
    starts = [datetime.combine(day, time.min, zone).astimezone(UTC) for day in dates]

    # Confirmation or automatic closing of a resolution must not count it a second time.
    finished_at = sa.case(
        (
            Ticket.status.in_(["resolved", "closed"]),
            sa.func.coalesce(Ticket.resolved_at, Ticket.closed_at),
        )
    )
    active = Ticket.status.in_(["new", "in_progress", "waiting"])
    scope = (
        sa.select(
            Ticket.assignee_id,
            Ticket.status,
            Ticket.opened_at,
            Ticket.first_response_at,
            Ticket.first_response_due_at,
            finished_at.label("finished_at"),
            active.label("active"),
        )
        .join(Topic, Topic.id == Ticket.topic_id)
        .join(Conversation, Conversation.id == Topic.conversation_id)
        .where(
            Ticket.workspace_id == ws,
            Ticket.queue_id.in_(allowed),
            Topic.workspace_id == ws,
            Topic.archived.is_(False),
            Conversation.workspace_id == ws,
            Ticket.opened_at <= now,
            sa.or_(active, Ticket.opened_at >= starts[0], finished_at >= starts[0]),
        )
        .cte("scoped_tickets")
    )
    t = scope.c
    opened = t.opened_at >= starts[0]
    finished = t.finished_at.between(starts[0], now)
    answered = t.first_response_at.is_not(None)
    due = t.first_response_due_at <= now
    if db.get_bind().dialect.name == "sqlite":
        seconds = (sa.func.julianday(t.first_response_at) - sa.func.julianday(t.opened_at)) * 86400
    else:
        seconds = sa.extract("epoch", t.first_response_at - t.opened_at)

    # A pending first response still within its deadline has no SLA outcome yet.
    agents = (
        sa.select(
            t.assignee_id,
            User.full_name,
            sa.func.count().filter(t.active).label("active"),
            sa.func.count().filter(t.status == "waiting").label("waiting"),
            sa.func.count().filter(t.active, ~answered, due).label("overdue"),
            sa.func.count().filter(finished).label("finished"),
            sa.func.count().filter(opened, answered).label("answered"),
            sa.func.sum(seconds).filter(opened, answered).label("seconds"),
            sa.func.count().filter(opened, answered | due | ~t.active).label("evaluated"),
            sa.func.count()
            .filter(opened, t.first_response_at <= t.first_response_due_at)
            .label("on_time"),
        )
        .select_from(scope)
        .outerjoin(User, User.id == t.assignee_id)
        .group_by(t.assignee_id, User.full_name)
        .order_by(sa.desc("active"), sa.desc("finished"), User.full_name, t.assignee_id)
    )
    rows = (await db.execute(agents)).all()
    answered_count = sum(row.answered for row in rows)
    total_seconds = sum(row.seconds or 0 for row in rows)
    daily = [dict(date=day.isoformat(), opened=0, finished=0) for day in dates]
    if rows:
        events = sa.union_all(
            sa.select(t.opened_at.label("stamp"), sa.literal("opened").label("kind")).where(opened),
            sa.select(t.finished_at, sa.literal("finished")).where(finished),
        ).subquery()
        bucket = (
            sa.case(
                *((events.c.stamp < start, i) for i, start in enumerate(starts[1:])),
                else_=days - 1,
            )
            if days > 1
            else sa.literal(0)
        )
        trend = sa.select(
            bucket.label("day_index"), events.c.kind, sa.func.count().label("event_count")
        ).group_by(bucket, events.c.kind)
        for row in await db.execute(trend):
            daily[row.day_index][row.kind] = row.event_count

    return dict(
        as_of=now,
        timezone=zone.key,
        daily=daily,
        answered=answered_count,
        average_seconds=round(total_seconds / answered_count) if answered_count else None,
        evaluated=sum(row.evaluated for row in rows),
        on_time=sum(row.on_time for row in rows),
        agents=[
            dict(
                id=row.assignee_id,
                name=row.full_name,
                active=row.active,
                waiting=row.waiting,
                overdue=row.overdue,
                finished=row.finished,
            )
            for row in rows
        ],
    )
