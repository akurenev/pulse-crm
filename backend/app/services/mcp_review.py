"""Owner-only reviews. Return CRM links, never staff names or duplicate keys."""

import uuid
from datetime import datetime, timedelta
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.models import ContactPoint
from app.models import Company, Contact, Deal, DealContact, Stage, StageType, Task
from app.services.mcp_reports import CURRENCIES, deal_scope, open_task_scope
from app.services.mcp_scope import (
    DealWindow,
    _last_message,
    _live_company,
    _live_contact,
    _Page,
    _page,
    _url,
    manager_numbers,
)


class ManagerArgs(_Page, DealWindow):
    pass


async def manager_summary(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: ManagerArgs
) -> dict[str, Any]:
    managers = manager_numbers(workspace_id)
    person = sa.func.coalesce(managers.c.number, 0)
    task = sa.exists().where(open_task_scope(workspace_id), Task.deal_id == Deal.id)
    late = task.where(Task.due_at < now)
    at_risk = sa.or_(late, ~task, Deal.last_activity_at < now - timedelta(days=7))
    # Use one representative link per manager. Never project user IDs or names.
    deals = (
        sa.select(
            person.label("manager"),
            Stage.stage_type.label("status"),
            sa.func.first_value(Deal.id, type_=Deal.id.type)
            .over(
                partition_by=person,
                order_by=(
                    (Stage.stage_type == StageType.open).desc(),
                    Deal.last_activity_at.desc(),
                    Deal.id,
                ),
            )
            .label("sample"),
            late.label("late"),
            at_risk.label("risk"),
            sa.case((Deal.currency.in_(CURRENCIES), Deal.currency)).label("currency"),
            Deal.amount,
        )
        .select_from(Deal)
        .outerjoin(managers, managers.c.user_id == Deal.assignee_id)
        .where(deal_scope(workspace_id), args.condition(workspace_id, now))
        .subquery()
    )
    c = deals.c
    won = c.status == StageType.won
    active = c.status == StageType.open
    risk = sa.and_(active, c.risk)
    groups = (
        sa.select(
            c.manager,
            c.sample,
            sa.func.count().label("total"),
            sa.func.count().filter(won).label("won"),
            sa.func.count().filter(active).label("active"),
            sa.func.count().filter(active, c.late).label("overdue"),
            sa.func.count().filter(risk).label("risks"),
        )
        .group_by(c.manager, c.sample)
        .order_by(c.manager)
        .offset(args.offset)
        .limit(args.limit + 1)
        .subquery()
    )
    items: dict[int, dict[str, Any]] = {}
    # Group currencies only for the requested managers. Keep the whole page in one snapshot.
    budgets = (
        sa.select(
            c.manager,
            c.currency,
            sa.func.sum(c.amount).filter(won).label("won_amount"),
            sa.func.sum(c.amount).filter(risk).label("risk_amount"),
        )
        .where(c.currency.is_not(None), c.amount.is_not(None), sa.or_(won, risk))
        .group_by(c.manager, c.currency)
        .subquery()
    )
    rows = await db.execute(
        sa.select(groups, budgets.c.currency, budgets.c.won_amount, budgets.c.risk_amount)
        .outerjoin(budgets, groups.c.manager == budgets.c.manager)
        .order_by(groups.c.manager, budgets.c.currency)
    )
    for row in rows:
        item = items.setdefault(
            row.manager,
            {
                "manager_number": row.manager,
                "sample_deal_url": _url("deal", row.sample),
                "total": row.total,
                "open": row.active,
                "won": row.won,
                "lost": row.total - row.active - row.won,
                "conversion_percent": round(100 * row.won / row.total, 1),
                "open_deals_with_overdue_tasks": row.overdue,
                "at_risk": row.risks,
                "won_budget_by_currency": {},
                "risk_budget_by_currency": {},
            },
        )
        if row.won_amount is not None:
            item["won_budget_by_currency"][row.currency] = format(row.won_amount, ".2f")
        if row.risk_amount is not None:
            item["risk_budget_by_currency"][row.currency] = format(row.risk_amount, ".2f")
    return {
        **_page(now, args, list(items.values())),
        "period": args.period(now),
        "definition": "По текущему ответственному за сделку. Номер 0 — без участника, "
        "остальные номера "
        "могут меняться при изменении состава команды. Конверсия — победы среди всех сделок. "
        "Просрочки считаются по открытым сделкам, независимо от исполнителя задачи. "
        "В бюджетах только известные суммы и поддерживаемые валюты.",
    }


class QualityArgs(_Page, DealWindow):
    issue: Literal[
        "duplicate_contacts",
        "duplicate_companies",
        "missing_contact_details",
        "missing_amount",
        "missing_manager",
        "missing_client",
        "forgotten_contacts",
    ]


