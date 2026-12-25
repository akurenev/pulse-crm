from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.integrations.models import (
    ChannelConnection,
    ChannelKind,
    ContactPoint,
    ContactPointKind,
    Conversation,
    Message,
    MessageDirection,
    MessageStatus,
)
from app.models import (
    Company,
    Contact,
    Deal,
    DealContact,
    DealStageHistory,
    Membership,
    Pipeline,
    Role,
    Source,
    Stage,
    StageType,
    Task,
    TaskStatus,
    User,
    Workspace,
)
from app.services.mcp_records import RECORD_TOOLS
from app.services.mcp_reports import pipeline_risks, task_summary
from app.services.mcp_scope import DealWindow, year_start

NOW = datetime(2026, 1, 20, tzinfo=UTC)
PRIVATE = "redacted@example.test"


async def _call(db: AsyncSession, wid: uuid.UUID, tool: str, **kwargs: Any) -> dict[str, Any]:
    _, schema, handler = RECORD_TOOLS[tool]
    result = await handler(db, wid, NOW, schema.model_validate(kwargs))
    assert result["as_of"] == NOW.isoformat()
    output = json.dumps(result)
    assert PRIVATE not in output
    assert str(wid) not in output
    return result


async def _stage(db: AsyncSession, slug: str = "test") -> Stage:
    workspace = Workspace(name=PRIVATE, slug=slug)
    db.add(workspace)
    await db.flush()
    pipeline = Pipeline(name=PRIVATE, workspace_id=workspace.id)
    db.add(pipeline)
    await db.flush()
    stage = Stage(position=0, name=PRIVATE, workspace_id=workspace.id, pipeline_id=pipeline.id)
    db.add(stage)
    await db.flush()
    return stage


def _deal(stage: Stage, title: str, *, days: int = 0, **fields: Any) -> Deal:
    return Deal(
        workspace_id=stage.workspace_id,
        stage_id=stage.id,
        pipeline_id=stage.pipeline_id,
        title=title,
        last_activity_at=NOW - timedelta(days=days),
        tags=[PRIVATE],
        custom_fields={"private": PRIVATE},
        **fields,
    )


async def test_deals_and_clients_link_by_id_and_return_only_permitted_fields() -> None:
    async with SessionLocal() as db:
        stage = await _stage(db)
        wid = stage.workspace_id
        company = Company(
            workspace_id=wid,
            name="Test Company",
            inn="0123456789",
            phone=PRIVATE,
            email=PRIVATE,
            tags=[PRIVATE],
            website=PRIVATE,
        )
        db.add(company)
        await db.flush()
        deal = _deal(stage, "Project 25%", company_id=company.id, amount=Decimal("15.60"))
        contact = Contact(
            workspace_id=wid,
            first_name="Test",
            last_name="Client",
            company_id=company.id,
            primary_email=PRIVATE,
            primary_phone=PRIVATE,
            custom_fields={"hidden": PRIVATE},
        )
        db.add_all([deal, contact])
        await db.flush()
        db.add(
            DealContact(workspace_id=wid, deal_id=deal.id, contact_id=contact.id, is_primary=True)
        )
        await db.flush()
        company_ref = {
            "id": str(company.id),
            "name": company.name,
            "url": f"/contacts?company={company.id}",
        }
        contact_ref = {
            "id": str(contact.id),
            "name": "Test Client",
            "url": f"/contacts?contact={contact.id}",
        }
        deal_ref = {"id": str(deal.id), "title": deal.title, "status": "open"}
        results = await _call(db, wid, "search_deals", query="project 25%")
        item = results["items"][0]
        assert item == {
            **deal_ref,
            "url": f"/deals?deal={deal.id}",
            "stage": "[скрыто]",
            "amocrm_import": False,
            "created_at": deal.created_at.isoformat(),
            "creation_basis": "pulse",
            "manager_number": 0,
            "last_message_at": None,
            "amount": "15.60",
            "currency": "RUB",
            "company": company_ref,
            "primary_contact": contact_ref,
            "last_activity_at": NOW.isoformat(),
            "earliest_open_task_due_at": None,
            "reasons": ["no_open_task"],
        }
        card = await _call(db, wid, "get_deal", deal_id=item["id"])
        assert card["deal"] == {
            **item,
            "stage_history": [],
            "stage_history_truncated": False,
            "contacts": [contact_ref],
            "contacts_truncated": False,
        }
        clients = await _call(db, wid, "search_contacts", query="Test client")
        assert clients["items"] == [contact_ref]
        linked = {
            key: value for key, value in item.items() if key not in {"company", "primary_contact"}
        }
        person = await _call(db, wid, "get_contact", contact_id=contact_ref["id"])
        assert person["contact"] == {
            **contact_ref,
            "company": company_ref,
            "deals": [linked],
            "deals_truncated": False,
        }
        firms = await _call(db, wid, "search_companies", query="company")
        assert firms["items"] == [company_ref]
        firm = await _call(db, wid, "get_company", company_id=company_ref["id"])
        assert firm["company"] == {
            **company_ref,
            "deals": [linked],
            "contacts": [contact_ref],
            "contacts_truncated": False,
            "deals_truncated": False,
        }
        for tool in ("search_companies", "search_deals", "search_contacts"):
            assert (await _call(db, wid, tool, query="redacted"))["items"] == []


