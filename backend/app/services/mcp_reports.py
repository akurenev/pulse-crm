"""Fixed owner reports. Only aggregates and server-defined labels leave this module."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.models import PurchaseSchedule, PurchaseScheduleStatus
from app.models import Contact, Deal, Pipeline, Stage, StageType, Task, TaskStatus
from app.services.mcp_scope import DealWindow, created, inactivity

MIN_GROUP = 5
# Currency is user-controlled, including on imported deals. Never echo arbitrary codes.
CURRENCIES = ("AED", "AMD", "BYN", "CNY", "EUR", "GBP", "KZT", "RUB", "TRY", "USD", "UZS")


def _report(label: str, now: datetime, definition: str) -> dict[str, Any]:
    return {
        "label": label,
        "as_of": now.isoformat(),
        "definition": definition,
        "privacy": (
            "Группы из 1–4 записей и зависящие от них итоги скрыты. "
            "Значение null не означает ноль. Не восстанавливайте скрытые значения."
        ),
    }


def _count(value: int) -> int | None:
    return value if value == 0 or value >= MIN_GROUP else None


def deal_scope(workspace_id: uuid.UUID) -> sa.ColumnElement[bool]:
    return sa.and_(
        Deal.workspace_id == workspace_id,
        Deal.deleted_at.is_(None),
        Stage.workspace_id == workspace_id,
        Stage.id == Deal.stage_id,
        Stage.pipeline_id == Deal.pipeline_id,
        Pipeline.workspace_id == workspace_id,
        Pipeline.id == Deal.pipeline_id,
        Pipeline.is_active.is_(True),
    )


async def sales_summary(db: AsyncSession, workspace_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    now = now.astimezone(UTC)
    end = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    middle = (end - timedelta(days=1)).replace(day=1)
    start = (middle - timedelta(days=1)).replace(day=1)
    month = sa.case(
        (created() < middle, start.strftime("%Y-%m")),
        (created() < end, middle.strftime("%Y-%m")),
        else_=end.strftime("%Y-%m"),
    )
    currency = sa.case(
        (
            sa.and_(
                Stage.stage_type == StageType.won,
                Deal.amount.is_not(None),
                Deal.currency.in_(CURRENCIES),
            ),
            Deal.currency,
        )
    )
    # A single snapshot keeps counts and budgets consistent during concurrent changes.
    deals = (
        sa.select(month.label("month"), Stage.stage_type, currency.label("currency"), Deal.amount)
        .where(deal_scope(workspace_id), created() >= start, created() <= now)
        .subquery()
    )
    group_by = (deals.c.month, deals.c.stage_type, deals.c.currency)
    safe_budget = sa.and_(deals.c.currency.is_not(None), sa.func.count() >= MIN_GROUP)
    result = await db.execute(
        sa.select(
            *group_by,
            sa.func.count().label("quantity"),
            sa.case((safe_budget, sa.func.sum(deals.c.amount))).label("budget"),
        ).group_by(*group_by)
    )
    grouped = result.all()
    cohorts = []
    for first_day in (start, middle, end):
        key = first_day.strftime("%Y-%m")
        counts = dict.fromkeys(StageType, 0)
        budgets = {}
        for row in grouped:
            if row.month == key:
                counts[row.stage_type] += row.quantity
                if row.currency in CURRENCIES and row.budget is not None:
                    budgets[row.currency] = format(row.budget, ".2f")
        # Do not let a total or a percentage reveal a suppressed stage by subtraction.
        total = (
            sum(counts.values()) if all(_count(n) is not None for n in counts.values()) else None
        )
        cohorts.append(
            {
                "month": key,
                "created": total,
                "open": _count(counts[StageType.open]),
                "won": _count(counts[StageType.won]),
                "lost": _count(counts[StageType.lost]),
                "conversion_percent": round(100 * counts[StageType.won] / total, 1)
                if total
                else None,
                "won_budget_by_currency": budgets or None,
            }
        )
    return {
        **_report(
            "Продажи за два полных месяца и текущий неполный",
            now,
            "Сделки из активных воронок по месяцу создания (UTC, источник или Pulse "
            "при отсутствии исходной даты). Текущие статусы. "
            "Конверсия — доля выигранных среди всех созданных в этом месяце. "
            "Бюджеты выигранных сделок могут быть неполными. Показаны только валюты "
            "из разрешённого списка с минимум пятью заполненными суммами каждая. "
            "Бюджет не подтверждает оплату.",
        ),
        "cohorts": cohorts[:2],
        "current_month_partial": cohorts[2],
    }


def open_task_scope(workspace_id: uuid.UUID) -> sa.ColumnElement[bool]:
    return sa.and_(
        Task.workspace_id == workspace_id,
        Task.status == TaskStatus.open,
    )


async def pipeline_risks(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: DealWindow | None = None
) -> dict[str, Any]:
    now = now.astimezone(UTC)
    args = args or DealWindow()
    buckets = ("last_7d", "over_7_to_30d", "over_30d")
    age = inactivity(now)
    scope = sa.and_(
        deal_scope(workspace_id),
        Stage.stage_type == StageType.open,
        args.condition(workspace_id, now),
    )
    has_task = sa.exists().where(open_task_scope(workspace_id), Task.deal_id == Deal.id)
    deals = sa.select(age.label("age"), has_task.label("has_task")).where(scope).subquery()
    rows = await db.execute(
        sa.select(deals.c.age, deals.c.has_task, sa.func.count().label("quantity")).group_by(
            deals.c.age, deals.c.has_task
        )
    )
    counts: dict[str, dict[str, int | None]] = {
        bucket: {"with_open_task": 0, "without_open_task": 0} for bucket in buckets
    }
    for row in rows:
        counts[row.age]["with_open_task" if row.has_task else "without_open_task"] = _count(
            row.quantity
        )
    budgets = await db.execute(
        sa.select(Deal.currency, sa.func.sum(Deal.amount).label("budget"))
        .where(
            scope,
            Deal.last_activity_at < now - timedelta(days=7),
            Deal.currency.in_(CURRENCIES),
            Deal.amount.is_not(None),
        )
        .group_by(Deal.currency)
        .having(sa.func.count() >= MIN_GROUP)
    )
    return {
        **_report(
            "Риски по открытым сделкам",
            now,
            "Открытые сделки активных воронок по сроку без активности (до 7 суток включительно, "
            "свыше 7 до 30 включительно, свыше 30) и наличию хотя бы одной открытой задачи "
            "по сделке, включая просроченные. Бюджет сделок без активности свыше 7 суток "
            "по валютам с минимум пятью известными суммами. Возможны пропуски. Оплата "
            "и убытки неизвестны.",
        ),
        "period": args.period(now),
        "by_inactivity": counts,
        "inactive_budget_by_currency": {r.currency: format(r.budget, ".2f") for r in budgets}
        or None,
    }


async def task_summary(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime, args: DealWindow | None = None
) -> dict[str, Any]:
    now = now.astimezone(UTC)
    week = timedelta(days=7)
    args = args or DealWindow()
    selected = sa.exists().where(
        Deal.workspace_id == workspace_id,
        Deal.id == Task.deal_id,
        args.condition(workspace_id, now),
    )
    standalone = args.window != "older" and args.origin == "all"
    due = Task.due_at
    counts = await db.execute(
        sa.select(
            sa.func.count().filter(due < now - week).label("overdue_over_7d"),
            sa.func.count().filter(due >= now - week, due < now).label("overdue_up_to_7d"),
            sa.func.count().filter(due.between(now, now + week)).label("due_next_7d"),
            sa.func.count().filter(due > now + week).label("due_later"),
        ).where(
            open_task_scope(workspace_id),
            sa.or_(selected, Task.deal_id.is_(None) if standalone else sa.false()),
        )
    )
    return {
        **_report(
            "Сроки открытых задач",
            now,
            "Открытые задачи по дате создания связанной сделки, включая удалённые сделки. "
            "Просрочка свыше 7 суток, просрочка "
            "до 7 суток включительно, срок от текущего момента до 7 суток включительно или позже.",
        ),
        "period": args.period(now),
        "includes_tasks_without_deal": standalone,
        "by_due_date": {key: _count(value) for key, value in counts.mappings().one().items()},
    }


async def renewal_summary(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime
) -> dict[str, Any]:
    now = now.astimezone(UTC)
    week = now + timedelta(days=7)
    due = PurchaseSchedule.scheduled_for
    early, later = (
        await db.execute(
            sa.select(sa.func.count().filter(due <= week), sa.func.count().filter(due > week))
            .select_from(PurchaseSchedule)
            .join(Deal, Deal.id == PurchaseSchedule.deal_id)
            .where(
                Deal.workspace_id == workspace_id,
                Deal.deleted_at.is_(None),
                PurchaseSchedule.workspace_id == workspace_id,
                PurchaseSchedule.status == PurchaseScheduleStatus.active,
                due.between(now, now + timedelta(days=30)),
                sa.or_(
                    PurchaseSchedule.contact_id.is_(None),
                    sa.exists().where(
                        Contact.workspace_id == workspace_id,
                        Contact.id == PurchaseSchedule.contact_id,
                        Contact.deleted_at.is_(None),
                    ),
                ),
            )
        )
    ).one()
    return {
        **_report(
            "Повторные покупки на 30 суток",
            now,
            "Число активных записей плана повторных покупок от текущего момента до 7 суток "
            "включительно и свыше 7 до 30 суток включительно. Продажа не гарантирована.",
        ),
        "next_7d": _count(early),
        "over_7_to_30d": _count(later),
    }
