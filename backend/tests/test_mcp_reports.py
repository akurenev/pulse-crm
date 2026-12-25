from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.integrations.models import PurchaseSchedule, PurchaseScheduleStatus
from app.models import (
    Company,
    Contact,
    Deal,
    Pipeline,
    Stage,
    StageType,
    Task,
    TaskStatus,
    User,
    Workspace,
)
from app.services.mcp_reports import pipeline_risks, renewal_summary, sales_summary, task_summary

NOW = datetime(2026, 1, 31, 23, 30, tzinfo=UTC)
PRIVATE = "private-data@example.test"


@dataclass
class _Space:
    workspace: Workspace
    pipeline: Pipeline
    stages: dict[StageType, Stage]
    user: User

    @property
    def id(self) -> uuid.UUID:
        return self.workspace.id

    def deal(self, status: StageType = StageType.open, **fields: Any) -> Deal:
        return Deal(
            workspace_id=self.id,
            pipeline_id=self.pipeline.id,
            stage_id=self.stages[status].id,
            title=PRIVATE,
            **fields,
        )

    def task(self, days: int = 0, **fields: Any) -> Task:
        return Task(
            workspace_id=self.id,
            assignee_id=self.user.id,
            title=PRIVATE,
            description=PRIVATE,
            due_at=NOW + timedelta(days=days),
            **fields,
        )

    def purchase(self, deal: Deal, days: int, **fields: Any) -> PurchaseSchedule:
        return PurchaseSchedule(
            workspace_id=self.id,
            assignee_id=self.user.id,
            deal_id=deal.id,
            remind_at=NOW,
            scheduled_for=NOW + timedelta(days=days),
            **fields,
        )


async def _space(db: AsyncSession, slug: str = "test") -> _Space:
    workspace = Workspace(name=PRIVATE, slug=slug)
    user = User(email=f"{slug}@example.test", full_name=PRIVATE, password_hash="unused")
    db.add_all([workspace, user])
    await db.flush()
    pipeline = Pipeline(workspace_id=workspace.id, name=PRIVATE)
    db.add(pipeline)
    await db.flush()
    stages = {
        status: Stage(
            workspace_id=workspace.id,
            pipeline_id=pipeline.id,
            stage_type=status,
            position=position,
            name=PRIVATE,
        )
        for position, status in enumerate(StageType)
    }
    db.add_all(stages.values())
    await db.flush()
    return _Space(workspace, pipeline, stages, user)


def _check_metadata(report: dict[str, Any], space: _Space) -> None:
    assert report["label"] and report["definition"] and report["privacy"]
    assert report["as_of"] == NOW.isoformat()
    output = json.dumps(report)
    assert PRIVATE not in output
    assert str(space.id) not in output
    assert str(space.user.id) not in output


async def test_sales_months_are_utc_cohorts_and_small_groups_cannot_be_subtracted() -> None:
    async with SessionLocal() as db:
        own, other = await _space(db), await _space(db, "other")
        nov = datetime(2025, 11, 1, tzinfo=UTC)
        dec = datetime(2025, 12, 1, tzinfo=UTC)
        db.add_all(own.deal(created_at=nov) for _ in range(5))
        db.add_all(own.deal(StageType.won, created_at=nov) for _ in range(5))
        db.add_all(own.deal(StageType.lost, created_at=nov) for _ in range(4))
        for code, count, amount in (
            ("RUB", 5, "21.11"),
            ("USD", 5, "8.20"),
            ("EUR", 4, "90.25"),
            ("EUR", 1, None),
            ("ZZZ", 5, "88.12"),
        ):
            db.add_all(
                own.deal(
                    StageType.won,
                    created_at=dec,
                    currency=code,
                    amount=Decimal(amount) if amount else None,
                )
                for _ in range(count)
            )
        db.add_all(own.deal(StageType.lost, created_at=dec) for _ in range(5))
        db.add_all(
            [
                own.deal(created_at=nov - timedelta(microseconds=1)),
                own.deal(created_at=datetime(2026, 1, 1, tzinfo=UTC)),
                own.deal(created_at=dec, deleted_at=NOW),
                other.deal(created_at=dec),
            ]
        )
        mixed = other.deal(created_at=dec)
        mixed.workspace_id = own.id
        db.add(mixed)
        await db.flush()
        report = await sales_summary(db, own.id, NOW.astimezone(timezone(timedelta(hours=5))))
        _check_metadata(report, own)
        assert report["current_month_partial"]["month"] == "2026-01"
        assert report["current_month_partial"]["created"] is None
        assert report["cohorts"] == [
            {
                "month": "2025-11",
                "created": None,
                "open": 5,
                "won": 5,
                "lost": None,
                "conversion_percent": None,
                "won_budget_by_currency": None,
            },
            {
                "month": "2025-12",
                "created": 25,
                "open": 0,
                "won": 20,
                "lost": 5,
                "conversion_percent": 80.0,
                "won_budget_by_currency": {"RUB": "105.55", "USD": "41.00"},
            },
        ]