async def test_deleted_and_cross_workspace_records_and_links_are_hidden() -> None:
    async with SessionLocal() as db:
        stage, other = await _stage(db), await _stage(db, "foreign")
        wid, oid = stage.workspace_id, other.workspace_id
        company = Company(workspace_id=oid, name="Hidden")
        deleted_company = Company(workspace_id=wid, name="Hidden", deleted_at=NOW)
        foreign = Contact(workspace_id=oid, first_name="Hidden")
        deleted = Contact(workspace_id=wid, first_name="Hidden", deleted_at=NOW)
        local = Contact(workspace_id=wid, first_name="Local")
        db.add_all([company, deleted_company, foreign, deleted, local])
        await db.flush()
        local.company_id = company.id
        deal = _deal(stage, "Local", company_id=company.id)
        deleted_deal = _deal(stage, "Hidden", deleted_at=NOW)
        foreign_deal = _deal(other, "Hidden")
        mixed = _deal(other, "Hidden")
        mixed.workspace_id = wid
        db.add_all([deal, deleted_deal, foreign_deal, mixed])
        await db.flush()
        db.add_all(
            [
                DealContact(workspace_id=wid, deal_id=deal.id, contact_id=foreign.id),
                DealContact(workspace_id=wid, deal_id=deal.id, contact_id=deleted.id),
                DealContact(workspace_id=oid, deal_id=deal.id, contact_id=local.id),
                DealContact(workspace_id=wid, deal_id=foreign_deal.id, contact_id=local.id),
                DealContact(workspace_id=wid, deal_id=deleted_deal.id, contact_id=local.id),
            ]
        )
        await db.flush()
        for tool in ("search_companies", "search_deals", "search_contacts"):
            assert (await _call(db, wid, tool, query="Hidden"))["items"] == []
        for entity, records in (
            ("company", [company, deleted_company]),
            ("contact", [foreign, deleted]),
            ("deal", [deleted_deal, foreign_deal, mixed]),
        ):
            for record in records:
                item = await _call(db, wid, f"get_{entity}", **{f"{entity}_id": str(record.id)})
                assert item[entity] is None
        card = (await _call(db, wid, "get_deal", deal_id=str(deal.id)))["deal"]
        assert card["company"] is card["primary_contact"] is None
        assert card["contacts"] == []
        person = (await _call(db, wid, "get_contact", contact_id=str(local.id)))["contact"]
        assert person["company"] is None
        assert person["deals"] == []


