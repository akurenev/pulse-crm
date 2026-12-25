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
from app.models import (
    Company,
    Contact,
    Deal,
    DealContact,
    Pipeline,
    Stage,
    StageType,
    Task,
    TaskStatus,
    User,
    Workspace,
)
from app.services.mcp_records import RECORD_TOOLS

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
        company_ref = {"id": str(company.id), "name": company.name}
        contact_ref = {"id": str(contact.id), "name": "Test Client"}
        deal_ref = {"id": str(deal.id), "title": deal.title, "status": "open"}
        results = await _call(db, wid, "search_deals", query="project 25%")
        item = results["items"][0]
        assert item == {
            **deal_ref,
            "amount": "15.60",
            "currency": "RUB",
            "company": company_ref,
            "primary_contact": contact_ref,
            "last_activity_at": NOW.isoformat(),
            "earliest_open_task_due_at": None,
            "reasons": ["no_open_task"],
        }
        card = await _call(db, wid, "get_deal", deal_id=item["id"])
        assert card["deal"] == {**item, "contacts": [contact_ref], "contacts_truncated": False}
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
