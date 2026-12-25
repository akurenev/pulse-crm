"""Explicitly selected fields for the separate, opt-in crm:read scope."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, cast

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Company, Contact, Deal, DealContact, Stage, StageType, Task
from app.services.mcp_reports import CURRENCIES, deal_scope, open_task_scope

_LIMIT = 20
_MAX_OFFSET = 80
_Id = Annotated[str, Field(pattern=r"^[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}$")]
type _Result = dict[str, Any]
type _Read = Callable[..., Awaitable[_Result]]

# Names can themselves contain imported contact details. This is a second line of
# defence after projecting only permitted columns, not a guarantee of anonymity.
_SENSITIVE = re.compile(
    r"@|://|www\.|\b[\w-]+\.(?:[a-z]{2,}|рф)\b|\d(?:[\s().-]*\d){6}"
    r"|\b(?:инн|адрес|улица|проспект|переулок)\b|\b(?:ул|пер|просп)\.",
    re.IGNORECASE,
)


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class _Page(_Args):
    limit: int = Field(default=10, ge=1, le=_LIMIT)
    offset: int = Field(default=0, ge=0, le=_MAX_OFFSET)


class _Search(_Page):
    query: str = Field(min_length=2, max_length=80, description="Часть имени или названия")

    @field_validator("query")
    @classmethod
    def name_only(cls, value: str) -> str:
        if (
            not value.isprintable()
            or not any(c.isalnum() for c in value)
            or _SENSITIVE.search(value)
        ):
            raise ValueError("Укажите имя или название без контактных данных")
        return value


class _Problems(_Page):
    reason: Literal["any", "overdue", "no_open_task", "inactive"] = "any"


class _Deal(_Args):
    deal_id: _Id


class _Contact(_Args):
    contact_id: _Id


class _Company(_Args):
    company_id: _Id


def _name(value: str) -> str:
    value = " ".join(value.split())
    if _SENSITIVE.search(value) or not value.isprintable():
        return "[скрыто]"
    return value[:241]


def _client(key: uuid.UUID, name: str) -> _Result:
    return {"id": str(key), "name": _name(name)}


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


async def _search_contacts(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _Search
) -> _Result:
    name = _contact_name()
    rows = await db.execute(
        sa.select(Contact.id, name)
        .where(_live_contact(workspace_id), name.icontains(args.query, autoescape=True))
        .order_by(Contact.created_at.desc(), Contact.id)
        .offset(args.offset)
        .limit(args.limit + 1)
    )
    return _page(now, args, [_client(key, label) for key, label in rows])


async def _search_companies(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _Search
) -> _Result:
    rows = await db.execute(
        sa.select(Company.id, Company.name)
        .where(_live_company(workspace_id), Company.name.icontains(args.query, autoescape=True))
        .order_by(Company.created_at.desc(), Company.id)
        .offset(args.offset)
        .limit(args.limit + 1)
    )
    return _page(now, args, [_client(key, label) for key, label in rows])


# SQLAlchemy 2.0 types a select by one row tuple, 2.1 by individual columns.
# The two projections are extended by callers before execution.
def _deal_contacts(
    workspace_id: uuid.UUID, deal_id: uuid.UUID | sa.orm.InstrumentedAttribute[uuid.UUID]
) -> sa.Select[Any]:
    return cast(
        sa.Select[Any],
        sa.select(Contact.id, _contact_name())
        .join(DealContact, DealContact.contact_id == Contact.id)
        .where(
            _live_contact(workspace_id),
            DealContact.workspace_id == workspace_id,
            DealContact.deal_id == deal_id,
        )
        .order_by(DealContact.is_primary.desc(), DealContact.created_at, DealContact.id),
    )


def _deal_query(workspace_id: uuid.UUID, now: datetime) -> sa.Select[Any]:
    first_contact = (
        _deal_contacts(workspace_id, Deal.id)
        .with_only_columns(Contact.id)
        .correlate(Deal)
        .limit(1)
        .scalar_subquery()
    )
    task = sa.exists().where(open_task_scope(workspace_id), Task.deal_id == Deal.id)
    first_due = (
        sa.select(sa.func.min(Task.due_at))
        .where(open_task_scope(workspace_id), Task.deal_id == Deal.id)
        .correlate(Deal)
        .scalar_subquery()
    )
    # Correlated EXISTS avoids multiplying deals with multiple tasks or contacts.
    return cast(
        sa.Select[Any],
        sa.select(
            Deal.id,
            Deal.title,
            Stage.stage_type,
            Deal.amount,
            Deal.currency,
            Deal.last_activity_at,
            Company.id.label("company_id"),
            Company.name.label("company_name"),
            Contact.id.label("contact_id"),
            _contact_name().label("contact_name"),
            first_due.label("earliest_open_task_due_at"),
            task.where(Task.due_at < now).label("overdue"),
            (~task).label("no_open_task"),
            (Deal.last_activity_at < now - timedelta(days=7)).label("inactive"),
        )
        .select_from(Deal)
        .outerjoin(Company, sa.and_(_live_company(workspace_id), Company.id == Deal.company_id))
        .outerjoin(Contact, sa.and_(_live_contact(workspace_id), Contact.id == first_contact))
        .where(deal_scope(workspace_id)),
    )


def _deal(row: sa.RowMapping, *, with_client: bool = True) -> _Result:
    currency = row["currency"] if row["currency"] in CURRENCIES else None
    result: _Result = {
        "id": str(row["id"]),
        "title": _name(row["title"]),
        "status": row["stage_type"].value,
        "amount": format(row["amount"], ".2f") if currency and row["amount"] is not None else None,
        "currency": currency,
        "last_activity_at": _utc(row["last_activity_at"]),
        "earliest_open_task_due_at": _utc(row["earliest_open_task_due_at"])
        if row["earliest_open_task_due_at"]
        else None,
        "reasons": [
            reason
            for reason in ("overdue", "no_open_task", "inactive")
            if row["stage_type"] == StageType.open and row[reason]
        ],
    }
    if with_client:
        result["company"] = (
            _client(row["company_id"], row["company_name"]) if row["company_id"] else None
        )
        result["primary_contact"] = (
            _client(row["contact_id"], row["contact_name"]) if row["contact_id"] else None
        )
    return result


async def _search_deals(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _Search
) -> _Result:
    rows = await db.execute(
        _deal_query(workspace_id, now)
        .where(Deal.title.icontains(args.query, autoescape=True))
        .order_by(Deal.created_at.desc(), Deal.id)
        .offset(args.offset)
        .limit(args.limit + 1)
    )
    return _page(now, args, [_deal(row) for row in rows.mappings()])


async def _list_problem_deals(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _Problems
) -> _Result:
    deals = _deal_query(workspace_id, now).where(Stage.stage_type == StageType.open).subquery()
    condition = (
        sa.or_(deals.c.overdue, deals.c.no_open_task, deals.c.inactive)
        if args.reason == "any"
        else deals.c[args.reason]
    )
    rows = await db.execute(
        sa.select(deals)
        .where(condition)
        .order_by(deals.c.overdue.desc(), deals.c.last_activity_at, deals.c.id)
        .offset(args.offset)
        .limit(args.limit + 1)
    )
    return _page(now, args, [_deal(row) for row in rows.mappings()])


async def _get_deal(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _Deal
) -> _Result:
    key = uuid.UUID(args.deal_id)
    result = await db.execute(_deal_query(workspace_id, now).where(Deal.id == key))
    row = result.mappings().one_or_none()
    if row is None:
        return {"as_of": _utc(now), "deal": None}
    contacts = (await db.execute(_deal_contacts(workspace_id, key).limit(_LIMIT + 1))).all()
    return {
        "as_of": _utc(now),
        "deal": {
            **_deal(row),
            "contacts": [_client(cid, name) for cid, name in contacts[:_LIMIT]],
            "contacts_truncated": len(contacts) > _LIMIT,
        },
    }


async def _linked_deals(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, relation: sa.ColumnElement[bool]
) -> _Result:
    # Put active work before closed deals so a long history does not hide current risks.
    rows = (
        (
            await db.execute(
                _deal_query(workspace_id, now)
                .where(relation)
                .order_by(
                    (Stage.stage_type == StageType.open).desc(), Deal.created_at.desc(), Deal.id
                )
                .limit(_LIMIT + 1)
            )
        )
        .mappings()
        .all()
    )
    return {
        "deals": [_deal(row, with_client=False) for row in rows[:_LIMIT]],
        "deals_truncated": len(rows) > _LIMIT,
    }


async def _get_contact(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _Contact
) -> _Result:
    key = uuid.UUID(args.contact_id)
    result = await db.execute(
        sa.select(_contact_name(), Company.id, Company.name)
        .select_from(Contact)
        .outerjoin(Company, sa.and_(_live_company(workspace_id), Company.id == Contact.company_id))
        .where(_live_contact(workspace_id), Contact.id == key)
    )
    row = result.one_or_none()
    if row is None:
        return {"as_of": _utc(now), "contact": None}
    name, cid, company = row
    relation = sa.exists().where(
        DealContact.workspace_id == workspace_id,
        DealContact.deal_id == Deal.id,
        DealContact.contact_id == key,
    )
    return {
        "as_of": _utc(now),
        "contact": {
            **_client(key, name),
            "company": _client(cid, company) if cid else None,
            **await _linked_deals(db, workspace_id, now, relation),
        },
    }


async def _get_company(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _Company
) -> _Result:
    key = uuid.UUID(args.company_id)
    name = await db.scalar(
        sa.select(Company.name).where(_live_company(workspace_id), Company.id == key)
    )
    if name is None:
        return {"as_of": _utc(now), "company": None}
    contacts = (
        await db.execute(
            sa.select(Contact.id, _contact_name())
            .where(_live_contact(workspace_id), Contact.company_id == key)
            .order_by(Contact.created_at.desc(), Contact.id)
            .limit(_LIMIT + 1)
        )
    ).all()
    return {
        "as_of": _utc(now),
        "company": {
            **_client(key, name),
            "contacts": [_client(cid, label) for cid, label in contacts[:_LIMIT]],
            "contacts_truncated": len(contacts) > _LIMIT,
            **await _linked_deals(db, workspace_id, now, Deal.company_id == key),
        },
    }


RECORD_TOOLS: dict[str, tuple[str, type[BaseModel], _Read]] = {
    "search_deals": ("Поиск сделок по части названия.", _Search, _search_deals),
    "search_contacts": ("Поиск контактов по имени или фамилии.", _Search, _search_contacts),
    "search_companies": ("Поиск компаний по части названия.", _Search, _search_companies),
    "get_deal": ("Карточка сделки с компанией, контактами и причинами риска.", _Deal, _get_deal),
    "get_contact": ("Контакт, его компания и связанные сделки.", _Contact, _get_contact),
    "get_company": ("Компания, её контакты и сделки.", _Company, _get_company),
    "list_problem_deals": (
        "Открытые сделки с проблемами. overdue — просрочена открытая задача, "
        "no_open_task — нет открытой задачи, inactive — нет активности более 7 суток. "
        "Сначала сделки с просрочкой, затем по давности последней активности.",
        _Problems,
        _list_problem_deals,
    ),
}