async def test_problem_rules_include_all_reasons_without_duplicating_deals() -> None:
    async with SessionLocal() as db:
        stage, other = await _stage(db), await _stage(db, "foreign")
        wid = stage.workspace_id
        won = Stage(
            workspace_id=wid,
            pipeline_id=stage.pipeline_id,
            name="Won",
            position=1,
            stage_type=StageType.won,
        )
        user = User(full_name=PRIVATE, email=PRIVATE, password_hash="unused")
        db.add_all([won, user])
        await db.flush()
        late = _deal(stage, "Late", days=8)
        none = _deal(stage, "No task")
        recent = _deal(stage, "Boundary", days=7)
        db.add_all(
            [
                late,
                none,
                recent,
                _deal(won, "Won"),
                _deal(other, "Foreign"),
                _deal(stage, "Deleted", deleted_at=NOW),
            ]
        )
        await db.flush()
        for key, deal, days, status in (
            (wid, late, -1, TaskStatus.open),
            (wid, late, -2, TaskStatus.open),
            (wid, none, -1, TaskStatus.completed),
            (other.workspace_id, none, -1, TaskStatus.open),
            (wid, recent, 0, TaskStatus.open),
        ):
            db.add(
                Task(
                    workspace_id=key,
                    deal_id=deal.id,
                    title=PRIVATE,
                    assignee_id=user.id,
                    due_at=NOW + timedelta(days=days),
                    status=status,
                )
            )
        await db.flush()
        page = await _call(db, wid, "list_problem_deals", limit=1)
        assert page["truncated"] and page["next_offset"] == 1
        assert page["items"][0]["title"] == "Late"
        assert (
            page["items"][0]["earliest_open_task_due_at"] == (NOW - timedelta(days=2)).isoformat()
        )
        assert page["items"][0]["reasons"] == ["overdue", "inactive"]
        page = await _call(db, wid, "list_problem_deals", offset=page["next_offset"])
        assert not page["truncated"] and page["next_offset"] is None
        assert [item["title"] for item in page["items"]] == ["No task"]
        for reason, title in (
            ("inactive", "Late"),
            ("overdue", "Late"),
            ("no_open_task", "No task"),
        ):
            subset = await _call(db, wid, "list_problem_deals", reason=reason)
            assert [item["title"] for item in subset["items"]] == [title]


async def test_query_is_literal_names_are_guarded_and_embedded_lists_are_bounded() -> None:
    async with SessionLocal() as db:
        stage = await _stage(db)
        wid = stage.workspace_id
        company = Company(workspace_id=wid, name="Test +0 (000) 000-00-00")
        db.add(company)
        await db.flush()
        db.add_all(
            Contact(workspace_id=wid, first_name=f"Test {i}", company_id=company.id)
            for i in range(21)
        )
        db.add_all([_deal(stage, "TestX"), _deal(stage, "Test_ " + PRIVATE, currency="ZZZ")])
        await db.flush()
        page = await _call(db, wid, "search_deals", query="test_")
        assert len(page["items"]) == 1
        assert page["items"][0]["title"] == "[скрыто]"
        assert page["items"][0]["currency"] is None
        card = (await _call(db, wid, "get_company", company_id=str(company.id)))["company"]
        assert card["name"] == "[скрыто]"
        assert card["contacts_truncated"] and len(card["contacts"]) == 20


def test_record_tool_schemas_reject_unknown_arguments_and_coercion() -> None:
    for _, schema, _ in RECORD_TOOLS.values():
        assert schema.model_json_schema()["additionalProperties"] is False
    search = RECORD_TOOLS["search_contacts"][1]
    for kwargs in (
        {"limit": 21},
        {"limit": 0},
        {"limit": True},
        {"limit": "1"},
        {"offset": 81},
        {"offset": -1},
        {"workspace_id": str(uuid.uuid4())},
        {"query": "   "},
        {"query": PRIVATE},
        {"query": "a" * 81},
        {"query": "%%"},
        {"query": "abc\0def"},
    ):
        with pytest.raises(ValidationError):
            search.model_validate({"query": "Test", **kwargs})
    with pytest.raises(ValidationError):
        RECORD_TOOLS["get_company"][1].model_validate({"company_id": "test"})
    with pytest.raises(ValidationError):
        RECORD_TOOLS["list_problem_deals"][1].model_validate({"reason": "unknown"})


