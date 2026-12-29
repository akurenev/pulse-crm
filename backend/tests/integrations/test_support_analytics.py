"""Support metrics obey queue permissions, workspace dates and first-reply deadlines."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations import support_analytics
from app.integrations.topic_inbound import make_topic
from app.integrations.topic_models import QueueMember, SupportQueue, SupportTicket
from app.models import Workspace, utcnow

from .test_topics import inbox as inbox

URL = "/api/v1/support/analytics"


async def add_ticket(
    db: AsyncSession, data: dict[str, Any], number: int, opened: datetime, **fields: Any
) -> None:
    topic = await make_topic(db, data["chat"], "support")
    topic.archived = fields.pop("archived", False)
    db.add(
        SupportTicket(
            workspace_id=data["ws"],
            queue_id=fields.pop("queue_id", UUID(data["queue"])),
            topic_id=topic.id,
            number=number,
            title="Скрытый текст",
            opened_at=opened,
            first_response_due_at=opened + timedelta(hours=1),
            **fields,
        )
    )


async def test_trend_and_sla(
    client: httpx.AsyncClient,
    inbox: dict[str, Any],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # UTC midnight is not the workspace boundary. March 29 is a 23-hour day in Berlin.
    now = datetime(2026, 3, 30, 10, tzinfo=UTC)
    midnight = datetime(2026, 3, 29, 22, tzinfo=UTC)
    yesterday = midnight - timedelta(hours=23)
    monkeypatch.setattr(support_analytics, "utcnow", lambda: now)
    await db.execute(
        sa.update(Workspace).where(Workspace.id == inbox["ws"]).values(timezone="Europe/Berlin")
    )
    agent = inbox["duty"].id
    older = yesterday - timedelta(seconds=1)
    await add_ticket(db, inbox, 1, older)  # Overdue, only counts in current workload.
    await add_ticket(
        db,
        inbox,
        2,
        yesterday,
        status="closed",
        resolved_at=yesterday,
        closed_at=midnight,
        first_response_at=yesterday,
        assignee_id=agent,
    )
    await add_ticket(
        db,
        inbox,
        3,
        midnight,
        status="waiting",
        assignee_id=agent,
        first_response_at=midnight + timedelta(hours=1),
    )  # Exactly within target.
    await add_ticket(
        db,
        inbox,
        4,
        midnight,
        status="resolved",
        assignee_id=agent,
        first_response_at=midnight + timedelta(hours=2),
        resolved_at=now,
    )
    await add_ticket(db, inbox, 5, midnight)  # Overdue, counts against SLA.
    await add_ticket(db, inbox, 6, now)  # Within target and pending.
    await add_ticket(db, inbox, 7, now, status="closed", closed_at=now)  # Never answered.
    await add_ticket(db, inbox, 8, older, status="closed", closed_at=now)
    await add_ticket(db, inbox, 9, now, archived=True)
    await db.commit()

    response = await client.get(URL, params={"days": 2})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["timezone"] == "Europe/Berlin"
    assert result["daily"] == [
        {"date": "2026-03-29", "opened": 1, "finished": 1},
        {"date": "2026-03-30", "opened": 5, "finished": 3},
    ]
    assert result["answered"] == 3 and result["average_seconds"] == 3600
    assert result["evaluated"] == 5 and result["on_time"] == 2
    assert result["agents"] == [
        dict(id=None, name=None, active=3, waiting=0, overdue=2, finished=2),
        dict(
            id=str(agent), name=inbox["duty"].full_name, active=1, waiting=1, overdue=0, finished=2
        ),
    ]
    assert "Скрытый текст" not in response.text
    today = (await client.get(URL, params={"days": 1})).json()
    assert today["daily"] == result["daily"][1:]
    assert today["average_seconds"] == 5400
    assert today["agents"][0]["overdue"] == 2


async def test_dispatcher_only(
    client: httpx.AsyncClient, inbox: dict[str, Any], db: AsyncSession
) -> None:
    owner = inbox["channel"].default_assignee_id
    other = SupportQueue(workspace_id=inbox["ws"], name="Другие заявки", sla_minutes={})
    db.add(other)
    await db.flush()
    membership = QueueMember(
        workspace_id=inbox["ws"], user_id=owner, queue_id=other.id, role="agent"
    )
    db.add(membership)
    await add_ticket(db, inbox, 1, utcnow(), queue_id=other.id, assignee_id=owner)
    await db.commit()

    result = (await client.get(URL)).json()
    assert result["agents"] == [] and len(result["daily"]) == 7
    assert all(day["opened"] == day["finished"] == 0 for day in result["daily"])
    assert result["evaluated"] == 0 and result["average_seconds"] is None
    for queue in [other.id, uuid4()]:
        assert (await client.get(URL, params={"queue_id": str(queue)})).status_code == 403
    for days in [0, 31]:
        assert (await client.get(URL, params={"days": days})).status_code == 422

    membership.role = "dispatcher"
    await db.commit()
    assert (await client.get(URL)).json()["agents"][0]["active"] == 1
    assert (await client.get(URL, params={"queue_id": inbox["queue"]})).json()["agents"] == []
    await db.execute(sa.update(QueueMember).where(QueueMember.user_id == owner).values(role="duty"))
    await db.commit()
    assert (await client.get(URL)).status_code == 403  # Even the workspace owner needs a role.
