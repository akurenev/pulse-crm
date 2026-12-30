"""Common time and source semantics for MCP deal projections."""

import uuid
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field

from app.integrations.models import (
    ChannelConnection,
    ChannelKind,
    Conversation,
    Message,
    MessageStatus,
)
from app.models import Company, Contact, Deal, Membership, Source

card_origin: ContextVar[str] = ContextVar("card_origin", default="")
_LIMIT = 20
_MAX_OFFSET = 80
type _Result = dict[str, Any]


def year_start(now: datetime) -> datetime:
    now = now.astimezone(UTC)
    try:
        return now.replace(year=now.year - 1)
    except ValueError:  # 29 February
        return now.replace(year=now.year - 1, day=28)


def created() -> sa.ColumnElement[datetime]:
    return sa.func.coalesce(Deal.source_created_at, Deal.created_at)


def imported(workspace_id: uuid.UUID) -> sa.ColumnElement[bool]:
    return sa.exists().where(
        Source.workspace_id == workspace_id, Source.id == Deal.source_id, Source.key == "amo_import"
    )


def inactivity(now: datetime) -> sa.ColumnElement[str]:
    return sa.case(
        (Deal.last_activity_at < now - timedelta(days=30), "over_30d"),
        (Deal.last_activity_at < now - timedelta(days=7), "over_7_to_30d"),
        else_="last_7d",
    )


class DealWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    window: Literal["last_year", "older", "all"] = Field(
        default="last_year",
        description="Дата создания сделки за последние 12 месяцев, более ранняя или любая.",
    )
    origin: Literal["all", "amocrm", "exclude_amocrm", "undated_amocrm"] = Field(
        default="all",
        description="Все, импорт amoCRM, без него или импорт без известной исходной даты создания.",
    )

    def condition(self, workspace_id: uuid.UUID, now: datetime) -> sa.ColumnElement[bool]:
        conditions: list[sa.ColumnElement[bool]] = []
        if self.window != "all":
            boundary = year_start(now)
            conditions.append(
                created() >= boundary if self.window == "last_year" else created() < boundary
            )
        if self.origin != "all":
            source = imported(workspace_id)
            conditions.append(~source if self.origin == "exclude_amocrm" else source)
            if self.origin == "undated_amocrm":
                conditions.append(Deal.source_created_at.is_(None))
        return sa.and_(sa.true(), *conditions)

    def period(self, now: datetime) -> dict[str, str]:
        return {
            "window": self.window,
            "origin": self.origin,
            "year_boundary_utc": year_start(now).isoformat(),
            "basis": "Дата создания в источнике, при её отсутствии — в Pulse. Старый "
            "импорт может попасть в недавние сделки.",
        }


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class _Page(_Args):
    limit: int = Field(default=10, ge=1, le=_LIMIT)
    offset: int = Field(default=0, ge=0, le=_MAX_OFFSET)


def _url(kind: str, key: uuid.UUID) -> str:
    path = "deals" if kind == "deal" else "contacts"
    return f"{card_origin.get()}/{path}?{kind}={key}"


def _utc(value: datetime) -> str:
    # SQLite returns naive UTC values for timezone-aware columns.
    return (
        value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    ).isoformat()


def _page(now: datetime, args: _Page, items: list[_Result]) -> _Result:
    more = len(items) > args.limit
    following = args.offset + args.limit
    return {
        "as_of": _utc(now),
        "items": items[: args.limit],
        "truncated": more,
        "next_offset": following if more and following <= _MAX_OFFSET else None,
    }


def _contact_name() -> sa.ColumnElement[str]:
    return Contact.first_name + " " + Contact.last_name


def _live_contact(workspace_id: uuid.UUID) -> sa.ColumnElement[bool]:
    return sa.and_(Contact.workspace_id == workspace_id, Contact.deleted_at.is_(None))


def _live_company(workspace_id: uuid.UUID) -> sa.ColumnElement[bool]:
    return sa.and_(Company.workspace_id == workspace_id, Company.deleted_at.is_(None))


def _last_message(workspace_id: uuid.UUID) -> sa.ScalarSelect[datetime]:
    from app.integrations.topic_models import ConversationTopic as Topic

    return (
        sa.select(
            sa.func.max(sa.func.coalesce(Message.sent_at, Message.received_at, Message.created_at))
        )
        .join(Conversation, Conversation.id == Message.conversation_id)
        .join(ChannelConnection, ChannelConnection.id == Conversation.channel_connection_id)
        .where(
            ChannelConnection.workspace_id == workspace_id,
            ChannelConnection.kind != ChannelKind.internal,
            Conversation.workspace_id == workspace_id,
            sa.or_(
                sa.and_(Message.topic_id.is_(None), Conversation.deal_id == Deal.id),
                sa.exists(
                    sa.select(Topic.id)
                    .where(
                        Topic.id == Message.topic_id,
                        Topic.workspace_id == workspace_id,
                        Topic.kind == "sale",
                        Topic.deal_id == Deal.id,
                        Topic.archived.is_(False),
                    )
                    .correlate(Message, Deal)
                ),
            ),
            Message.workspace_id == workspace_id,
            Message.status.in_([MessageStatus.sent, MessageStatus.received]),
        )
        .correlate(Deal)
        .scalar_subquery()
    )


def manager_numbers(workspace_id: uuid.UUID) -> sa.Subquery:
    return (
        sa.select(
            Membership.user_id,
            sa.func.row_number()
            .over(order_by=(Membership.created_at, Membership.id))
            .label("number"),
        )
        .where(Membership.workspace_id == workspace_id)
        .subquery()
    )