async def test_budget_is_not_a_page_estimate_and_import_dates_control_window() -> None:
    async with SessionLocal() as db:
        stage = await _stage(db)
        wid = stage.workspace_id
        source = Source(workspace_id=wid, key="amo_import", name=PRIVATE)
        db.add(source)
        await db.flush()
        boundary = NOW.replace(year=NOW.year - 1)
        earlier = boundary - timedelta(microseconds=1)
        old = _deal(stage, "Test old", created_at=earlier, amount=Decimal("100"))
        imported = _deal(
            stage,
            "Test imported",
            source_id=source.id,
            source_created_at=earlier,
            created_at=NOW,
            amount=Decimal("200"),
        )
        legacy = _deal(stage, "Test unknown", source_id=source.id, created_at=NOW)
        db.add_all(
            [
                old,
                imported,
                legacy,
                _deal(stage, "Test boundary", created_at=boundary, amount=Decimal("1.01")),
                _deal(stage, "Test other", days=7, amount=Decimal("0"), currency="EUR"),
                _deal(
                    stage, "Test unknown currency", days=30, amount=Decimal("50"), currency="XXX"
                ),
            ]
        )
        db.add_all(_deal(stage, "Test idle", days=31, amount=Decimal("0.11")) for _ in range(105))
        await db.flush()
        result = await _call(db, wid, "list_problem_deals", limit=1, offset=80)
        assert result["matched"] == 109 and len(result["items"]) == 1
        assert result["budget_by_currency"] == {"RUB": "12.56", "EUR": "0.00"}
        assert result["missing_amount"] == result["amount_with_unsupported_currency"] == 1
        older = await _call(db, wid, "list_problem_deals", window="older")
        assert older["matched"] == 2 and older["budget_by_currency"] == {"RUB": "300.00"}
        assert (await _call(db, wid, "get_deal", deal_id=str(old.id)))["deal"] is None
        card = await _call(db, wid, "get_deal", window="all", deal_id=str(imported.id))
        assert card["deal"]["created_at"] == earlier.isoformat()
        assert card["deal"]["creation_basis"] == "source"
        assert (await _call(db, wid, "search_deals", query="Test old"))["items"] == []
        batch = await _call(db, wid, "list_problem_deals", origin="undated_amocrm")
        assert [row["id"] for row in batch["items"]] == [str(legacy.id)]
        recent = await _call(
            db,
            wid,
            "list_problem_deals",
            origin="exclude_amocrm",
            reason="no_open_task",
            inactivity="last_7d",
            sort="recent",
        )
        assert [item["title"] for item in recent["items"]] == ["Test boundary", "Test other"]
        mid = await _call(db, wid, "list_problem_deals", inactivity="over_7_to_30d")
        assert mid["matched"] == 1
        risks = await pipeline_risks(db, wid, NOW)
        assert risks["inactive_budget_by_currency"] == {"RUB": "11.55"}
        assert risks["by_inactivity"]["last_7d"]["without_open_task"] is None
        all_risks = await pipeline_risks(db, wid, NOW, DealWindow(window="all"))
        assert all_risks["by_inactivity"]["last_7d"]["without_open_task"] == 5


async def test_message_guard_history_and_forgetfulness_check() -> None:
    async with SessionLocal() as db:
        stage = await _stage(db)
        wid = stage.workspace_id
        channel = ChannelConnection(workspace_id=wid, kind=ChannelKind.telegram, name=PRIVATE)
        deal = _deal(stage, "Test", days=31)
        person = Contact(workspace_id=wid, first_name=PRIVATE)
        db.add_all([channel, deal, person])
        await db.flush()
        chat = Conversation(
            workspace_id=wid,
            channel_connection_id=channel.id,
            deal_id=deal.id,
            external_thread_id=PRIVATE,
        )
        db.add_all(
            [
                chat,
                DealContact(workspace_id=wid, deal_id=deal.id, contact_id=person.id),
                DealStageHistory(
                    workspace_id=wid, deal_id=deal.id, to_stage_id=stage.id, changed_at=NOW
                ),
            ]
        )
        await db.flush()
        db.add(
            Message(
                workspace_id=wid,
                conversation_id=chat.id,
                direction=MessageDirection.outbound,
                status=MessageStatus.failed,
                body=PRIVATE,
            )
        )
        await db.flush()
        stamp = deal.last_activity_at.strftime("%Y-%m-%dT%H:%M:%SZ")

        async def filtered() -> int:
            result = await _call(
                db, wid, "list_problem_deals", activity_at=stamp, without_later_messages=True
            )
            return int(result["matched"])

        assert await filtered() == 1
        assert (await _call(db, wid, "data_quality", issue="forgotten_contacts"))[
            "matched_cards"
        ] == 1
        db.add(
            Message(
                workspace_id=wid,
                conversation_id=chat.id,
                direction=MessageDirection.inbound,
                status=MessageStatus.received,
                body=PRIVATE,
                received_at=NOW,
            )
        )
        await db.flush()
        assert await filtered() == 0
        assert (await _call(db, wid, "data_quality", issue="forgotten_contacts"))[
            "matched_cards"
        ] == 0
        card = (await _call(db, wid, "get_deal", deal_id=str(deal.id)))["deal"]
        assert card["last_message_at"] == NOW.isoformat()
        assert card["stage_history"] == [{"from": None, "to": "[скрыто]", "at": NOW.isoformat()}]


