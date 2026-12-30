"""The MAX reply library cannot leak across workspaces or send messages."""

from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.models import ChannelConnection, ChannelKind, ConnectionStatus, Conversation
from app.integrations.topic_inbound import make_topic
from app.integrations.topic_models import MaxQuickReplies, QueueMember, SupportQueue, SupportTicket
from app.main import app
from app.models import ActivityEvent, Membership, Role, Session, Workspace, utcnow
from app.security import AuthContext, get_auth_context

PATH = "/api/v1/max/quick-replies"
pytestmark = pytest.mark.asyncio


async def test_quick_replies_versioning_and_empty_override(
    client: httpx.AsyncClient, owner_auth: dict[str, Any], db: AsyncSession
) -> None:
    initial = (await client.get(PATH)).json()
    assert initial["can_manage"] and initial["version"] == 0 and len(initial["items"]) == 4
    assert await db.scalar(sa.select(MaxQuickReplies)) is None
    first = {"expected_version": 0, "items": [{"title": " Пример ", "body": " Ответ\nклиенту "}]}
    assert (await client.put(PATH, json=first)).status_code == 403
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    saved = await client.put(PATH, json=first)
    assert saved.status_code == 200, saved.text
    assert saved.json()["items"] == [{"title": "Пример", "body": "Ответ\nклиенту"}]
    assert (await client.put(PATH, json=first)).status_code == 409
    clear = {"expected_version": 1, "items": []}
    assert (await client.put(PATH, json=clear)).status_code == 200
    assert (await client.put(PATH, json={**first, "expected_version": 1})).status_code == 409
    assert (await client.get(PATH)).json() == {"items": [], "version": 2, "can_manage": True}
    audit = await db.scalars(
        sa.select(ActivityEvent.payload)
        .where(ActivityEvent.event_type == "max.quick_replies.saved")
        .order_by(ActivityEvent.occurred_at)
    )
    assert audit.all() == [{"version": 1, "count": 1}, {"version": 2, "count": 0}]


async def test_quick_replies_validation(
    client: httpx.AsyncClient, owner_auth: dict[str, Any]
) -> None:
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    for items in (
        [{"title": "  ", "body": "a"}],
        [{"title": "x", "body": "a\x00"}],
        [{"title": "x", "body": "a" * 3901}],
        [{"title": "x", "body": "a"}, {"title": " X ", "body": "b"}],
        [{"title": str(i), "body": "x"} for i in range(101)],
    ):
        response = await client.put(PATH, json={"expected_version": 0, "items": items})
        assert response.status_code == 422, response.text
    assert (await client.get(PATH)).json()["version"] == 0


async def test_quick_replies_access(
    client: httpx.AsyncClient,
    db: AsyncSession,
    integration_domain: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    domain = integration_domain
    ws = domain["workspace"].id
    user = domain["user"]
    membership = await db.scalar(sa.select(Membership).where(Membership.user_id == user.id))
    assert membership
    membership.role = Role.admin
    admin = AuthContext(user, domain["workspace"], membership, Session(), False)
    monkeypatch.setitem(app.dependency_overrides, get_auth_context, lambda: admin)
    other = Workspace(name="Другая команда", slug="other-team")
    channel = ChannelConnection(
        workspace_id=ws, name="MAX", kind=ChannelKind.max, status=ConnectionStatus.active
    )
    queue = SupportQueue(workspace_id=ws, name="Очередь", sla_minutes={})
    db.add_all([channel, queue, other])
    await db.flush()
    db.add(MaxQuickReplies(workspace_id=other.id, version=1, items=[]))
    chat = Conversation(
        workspace_id=ws, channel_connection_id=channel.id, external_thread_id="test"
    )
    db.add(chat)
    await db.flush()
    sale = await make_topic(db, chat, "sale", deal_id=domain["deal"].id)
    support = await make_topic(db, chat, "support")
    ticket = SupportTicket(
        workspace_id=ws,
        topic_id=support.id,
        queue_id=queue.id,
        number=1,
        title="Проверка",
        opened_at=utcnow(),
        first_response_due_at=utcnow(),
    )
    db.add_all(
        [
            ticket,
            QueueMember(workspace_id=ws, queue_id=queue.id, user_id=user.id, role="dispatcher"),
        ]
    )
    await db.commit()

    assert (await client.get(PATH)).json()["version"] == 0
    items = [{"title": "Пример", "body": "Пример для команды"}]
    update = {"expected_version": 0, "items": items}
    assert (await client.put(PATH, json=update)).status_code == 200
    membership.role = Role.employee
    await db.commit()
    assert (await client.get(PATH)).status_code == 403
    assert (await client.put(PATH, json=update)).status_code == 403
    sale_url = f"{PATH}?topic_id={sale.id}"
    ticket_url = f"{PATH}?topic_id={support.id}"
    expected = {"can_manage": False, "version": 1, "items": items}
    assert (await client.get(sale_url)).json() == expected
    assert (await client.get(ticket_url)).status_code == 404
    sale.archived = True
    ticket.assignee_id = user.id
    ticket.status = "in_progress"
    await db.commit()
    assert (await client.get(sale_url)).status_code == 404
    assert (await client.get(ticket_url)).json() == expected
    ticket.status = "closed"
    await db.commit()
    assert (await client.get(ticket_url)).status_code == 404
    unchanged = await db.get(MaxQuickReplies, other.id, populate_existing=True)
    assert unchanged and unchanged.items == [] and unchanged.version == 1