def _duplicates(workspace_id: uuid.UUID, companies: bool) -> sa.Subquery:
    # Build one matching example per affected card, without a quadratic self join.
    if companies:
        key = Company.id
        partition: list[Any] = [sa.func.trim(Company.inn)]
        scope = sa.and_(_live_company(workspace_id), sa.func.trim(Company.inn) != "")
    else:
        key = Contact.id
        partition = [ContactPoint.kind, ContactPoint.normalized_value]
        scope = sa.and_(
            _live_contact(workspace_id),
            ContactPoint.workspace_id == workspace_id,
            ContactPoint.contact_id == Contact.id,
            ContactPoint.normalized_value != "",
        )
    matches = (
        sa.select(
            key.label("id"),
            sa.func.first_value(key, type_=key.type)
            .over(partition_by=partition, order_by=key)
            .label("first_id"),
            sa.func.lead(key, type_=key.type)
            .over(partition_by=partition, order_by=key)
            .label("next_id"),
        )
        .where(scope)
        .subquery()
    )
    c = matches.c
    other = sa.case((c.first_id == c.id, c.next_id), else_=c.first_id)
    pairs = (
        sa.select(
            c.id,
            other.label("other"),
            sa.func.row_number().over(partition_by=c.id, order_by=other).label("position"),
        )
        .where(other.is_not(None))
        .subquery()
    )
    return sa.select(pairs.c.id, pairs.c.other).where(pairs.c.position == 1).subquery()


def _forgotten(workspace_id: uuid.UUID, now: datetime, args: QualityArgs) -> sa.Subquery:
    # A fresh deal or chat elsewhere for this contact rules out a stale-client flag.
    cutoff = now - timedelta(days=30)
    linked = (
        sa.select(
            DealContact.contact_id.label("id"),
            Deal.last_activity_at,
            _last_message(workspace_id).label("message_at"),
            sa.and_(args.condition(workspace_id, now), Stage.stage_type == StageType.open).label(
                "selected"
            ),
        )
        .where(
            deal_scope(workspace_id),
            DealContact.workspace_id == workspace_id,
            DealContact.deal_id == Deal.id,
            _live_contact(workspace_id),
            Contact.id == DealContact.contact_id,
        )
        .subquery()
    )
    c = linked.c
    return (
        sa.select(c.id)
        .group_by(c.id)
        .having(
            sa.func.count().filter(c.selected) > 0,
            sa.func.max(c.last_activity_at) < cutoff,
            sa.func.count().filter(c.message_at >= cutoff) == 0,
        )
        .subquery()
    )


async def data_quality(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: QualityArgs
) -> dict[str, Any]:
    issue = args.issue
    kind = "contact"
    if issue in ("duplicate_contacts", "duplicate_companies"):
        kind = "company" if issue == "duplicate_companies" else "contact"
        cards = _duplicates(workspace_id, kind == "company")
    elif issue == "missing_contact_details":
        cards = (
            sa.select(Contact.id)
            .where(
                _live_contact(workspace_id),
                sa.func.trim(sa.func.coalesce(Contact.primary_phone, "")) == "",
                sa.func.trim(sa.func.coalesce(Contact.primary_email, "")) == "",
                ~sa.exists().where(
                    ContactPoint.workspace_id == workspace_id,
                    ContactPoint.contact_id == Contact.id,
                    ContactPoint.normalized_value != "",
                ),
            )
            .subquery()
        )
    elif issue == "forgotten_contacts":
        cards = _forgotten(workspace_id, now, args)
    else:
        kind = "deal"
        company = sa.exists().where(_live_company(workspace_id), Company.id == Deal.company_id)
        contact = sa.exists().where(
            _live_contact(workspace_id),
            Contact.id == DealContact.contact_id,
            DealContact.workspace_id == workspace_id,
            DealContact.deal_id == Deal.id,
        )
        condition = {
            "missing_amount": Deal.amount.is_(None),
            "missing_manager": Deal.assignee_id.is_(None),
            "missing_client": sa.and_(~company, ~contact),
        }[issue]
        cards = (
            sa.select(Deal.id)
            .where(
                deal_scope(workspace_id),
                args.condition(workspace_id, now),
                Stage.stage_type == StageType.open,
                condition,
            )
            .subquery()
        )
    count = await db.scalar(sa.select(sa.func.count()).select_from(cards))
    rows = await db.execute(
        sa.select(cards).order_by(cards.c.id).offset(args.offset).limit(args.limit + 1)
    )
    items = []
    for row in rows.mappings():
        item = {"id": str(row["id"]), "url": _url(kind, row["id"])}
        if "other" in row:
            item["possible_duplicate_url"] = _url(kind, row["other"])
        items.append(item)
    return {
        **_page(now, args, items),
        "issue": issue,
        "entity": kind,
        "matched_cards": count,
        "period": args.period(now) if kind == "deal" or issue == "forgotten_contacts" else None,
        "definition": "Количество уникальных карточек. Совпадения требуют ручной проверки. "
        "Дубли и реквизиты проверяются по всей базе клиентов. Пропуски в сделках — "
        "только открытые. "
        "Забытые контакты имеют открытую сделку в периоде и более 30 суток без активности "
        "и сообщений в связанных сделках активных воронок.",
    }