async def test_pipeline_counts_deals_once_and_uses_only_local_open_tasks() -> None:
    async with SessionLocal() as db:
        own, other = await _space(db), await _space(db, "other")
        active = [own.deal(last_activity_at=NOW - timedelta(days=7)) for _ in range(5)]
        idle = [own.deal(last_activity_at=NOW - timedelta(days=30)) for _ in range(5)]
        db.add_all(
            [
                *active,
                *idle,
                own.deal(last_activity_at=NOW - timedelta(days=31)),
                own.deal(StageType.won),
                own.deal(StageType.lost),
                own.deal(deleted_at=NOW),
                other.deal(),
            ]
        )
        await db.flush()
        db.add_all(own.task(-1, deal_id=deal.id) for deal in active)
        db.add_all(
            [
                own.task(deal_id=active[0].id),
                other.task(deal_id=idle[0].id),
                own.task(deal_id=idle[1].id, status=TaskStatus.completed),
            ]
        )
        await db.flush()
        report = await pipeline_risks(db, own.id, NOW)
        _check_metadata(report, own)
        assert report["by_inactivity"] == {
            "last_7d": {"with_open_task": 5, "without_open_task": 0},
            "over_7_to_30d": {"with_open_task": 0, "without_open_task": 5},
            "over_30d": {"with_open_task": 0, "without_open_task": None},
        }


async def test_tasks_match_open_list_even_if_a_linked_card_is_deleted() -> None:
    async with SessionLocal() as db:
        own, other = await _space(db), await _space(db, "other")
        deleted = own.deal(deleted_at=NOW)
        contact = Contact(workspace_id=own.id, first_name=PRIVATE, deleted_at=NOW)
        company = Company(workspace_id=own.id, name=PRIVATE, deleted_at=NOW)
        db.add_all([deleted, contact, company])
        await db.flush()
        db.add_all(own.task(days) for days in [-8] * 5 + [-7] * 4 + [0, 7, 7, 7, 7])
        db.add_all(
            [
                own.task(8, deal_id=deleted.id),
                own.task(8, contact_id=contact.id),
                own.task(8, company_id=company.id),
                own.task(8),
                own.task(8),
                own.task(8, status=TaskStatus.cancelled),
                own.task(8, status=TaskStatus.completed),
                other.task(8),
            ]
        )
        await db.flush()
        report = await task_summary(db, own.id, NOW)
        _check_metadata(report, own)
        assert report["by_due_date"] == {
            "overdue_over_7d": 5,
            "overdue_up_to_7d": None,
            "due_next_7d": 5,
            "due_later": 5,
        }


async def test_renewals_limit_to_active_schedules_for_live_deals_and_fixed_utc_windows() -> None:
    async with SessionLocal() as db:
        own, other = await _space(db), await _space(db, "other")
        deal, deleted, foreign = own.deal(), own.deal(deleted_at=NOW), other.deal()
        db.add_all([deal, deleted, foreign])
        await db.flush()
        db.add_all(own.purchase(deal, day) for day in (-1, 0, 1, 2, 3, 7, 8, 9, 10, 11, 30, 31))
        db.add_all(
            [
                own.purchase(deleted, 2),
                own.purchase(foreign, 2),
                other.purchase(deal, 2),
                other.purchase(foreign, 2),
                own.purchase(deal, 4, status=PurchaseScheduleStatus.completed),
                own.purchase(deal, 5, status=PurchaseScheduleStatus.cancelled),
            ]
        )
        await db.flush()
        report = await renewal_summary(db, own.id, NOW)
        _check_metadata(report, own)
        assert report["next_7d"] == report["over_7_to_30d"] == 5
        hidden = await renewal_summary(db, other.id, NOW)
        assert hidden["next_7d"] is None
        assert hidden["over_7_to_30d"] == 0


async def test_archived_pipelines_do_not_contribute_to_deal_reports() -> None:
    async with SessionLocal() as db:
        space = await _space(db)
        space.pipeline.is_active = False
        db.add_all(space.deal(created_at=NOW - timedelta(days=40)) for _ in range(5))
        await db.flush()
        sales = await sales_summary(db, space.id, NOW)
        assert sales["cohorts"][1]["created"] == 0
        risks = await pipeline_risks(db, space.id, NOW)
        for bucket in risks["by_inactivity"].values():
            assert bucket == {"with_open_task": 0, "without_open_task": 0}