async def test_review_groups_by_current_member_and_counts_overdue_deals_once() -> None:
    async with SessionLocal() as db:
        stage = await _stage(db)
        wid = stage.workspace_id
        won = Stage(
            workspace_id=wid,
            pipeline_id=stage.pipeline_id,
            position=1,
            name=PRIVATE,
            stage_type=StageType.won,
        )
        user = User(full_name=PRIVATE, email=PRIVATE, password_hash="unused")
        db.add_all([won, user])
        await db.flush()
        late = _deal(stage, "Test late", assignee_id=user.id, amount=Decimal("2.55"))
        old = _deal(stage, "Test old", assignee_id=user.id, created_at=NOW - timedelta(days=500))
        db.add_all(
            [
                Membership(workspace_id=wid, user_id=user.id, role=Role.manager),
                late,
                old,
                _deal(won, "Test won", assignee_id=user.id, amount=Decimal("40"), currency="USD"),
                _deal(stage, "Test unassigned"),
            ]
        )
        await db.flush()
        for deal in (late, old):
            db.add_all(
                Task(
                    workspace_id=wid,
                    deal_id=deal.id,
                    assignee_id=user.id,
                    title=PRIVATE,
                    due_at=NOW - timedelta(days=9),
                )
                for _ in range(5)
            )
        await db.flush()
        assert (await task_summary(db, wid, NOW))["by_due_date"]["overdue_over_7d"] == 5
        assert (await task_summary(db, wid, NOW, DealWindow(window="all")))["by_due_date"][
            "overdue_over_7d"
        ] == 10
        report = await _call(db, wid, "manager_summary")
        assert str(user.id) not in json.dumps(report)
        unassigned, manager = report["items"]
        assert unassigned["manager_number"] == 0
        assert manager == {
            "manager_number": 1,
            "sample_deal_url": f"/deals?deal={late.id}",
            "total": 2,
            "won": 1,
            "lost": 0,
            "open": 1,
            "conversion_percent": 50.0,
            "at_risk": 1,
            "open_deals_with_overdue_tasks": 1,
            "won_budget_by_currency": {"USD": "40.00"},
            "risk_budget_by_currency": {"RUB": "2.55"},
        }
        page = await _call(db, wid, "list_problem_deals", manager_number=1)
        assert page["matched"] == 1 and page["budget_by_currency"] == {"RUB": "2.55"}
        for issue, expected in [
            ("missing_amount", 1),
            ("missing_manager", 1),
            ("missing_client", 2),
        ]:
            assert (await _call(db, wid, "data_quality", issue=issue))["matched_cards"] == expected


async def test_duplicate_hints_return_links_only_and_ignore_other_workspaces() -> None:
    async with SessionLocal() as db:
        stage, other = await _stage(db), await _stage(db, "foreign")
        wid = stage.workspace_id
        contacts = [
            Contact(workspace_id=key, first_name=PRIVATE) for key in (wid, wid, other.workspace_id)
        ]
        db.add_all(contacts)
        db.add(Contact(workspace_id=wid, first_name=PRIVATE))
        for key in (wid, wid, other.workspace_id):
            db.add(Company(workspace_id=key, name=PRIVATE, inn="0000000000"))
        await db.flush()
        for person in contacts:
            for kind in ContactPointKind:
                db.add(
                    ContactPoint(
                        workspace_id=person.workspace_id,
                        kind=kind,
                        contact_id=person.id,
                        value=PRIVATE,
                        normalized_value=PRIVATE,
                    )
                )
        await db.flush()
        for issue in ("duplicate_contacts", "duplicate_companies"):
            report = await _call(db, wid, "data_quality", issue=issue)
            assert report["matched_cards"] == 2
            assert "0000000000" not in json.dumps(report)
            first, second = report["items"]
            assert first["url"] == second["possible_duplicate_url"]
            assert second["url"] == first["possible_duplicate_url"]
        assert (await _call(db, wid, "data_quality", issue="missing_contact_details"))[
            "matched_cards"
        ] == 1


def test_window_leap_day_and_invalid_filters() -> None:
    assert year_start(datetime(2024, 2, 29, tzinfo=UTC)) == datetime(2023, 2, 28, tzinfo=UTC)
    for invalid in [
        {"window": "future"},
        {"currency": "XXX"},
        {"activity_at": "2020-02-31T10:00:00Z"},
        {"without_later_messages": "false"},
    ]:
        with pytest.raises(ValidationError):
            RECORD_TOOLS["list_problem_deals"][1].model_validate(invalid)
