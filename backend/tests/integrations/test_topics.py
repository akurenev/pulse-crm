"""Exercise the HTTP boundary between sales, queue dispatchers and agents."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.events import _employee_visible_event_ids, _public_event_payload
from app.db import SessionLocal
from app.integrations.android_push import _data
from app.integrations.android_subscriptions import register_android_device
from app.integrations.channels.base import SendResult
from app.integrations.models import (
    ChannelConnection,
    ChannelKind,
    ConnectionStatus,
    Conversation,
    Message,
    MessageDirection,
    MessageStatus,
    NotificationDelivery,
)
from app.integrations.runtime import RuntimeHandlers
from app.integrations.secrets import SecretCipher
from app.integrations.topic_inbound import make_topic, migrate_connection
from app.integrations.topic_models import ConversationTopic as Topic
from app.integrations.topic_models import QueueMember, SupportTicket
from app.integrations.topics import check_support_sla, on_sent, ticket_notice
from app.integrations.web_push import WebPushSender, register_subscription
from app.main import app
from app.models import (
    Contact,
    Deal,
    DealContact,
    DeliveryStatus,
    Membership,
    Pipeline,
    RealtimeEvent,
    Role,
    Session,
    Stage,
    User,
    Workspace,
    utcnow,
)
from app.security import AuthContext, get_auth_context
from app.services.jobs import ClaimedJob

API = "/api/v1"
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def inbox(
    client: httpx.AsyncClient, owner_auth: dict[str, Any], db: AsyncSession
) -> dict[str, Any]:
    ws = UUID(owner_auth["workspace"]["id"])
    user = UUID(owner_auth["user"]["id"])
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    pipeline = Pipeline(workspace_id=ws, name="Проверка MAX")
    duty = User(email="duty@example.com", full_name="Тест дежурного", password_hash="unused")
    db.add_all([pipeline, duty])
    await db.flush()
    membership = Membership(workspace_id=ws, user_id=duty.id, role=Role.employee)
    stage = Stage(workspace_id=ws, pipeline_id=pipeline.id, name="Тест", position=1)
    db.add_all([stage, membership])
    await db.commit()
    settings = {
        "name": "Сервис",
        "members": [
            {"role": "dispatcher", "user_id": str(user)},
            {"role": "duty", "user_id": str(duty.id)},
        ],
        "sla_minutes": {"urgent": 10, "normal": 120, "low": 480, "high": 30},
        "close_hours": 48,
    }
    queue = await client.post(API + "/admin/support/queues", json=settings)
    assert queue.status_code == 201, queue.text
    qid = queue.json()["id"]
    channel = ChannelConnection(
        workspace_id=ws,
        name="MAX",
        kind=ChannelKind.max,
        status=ConnectionStatus.active,
        settings={"max_mode": "mixed", "max_queue_id": qid},
        default_pipeline_id=pipeline.id,
        default_stage_id=stage.id,
        default_assignee_id=user,
    )
    db.add(channel)
    await db.flush()
    chat = Conversation(
        workspace_id=ws,
        channel_connection_id=channel.id,
        external_thread_id="test",
        participant={"display_name": "Клиент Тест", "recipient_id": "1"},
    )
    db.add(chat)
    await db.flush()
    topic = await make_topic(db, chat, "review", assignee=user)
    msg = Message(
        workspace_id=ws,
        conversation_id=chat.id,
        topic_id=topic.id,
        body="Нужна помощь",
        provider_message_id="test1",
        direction=MessageDirection.inbound,
        status=MessageStatus.received,
        received_at=utcnow() - timedelta(minutes=60),
    )
    db.add(msg)
    await db.commit()
    return {
        "ws": ws,
        "topic": str(topic.id),
        "msg": str(msg.id),
        "queue": qid,
        "settings": settings,
        "chat": chat,
        "channel": channel,
        "duty": duty,
        "membership": membership,
    }


async def create(client: httpx.AsyncClient, inbox: dict[str, Any]) -> str:
    response = await client.post(
        f"{API}/topics/{inbox['topic']}/resolve",
        json={
            "expected_version": 1,
            "ticket_title": "Тест заявки",
            "priority": "urgent",
            "queue_id": inbox["queue"],
        },
    )
    assert response.status_code == 200, response.text
    return str(response.json()["ticket_id"])


async def test_link_review_to_deal_without_contacts(
    client: httpx.AsyncClient,
    inbox: dict[str, Any],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws, agent, channel = inbox["ws"], inbox["duty"], inbox["channel"]
    workspace = await db.get(Workspace, ws)
    topic = await db.get(Topic, UUID(inbox["topic"]))
    assert workspace and topic
    topic.assignee_id = agent.id
    contact = Contact(workspace_id=ws, first_name="Тест", assignee_id=agent.id)
    hidden = Contact(workspace_id=ws, first_name="Другой", assignee_id=channel.default_assignee_id)
    route = dict(
        workspace_id=ws,
        pipeline_id=channel.default_pipeline_id,
        stage_id=channel.default_stage_id,
        assignee_id=agent.id,
    )
    free = Deal(title="Заказ 1", **route)
    occupied = Deal(title="Заказ 2", **route)
    db.add_all([contact, hidden, free, occupied])
    await db.flush()
    db.add(DealContact(workspace_id=ws, deal_id=occupied.id, contact_id=hidden.id))
    await db.commit()
    employee = AuthContext(
        user=agent,
        membership=inbox["membership"],
        workspace=workspace,
        session=None,
        via_cookie=False,
    )
    monkeypatch.setitem(app.dependency_overrides, get_auth_context, lambda: employee)
    rows = (await client.get(API + "/deals")).json()["items"]
    assert len(rows) == 2 and all(row["contact_ids"] == [] for row in rows)
    url = API + "/deals?without_contacts=true&search=Заказ&limit=1"
    result = (await client.get(url)).json()
    assert [row["id"] for row in result["items"]] == [str(free.id)]
    assert result["next_cursor"] is None
    path = f"{API}/topics/{topic.id}/resolve"
    fields = {"expected_version": topic.version, "contact_id": str(contact.id)}
    invalid = await client.post(path, json={**fields, "deal_id": str(occupied.id)})
    assert invalid.status_code == 409
    linked = await client.post(path, json={**fields, "deal_id": str(free.id)})
    assert linked.status_code == 200, linked.text
    assert linked.json()["deal_id"] == str(free.id)
    assert (await client.get(url)).json()["items"] == []
    assert (await client.get(f"{API}/deals/{free.id}")).json()["contact_ids"] == [str(contact.id)]


async def test_sale_split_and_retry(
    client: httpx.AsyncClient, inbox: dict[str, Any], db: AsyncSession
) -> None:
    path = f"{API}/topics/{inbox['topic']}"
    topics = await client.get(API + "/topics?kind=review&q=помощь")
    assert topics.json()["items"][0]["unread"] == 1
    assert (await client.post(path + "/read", json={"message_id": inbox["msg"]})).status_code == 204
    assert (await client.get(path)).json()["unread"] == 0
    data = {"client_key": "example", "body": "Проверю", "expected_version": 1}
    assert (await client.post(path + "/messages", data=data)).status_code == 409
    link = await client.post(
        path + "/resolve",
        json={
            "expected_version": 1,
            "new_contact_name": "Тест",
            "new_deal_title": "Тестовый заказ",
        },
    )
    assert link.status_code == 200, link.text
    deal = link.json()["deal_id"]
    data["expected_version"] = 2
    message = await client.post(path + "/messages", data=data)
    assert message.status_code == 202, message.text
    mid = message.json()["id"]
    assert (await client.post(path + "/messages", data=data)).json()["id"] == mid
    assert (
        await client.post(path + "/messages", data={**data, "body": "Другой текст"})
    ).status_code == 409
    await db.execute(
        sa.update(Message).where(Message.id == UUID(mid)).values(status=MessageStatus.unknown)
    )
    await db.commit()
    retry = f"{API}/messages/{mid}/retry"
    assert (await client.post(retry)).status_code == 409
    assert (await client.post(retry + "?confirm_unknown=true")).json()["status"] == "queued"
    fields = {
        "expected_version": 3,
        "message_ids": [inbox["msg"]],
        "ticket_title": "Тест",
        "queue_id": inbox["queue"],
        "link_deal": True,
    }
    split = await client.post(path + "/split-to-ticket", json=fields)
    assert split.status_code == 200, split.text
    assert (await client.post(path + "/split-to-ticket", json=fields)).status_code == 409
    assert (await client.get(path)).json()["transfer_count"] == 1
    assert [m["id"] for m in (await client.get(path + "/messages")).json()["items"]] == [mid]
    assert not (await client.get(f"{API}/deals/{deal}/messages")).json()["items"]
    ticket = (await client.get(f"{API}/tickets?deal_id={deal}")).json()["items"][0]
    assert ticket["id"] == split.json()["ticket_id"]
    assert ticket["topic_id"] != inbox["topic"]
    assert ticket["deal_id"] == deal
    totals = (await client.get(API + "/topics/summary")).json()
    assert totals["dialogs_unread"] == 0 and totals["support_unread"] == 1


async def test_inbox_counts_inbound_messages_and_keeps_read_positions_monotonic(
    client: httpx.AsyncClient, inbox: dict[str, Any], db: AsyncSession
) -> None:
    path = API + "/topics/" + inbox["topic"]
    summary = API + "/topics/summary"
    unread = API + "/topics?scope=unread"
    fields = dict(
        workspace_id=inbox["ws"],
        conversation_id=inbox["chat"].id,
        topic_id=UUID(inbox["topic"]),
        direction=MessageDirection.inbound,
        status=MessageStatus.received,
    )
    followup = Message(**fields, body="Дополнение")
    db.add_all([followup, Message(**fields, metadata_json={"removed": True})])
    await db.commit()
    totals = (await client.get(summary)).json()
    assert totals["review"] == 1 and totals["dialogs_unread"] == 2
    assert totals["support_unread"] == 0
    assert (await client.get(unread)).json()["items"][0]["unread"] == 2

    response = await client.post(
        path + "/resolve",
        json={"expected_version": 1, "new_contact_name": "Тест", "new_deal_title": "Заказ"},
    )
    assert response.status_code == 200
    totals = (await client.get(summary)).json()
    assert totals["review"] == 0 and totals["dialogs_unread"] == 2
    assert (await client.get(unread)).json()["items"][0]["kind"] == "sale"
    first = {"message_id": inbox["msg"]}
    latest = {"message_id": str(followup.id)}
    assert (await client.post(path + "/read", json=first)).status_code == 204
    assert (await client.get(summary)).json()["dialogs_unread"] == 1
    assert (await client.post(path + "/read", json=latest)).status_code == 204
    assert (await client.post(path + "/read", json=first)).status_code == 204
    assert (await client.get(unread)).json()["items"] == []
    assert (await client.get(summary)).json()["dialogs_unread"] == 0
    assert (
        await db.scalar(
            sa.select(sa.func.count())
            .select_from(RealtimeEvent)
            .where(RealtimeEvent.event_type == "topic.read")
        )
        == 2
    )


async def test_duty_claim_note_revoke(
    client: httpx.AsyncClient, inbox: dict[str, Any], db: AsyncSession
) -> None:
    path = API + "/tickets/" + await create(client, inbox)
    topic = API + "/topics/" + inbox["topic"]
    summary = API + "/topics/summary"
    unread = API + "/tickets?scope=unread&status=all"
    totals = (await client.get(summary)).json()
    assert totals["support_unread"] == 1 and totals["dialogs_unread"] == 0
    assert (await client.get(API + "/topics?scope=unread")).json()["items"] == []
    assert (await client.get(unread)).json()["items"][0]["unread"] == 1
    workspace = await db.get(Workspace, inbox["ws"])
    assert workspace
    supervisor = AuthContext(
        user=inbox["duty"],
        membership=inbox["membership"],
        workspace=workspace,
        session=None,
        via_cookie=False,
    )  # type: ignore[arg-type]
    app.dependency_overrides[get_auth_context] = lambda: supervisor
    try:
        entry = (await client.get(API + "/tickets?scope=unassigned")).json()["items"][0]
        assert entry["can_claim"] and not entry["can_manage"]
        assert entry["title"] != "Тест заявки"
        assert entry["unread"] == 0
        totals = (await client.get(summary)).json()
        assert totals["unassigned"] == 1 and totals["support_unread"] == 0
        assert (await client.get(unread)).json()["items"] == []
        position = {"message_id": inbox["msg"]}
        assert (await client.post(topic + "/read", json=position)).status_code == 404
        assert (await client.get(topic + "/messages")).status_code == 404
        assert (await client.get(API + "/admin/support/queues")).status_code == 403
        response = await client.post(path + "/claim", json={"expected_version": 1})
        assert response.status_code == 200, response.text
        assert response.json()["can_reply"]
        assert (await client.post(path + "/claim", json={"expected_version": 1})).status_code == 409
        assert (
            await client.patch(path, json={"expected_version": 2, "priority": "low"})
        ).status_code == 403
        assert (await client.get(topic + "/messages")).status_code == 200
        note = await client.post(
            path + "/notes", json={"expected_version": 2, "body": "Только сотрудникам"}
        )
        assert note.json()["notes"][0]["body"] == "Только сотрудникам"
        assert "Только сотрудникам" not in (await client.get(topic + "/messages")).text
        assert (await client.get(summary)).json()["support_unread"] == 1
        assert (await client.get(unread)).json()["items"][0]["unread"] == 1
        assert (await client.post(topic + "/read", json=position)).status_code == 204
        assert (await client.get(summary)).json()["support_unread"] == 0
        assert (await client.get(path)).json()["unread"] == 0
        signal = await db.scalar(
            sa.select(RealtimeEvent).where(RealtimeEvent.event_type == "topic.read")
        )
        assert signal
        assert _public_event_payload(signal, user_id=supervisor.user_id) == {}
        assert _public_event_payload(signal, user_id=uuid4()) is None
        assert await _employee_visible_event_ids(db, [signal], supervisor) == {signal.id}
    finally:
        app.dependency_overrides.pop(get_auth_context)
    assert (await client.get(summary)).json()["support_unread"] == 1
    assert (await client.get(path)).json()["unread"] == 1
    settings = inbox["settings"]
    queue = API + "/admin/support/queues/" + inbox["queue"]
    response = await client.patch(
        queue, json={**settings, "members": settings["members"][:1], "expected_version": 1}
    )
    assert response.status_code == 200, response.text
    assert (await client.get(path)).json()["assignee_id"] is None
    app.dependency_overrides[get_auth_context] = lambda: supervisor
    try:
        for url in (path, topic, topic + "/messages"):
            assert (await client.get(url)).status_code == 404
        assert (await client.get(API + "/tickets")).json()["items"] == []
    finally:
        app.dependency_overrides.pop(get_auth_context)


async def test_resolution_after_delivery_and_sla(
    client: httpx.AsyncClient, inbox: dict[str, Any], db: AsyncSession
) -> None:
    tid = await create(client, inbox)
    path = f"{API}/tickets/{tid}"
    async with db.begin():
        await check_support_sla(db, utcnow())
    async with db.begin():
        await check_support_sla(db, utcnow())
    count = await db.scalar(
        sa.select(sa.func.count())
        .select_from(NotificationDelivery)
        .where(NotificationDelivery.subject == "Просрочен первый ответ")
    )
    assert count == 2
    await db.commit()
    assert (await client.post(path + "/claim", json={"expected_version": 1})).status_code == 200
    payload = {
        "expected_version": 2,
        "client_key": "resolution",
        "body": "Готово",
        "result": "Исправлено",
    }
    for _ in range(2):
        result = await client.post(path + "/resolve", json=payload)
        assert result.status_code == 202, result.text
        assert result.json()["status"] == "in_progress"
    msg = (await db.scalars(sa.select(Message).where(Message.client_key == "resolution"))).one()
    assert msg.body == "№1 · Поддержка\nГотово"
    assert "Исправлено" not in msg.body
    msg.status = MessageStatus.sent
    msg.sent_at = utcnow()
    await on_sent(db, msg)
    await db.commit()
    assert (await client.get(path)).json()["status"] == "resolved"
    await check_support_sla(db, utcnow() + timedelta(hours=49))
    await db.commit()
    assert (await client.get(path)).json()["status"] == "closed"


async def test_legacy_without_provenance_is_review(inbox: dict[str, Any], db: AsyncSession) -> None:
    await db.execute(sa.update(Message).values(topic_id=None))
    await migrate_connection(db, inbox["channel"])
    message = await db.get(Message, UUID(inbox["msg"]))
    assert message and message.topic_id
    topic = await db.get(Topic, message.topic_id)
    assert topic and topic.kind == "review" and not topic.deal_id
    assert not await db.scalar(sa.select(SupportTicket.id))


async def test_review_reminder_and_acl_after_routing(
    client: httpx.AsyncClient, inbox: dict[str, Any], db: AsyncSession
) -> None:
    now = utcnow()
    for delay in [6, 7]:
        await check_support_sla(db, now + timedelta(minutes=delay))
        await db.commit()
    reminders = (await client.get(API + "/notifications")).json()
    assert [r["target_entity_id"] for r in reminders if r["target_entity_type"] == "topic"] == [
        inbox["topic"]
    ]
    tid = await create(client, inbox)
    items = (await client.get(API + "/notifications")).json()
    assert all(r["target_entity_type"] != "topic" for r in items)
    assert tid in [r["target_entity_id"] for r in items]
    for sort in ["due", "reverse", "recent"]:
        assert (await client.get(API + "/tickets?sort=" + sort)).json()["items"][0]["id"] == tid
    # Even a workspace owner must be a member to see support data.
    settings = inbox["settings"]
    updated = await client.patch(
        API + "/admin/support/queues/" + inbox["queue"],
        json={
            **settings,
            "members": [{"user_id": str(inbox["duty"].id), "role": "dispatcher"}],
            "expected_version": 1,
        },
    )
    assert updated.status_code == 200
    assert (await client.get(API + "/tickets/" + tid)).status_code == 404
    assert (await client.get(API + "/topics/" + inbox["topic"] + "/messages")).status_code == 404
    assert tid not in (await client.get(API + "/notifications")).text


async def test_first_response_deadline_survives_lower_priority(
    client: httpx.AsyncClient, inbox: dict[str, Any]
) -> None:
    path = API + "/tickets/" + await create(client, inbox)
    due = (await client.get(path)).json()["first_response_due_at"]
    result = await client.patch(path, json={"expected_version": 1, "priority": "low"})
    assert result.json()["first_response_due_at"] == due
    assert (
        await client.patch(path, json={"expected_version": 2, "status": "waiting"})
    ).status_code == 409
    assert (
        await client.patch(path, json={"expected_version": 2, "status": "closed"})
    ).status_code == 422
    closed = await client.patch(
        path, json={"expected_version": 2, "status": "closed", "reason": "Тест"}
    )
    assert closed.json()["status"] == "closed"
    assert (await client.post(path + "/claim", json={"expected_version": 3})).status_code == 409


async def test_one_bot_switch_from_order_to_two_tickets(
    client: httpx.AsyncClient, inbox: dict[str, Any], db: AsyncSession
) -> None:
    from app.integrations.channels.base import NormalizedInboundMessage
    from app.integrations.models import InboundEvent
    from app.integrations.topic_inbound import route_max

    path = API + "/topics/" + inbox["topic"]
    sale = await client.post(
        path + "/resolve", json={"expected_version": 1, "new_deal_title": "Тест"}
    )
    assert sale.status_code == 200
    channel = inbox["channel"]
    event = InboundEvent(workspace_id=channel.workspace_id, channel_connection_id=channel.id)
    counter = 0

    async def send(text: str = "", action: str = "", quote: str | None = None) -> None:
        nonlocal counter
        counter += 1
        update = NormalizedInboundMessage(
            provider="max",
            event_id=f"event{counter}",
            message_id=f"m{counter}",
            thread_id="test",
            sender_id="1",
            sender_display_name="Тест",
            text=text,
            occurred_at=utcnow() + timedelta(seconds=counter),
            reply_to_message_id=quote,
            metadata={
                "update_type": "message_callback",
                "payload": action,
                "callback_id": str(counter),
            }
            if action
            else {"update_type": "message_created"},
        )
        await route_max(db, event, channel, update)
        await db.commit()

    async def new_ticket(text: str) -> None:
        await send("/menu")
        menu = await db.scalar(
            sa.select(Message)
            .join(Topic, Topic.id == Message.topic_id)
            .where(Topic.kind == "menu")
            .order_by(Message.created_at.desc())
            .limit(1)
        )
        assert menu
        option = next(
            btn[0] for btn in menu.metadata_json["buttons"] if "Новая заявка" in btn[0]["text"]
        )
        await send(action=option["payload"])
        await send(text)

    await new_ticket("Первый вопрос")
    await new_ticket("Второй вопрос")
    tickets = (await client.get(API + "/tickets?sort=due&limit=1")).json()
    assert tickets["items"][0]["title"] == "Первый вопрос"
    older = await client.get(
        API + "/tickets", params={"cursor": tickets["next_cursor"], "sort": "due", "limit": 1}
    )
    assert older.json()["items"][0]["title"] == "Второй вопрос"
    await send("Уточнение", quote="m3")
    # A quote conflicting with the recent explicit choice goes to review.
    assert (await client.get(API + "/topics?kind=review")).json()["items"][0][
        "preview"
    ] == "Уточнение"
    assert [m["body"] for m in (await client.get(path + "/messages")).json()["items"]] == [
        "Нужна помощь"
    ]


@pytest.mark.parametrize("button,status", [(0, "closed"), (1, "in_progress")])
async def test_resolution_buttons(
    client: httpx.AsyncClient, inbox: dict[str, Any], db: AsyncSession, button: int, status: str
) -> None:
    from app.integrations.channels.base import NormalizedInboundMessage
    from app.integrations.topic_inbound import handle_choice

    path = API + "/tickets/" + await create(client, inbox)
    await client.post(path + "/claim", json={"expected_version": 1})
    response = await client.post(
        path + "/resolve",
        json={
            "expected_version": 2,
            "body": "Готово",
            "result": "Поправили",
            "client_key": "finish",
        },
    )
    assert response.status_code == 202
    msg = await db.scalar(sa.select(Message).where(Message.client_key == "finish"))
    assert msg
    msg.status = MessageStatus.sent
    await on_sent(db, msg)
    await db.commit()
    topic = await db.get(Topic, msg.topic_id)
    assert topic
    callback = NormalizedInboundMessage(
        provider="max",
        event_id="callback",
        message_id="callback",
        thread_id="test",
        sender_id="1",
        sender_display_name="Тест",
        text="",
        occurred_at=utcnow(),
        metadata={
            "update_type": "message_callback",
            "callback_id": "1",
            "payload": msg.metadata_json["buttons"][button][0]["payload"],
        },
    )
    await handle_choice(db, inbox["chat"], inbox["channel"], callback, [topic], None)
    await db.commit()
    assert (await client.get(path)).json()["status"] == status


@pytest.mark.parametrize("kind", ["topic", "ticket"])
@pytest.mark.parametrize("revoke", [True, False])
async def test_max_notice_push_delivery(
    client: httpx.AsyncClient,
    inbox: dict[str, Any],
    db: AsyncSession,
    kind: str,
    revoke: bool,
) -> None:
    owner = await db.scalar(sa.select(Session))
    assert owner
    cipher = SecretCipher(b"t" * 32)
    await register_subscription(
        db,
        cipher=cipher,
        workspace_id=owner.workspace_id,
        user_id=owner.user_id,
        endpoint="https://push.example.com/test",
        expiration_time=None,
        p256dh="test",
        auth="test",
    )
    await register_android_device(db, owner, cipher, token="test-device", binding="b" * 32, limit=1)
    await db.commit()
    now = utcnow() + timedelta(minutes=6)
    if kind == "topic":
        url = f"/dialogs?topic={inbox['topic']}"
        for _ in range(2):
            await check_support_sla(db, now)
            await db.commit()
    else:
        ticket_id = await create(client, inbox)
        url = f"/support?ticket={ticket_id}"
        ticket = await db.get(SupportTicket, UUID(ticket_id))
        assert ticket
        await ticket_notice(db, ticket, "Новая заявка", "new")
        await db.commit()

    deliveries = list(
        await db.scalars(
            sa.select(NotificationDelivery).where(NotificationDelivery.target_entity_type == kind)
        )
    )
    owner_rows = [d for d in deliveries if d.recipient_id == owner.user_id]
    assert sorted(d.channel for d in owner_rows) == ["android_push", "in_app_only", "web_push"]
    # A duty member with no registered device still gets a bell for the free ticket.
    duty_rows = [d for d in deliveries if d.recipient_id == inbox["duty"].id]
    assert [d.channel for d in duty_rows] == (["in_app_only"] if kind == "ticket" else [])
    if revoke:
        if kind == "topic":
            await create(client, inbox)
        else:
            # Even the owner loses access when removed from the queue.
            await db.execute(sa.delete(QueueMember).where(QueueMember.user_id == owner.user_id))
            await db.commit()

    sent: list[dict[str, str]] = []

    async def webpush(**kwargs: Any) -> None:
        sent.append(json.loads(kwargs["data"]))

    async def android(delivery: NotificationDelivery) -> SendResult:
        sent.append(_data(delivery, "test-binding"))
        return SendResult(provider_message_id="test", sent_at=now)

    handlers = RuntimeHandlers(
        web_push_sender=WebPushSender(
            session_factory=SessionLocal,
            cipher=cipher,
            vapid_private_key="test",
            vapid_subject="mailto:test@example.com",
            webpush_call=webpush,
        ),
        android_push_sender=android,
        now=lambda: now,
    )
    for delivery in owner_rows:
        if delivery.channel == "in_app_only":
            assert delivery.status == DeliveryStatus.delivered
            continue
        job = ClaimedJob(
            id=uuid4(),
            job_type="notification.deliver",
            payload={"notification_delivery_id": str(delivery.id)},
            attempts=1,
            max_attempts=1,
            lease_owner="test",
            workspace_id=delivery.workspace_id,
        )
        await handlers.deliver_notification(job)
        await handlers.deliver_notification(job)
        await db.refresh(delivery)
        assert delivery.status == (DeliveryStatus.failed if revoke else DeliveryStatus.delivered)
    if revoke:
        assert sent == []
    else:
        assert [payload["url"] for payload in sent] == [url, url]
        assert [payload.get("kind") for payload in sent if "kind" in payload] == [kind]
        assert all(
            "Тест" not in str(payload) and "Нужна помощь" not in str(payload) for payload in sent
        )
