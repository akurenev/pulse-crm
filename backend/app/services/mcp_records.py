"""Explicitly selected fields for the separate, opt-in crm:read scope."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, cast

import sqlalchemy as sa
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import Company, Contact, Deal, DealContact, DealStageHistory, Stage, StageType, Task
from app.services.mcp_reports import CURRENCIES, deal_scope, open_task_scope
from app.services.mcp_review import ManagerArgs, QualityArgs, data_quality, manager_summary
from app.services.mcp_scope import (
    _LIMIT,
    DealWindow,
    _contact_name,
    _last_message,
    _live_company,
    _live_contact,
    _Page,
    _page,
    _url,
    _utc,
    created,
    imported,
    inactivity,
    manager_numbers,
)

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


class _DealSearch(_Search, DealWindow):
    pass


class _Problems(_Page, DealWindow):
    reason: Literal["any", "overdue", "no_open_task", "inactive"] = "any"

    manager_number: int | None = Field(
        default=None,
        ge=0,
        description="Номер из manager_summary, 0 означает без ответственного участника.",
    )
    inactivity: Literal["any", "last_7d", "over_7_to_30d", "over_30d"] = "any"
    sort: Literal["priority", "recent", "oldest", "budget"] = Field(
        default="priority",
        description="Приоритет, свежие, давние или по убыванию суммы внутри валюты.",
    )
    activity_at: str | None = Field(
        default=None,
        description="Фильтр по секунде последней активности в UTC, формат YYYY-MM-DDTHH:MM:SSZ.",
        pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$",
    )
    without_later_messages: bool = Field(
        default=False,
        description="Исключить сделки с сообщениями в чате после последней активности.",
    )
    currency: str | None = Field(default=None, json_schema_extra={"enum": [*CURRENCIES, None]})

    @field_validator("currency")
    @classmethod
    def known_currency(cls, value: str | None) -> str | None:
        if value is not None and value not in CURRENCIES:
            raise ValueError("Unknown currency")
        return value

    @field_validator("activity_at")
    @classmethod
    def valid_instant(cls, value: str | None) -> str | None:
        if value is not None:
            stamp = datetime.fromisoformat(value)
            if stamp.year == 9999:
                raise ValueError("Invalid year")
        return value


class _Deal(DealWindow):
    deal_id: _Id


class _Contact(DealWindow):
    contact_id: _Id


class _Company(DealWindow):
    company_id: _Id


def _name(value: str) -> str:
    value = " ".join(value.split())
    if _SENSITIVE.search(value) or not value.isprintable():
        return "[скрыто]"
    return value[:241]


def _client(key: uuid.UUID, name: str, kind: str = "contact") -> _Result:
    return {"id": str(key), "name": _name(name), "url": _url(kind, key)}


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
    return _page(now, args, [_client(key, label, "company") for key, label in rows])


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


def _deal_query(workspace_id: uuid.UUID, now: datetime, args: DealWindow) -> sa.Select[Any]:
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
    managers = manager_numbers(workspace_id)
    # Correlated EXISTS avoids multiplying deals with multiple tasks or contacts.
    statement: object = (
        sa.select(
            Deal.id,
            Deal.title,
            sa.func.coalesce(managers.c.number, 0).label("manager_number"),
            Stage.name.label("stage"),
            created().label("created_at"),
            imported(workspace_id).label("amocrm"),
            Deal.source_created_at,
            _last_message(workspace_id).label("last_message_at"),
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
        .outerjoin(managers, managers.c.user_id == Deal.assignee_id)
        .outerjoin(Company, sa.and_(_live_company(workspace_id), Company.id == Deal.company_id))
        .outerjoin(Contact, sa.and_(_live_contact(workspace_id), Contact.id == first_contact))
        .where(deal_scope(workspace_id), args.condition(workspace_id, now))
    )
    return cast(sa.Select[Any], statement)


def _deal(row: sa.RowMapping, *, with_client: bool = True) -> _Result:
    currency = row["currency"] if row["currency"] in CURRENCIES else None
    result: _Result = {
        "id": str(row["id"]),
        "url": _url("deal", row["id"]),
        "stage": _name(row["stage"]),
        "manager_number": row["manager_number"],
        "created_at": _utc(row["created_at"]),
        "amocrm_import": bool(row["amocrm"]),
        "creation_basis": "source" if row["source_created_at"] else "pulse",
        "last_message_at": _utc(row["last_message_at"]) if row["last_message_at"] else None,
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
            _client(row["company_id"], row["company_name"], "company")
            if row["company_id"]
            else None
        )
        result["primary_contact"] = (
            _client(row["contact_id"], row["contact_name"]) if row["contact_id"] else None
        )
    return result


async def _search_deals(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _DealSearch
) -> _Result:
    rows = await db.execute(
        _deal_query(workspace_id, now, args)
        .where(Deal.title.icontains(args.query, autoescape=True))
        .order_by(created().desc(), Deal.id)
        .offset(args.offset)
        .limit(args.limit + 1)
    )
    return {**_page(now, args, [_deal(row) for row in rows.mappings()]), "period": args.period(now)}


async def _list_problem_deals(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _Problems
) -> _Result:
    query = _deal_query(workspace_id, now, args).where(Stage.stage_type == StageType.open)
    if args.inactivity != "any":
        query = query.where(inactivity(now) == args.inactivity)
    if args.activity_at:
        stamp = datetime.fromisoformat(args.activity_at)
        query = query.where(
            Deal.last_activity_at >= stamp, Deal.last_activity_at < stamp + timedelta(seconds=1)
        )
    if args.currency:
        query = query.where(Deal.currency == args.currency)
    deals = query.subquery()
    c = deals.c
    condition = (
        sa.or_(c.overdue, c.no_open_task, c.inactive) if args.reason == "any" else c[args.reason]
    )
    if args.manager_number is not None:
        condition = sa.and_(condition, c.manager_number == args.manager_number)
    if args.without_later_messages:
        condition = sa.and_(
            condition, sa.or_(c.last_message_at.is_(None), c.last_message_at <= c.last_activity_at)
        )
    # Aggregate the same one-row-per-deal relation before applying any page limit.
    currency = sa.case((c.currency.in_(CURRENCIES), c.currency))
    totals = await db.execute(
        sa.select(
            currency.label("code"),
            sa.func.count().label("quantity"),
            sa.func.count(c.amount).label("priced"),
            sa.func.sum(c.amount).label("budget"),
        )
        .where(condition)
        .group_by(currency)
    )
    matched = missing = unsupported = 0
    budgets = {}
    for row in totals:
        matched += row.quantity
        missing += row.quantity - row.priced
        if row.code is None:
            unsupported += row.priced
        elif row.priced:
            budgets[row.code] = format(row.budget, ".2f")
    order = {
        "priority": (c.overdue.desc(), c.last_activity_at),
        "oldest": (c.last_activity_at,),
        "recent": (c.last_activity_at.desc(),),
        "budget": (currency.asc().nulls_last(), c.amount.desc().nulls_last()),
    }[args.sort]
    rows = await db.execute(
        sa.select(deals)
        .where(condition)
        .order_by(*order, c.id)
        .offset(args.offset)
        .limit(args.limit + 1)
    )
    return {
        **_page(now, args, [_deal(row) for row in rows.mappings()]),
        "period": args.period(now),
        "matched": matched,
        "budget_by_currency": budgets,
        "missing_amount": missing,
        "amount_with_unsupported_currency": unsupported,
        "definition": "Итоги по всем подходящим сделкам без повторов, до разбивки на страницы. "
        "Бюджет не подтверждает оплату, прогноз или убыток. Последнее сообщение "
        "учитывает только привязанные чаты CRM.",
    }


async def _history(db: AsyncSession, workspace_id: uuid.UUID, key: uuid.UUID) -> _Result:
    previous = aliased(Stage)
    h = DealStageHistory
    changes = (
        await db.execute(
            sa.select(h.changed_at, previous.name.label("prior"), Stage.name.label("current"))
            .select_from(h)
            .join(Stage, sa.and_(Stage.id == h.to_stage_id, Stage.workspace_id == workspace_id))
            .outerjoin(
                previous,
                sa.and_(previous.id == h.from_stage_id, previous.workspace_id == workspace_id),
            )
            .where(h.workspace_id == workspace_id, h.deal_id == key)
            .order_by(h.changed_at.desc(), h.id.desc())
            .limit(_LIMIT + 1)
        )
    ).all()
    return {
        "stage_history": [
            {
                "at": _utc(row.changed_at),
                "from": _name(row.prior) if row.prior else None,
                "to": _name(row.current),
            }
            for row in changes[:_LIMIT]
        ],
        "stage_history_truncated": len(changes) > _LIMIT,
    }


async def _get_deal(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: _Deal
) -> _Result:
    key = uuid.UUID(args.deal_id)
    result = await db.execute(_deal_query(workspace_id, now, args).where(Deal.id == key))
    row = result.mappings().one_or_none()
    if row is None:
        return {"as_of": _utc(now), "deal": None}
    contacts = (await db.execute(_deal_contacts(workspace_id, key).limit(_LIMIT + 1))).all()
    return {
        "as_of": _utc(now),
        "period": args.period(now),
        "deal": {
            **_deal(row),
            **await _history(db, workspace_id, key),
            "contacts": [_client(cid, name) for cid, name in contacts[:_LIMIT]],
            "contacts_truncated": len(contacts) > _LIMIT,
        },
    }


async def _linked_deals(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    now: datetime,
    args: DealWindow,
    relation: sa.ColumnElement[bool],
) -> _Result:
    # Put active work before closed deals so a long history does not hide current risks.
    rows = (
        (
            await db.execute(
                _deal_query(workspace_id, now, args)
                .where(relation)
                .order_by((Stage.stage_type == StageType.open).desc(), created().desc(), Deal.id)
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
        "period": args.period(now),
        "contact": {
            **_client(key, name),
            "company": _client(cid, company, "company") if cid else None,
            **await _linked_deals(db, workspace_id, now, args, relation),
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
        "period": args.period(now),
        "company": {
            **_client(key, name, "company"),
            "contacts": [_client(cid, label) for cid, label in contacts[:_LIMIT]],
            "contacts_truncated": len(contacts) > _LIMIT,
            **await _linked_deals(db, workspace_id, now, args, Deal.company_id == key),
        },
    }


RECORD_TOOLS: dict[str, tuple[str, type[BaseModel], _Read]] = {
    "manager_summary": (
        "По текущим ответственным за сделки. Статусы, конверсия, просрочки, бюджеты "
        "побед и рисков по валютам. Номер для list_problem_deals и ссылка на пример.",
        ManagerArgs,
        manager_summary,
    ),
    "data_quality": (
        "Проверка базы по выбранному признаку. Совпадения телефонов, email или ИНН "
        "без раскрытия значений, пропуски и забытые контакты. Ссылки для ручной проверки.",
        QualityArgs,
        data_quality,
    ),
    "search_deals": ("Поиск сделок по части названия.", _DealSearch, _search_deals),
    "search_contacts": ("Поиск контактов по имени или фамилии.", _Search, _search_contacts),
    "search_companies": ("Поиск компаний по части названия.", _Search, _search_companies),
    "get_deal": (
        "Сделка, клиенты, причины риска, переходы по этапам и время сообщения в "
        "связанных чатах без текста.",
        _Deal,
        _get_deal,
    ),
    "get_contact": ("Контакт, его компания и связанные сделки.", _Contact, _get_contact),
    "get_company": ("Компания, её контакты и сделки.", _Company, _get_company),
    "list_problem_deals": (
        "Открытые сделки с проблемами. overdue — просрочена открытая задача, "
        "no_open_task — нет открытой задачи, inactive — нет активности более 7 суток. "
        "Итоговые бюджеты по валютам и число сделок по всей выборке. Для свежих без "
        "задач reason=no_open_task, inactivity=last_7d, sort=recent. Давайте ссылки url.",
        _Problems,
        _list_problem_deals,
    ),
}
