"""Direct MAX dialog with one bot, a durable webhook and an independent ticket."""

from __future__ import annotations

import json
import logging
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.channels.base import ChannelPayloadError, OutboundAttachment
from app.integrations.channels.max import MAX_UPDATES, MaxAdapter, MaxAttachmentBlocked
from app.integrations.max_media_models import MaxMedia
from app.integrations.max_transport_models import MaxBotBinding, MaxInvite
from app.integrations.models import (
    ChannelConnection,
    ChannelKind,
    ConnectionStatus,
    Conversation,
    ExternalIdentity,
    InboundEvent,
    Message,
    MessageDirection,
    MessageStatus,
)
from app.integrations.runtime import JOB_INBOUND_PROCESS, JOB_MESSAGE_SEND, RuntimeHandlers
from app.integrations.secrets import SecretCipher
from app.integrations.topic_models import ConversationTopic, SupportTicket
from app.integrations.transports import (
    ChannelAdapterFactory,
    ChannelTransportError,
    MaxDeliveryRejected,
    MaxHTTPTransport,
)
from app.main import app
from app.models import Contact, Deal, DealContact, Membership, Pipeline, Role, Stage
from app.services.jobs import ClaimedJob


def job(
    workspace_id: uuid.UUID,
    *,
    event: uuid.UUID | None = None,
    message: uuid.UUID | None = None,
    attempts: int = 1,
) -> ClaimedJob:
    return ClaimedJob(
        id=uuid.uuid4(),
        job_type=JOB_INBOUND_PROCESS if event else JOB_MESSAGE_SEND,
        payload={"inbound_event_id": str(event)} if event else {"message_id": str(message)},
        attempts=attempts,
        max_attempts=3,
        lease_owner="test",
        workspace_id=workspace_id,
    )


@pytest.mark.asyncio
async def test_max_mixed_ticket_from_webhook_and_customer_choice(
    db: AsyncSession,
    client: httpx.AsyncClient,
    owner_auth: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = uuid.UUID(owner_auth["workspace"]["id"])
    owner = uuid.UUID(owner_auth["user"]["id"])
    pipeline = Pipeline(workspace_id=workspace, name="Тест MAX")
    db.add(pipeline)
    await db.flush()
    stage = Stage(workspace_id=workspace, pipeline_id=pipeline.id, name="Тест", position=1)
    db.add(stage)
    await db.commit()
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    queue = await client.post(
        "/api/v1/admin/support/queues",
        json={
            "name": "Тест",
            "members": [{"user_id": str(owner), "role": "dispatcher"}],
            "sla_minutes": {"normal": 120, "low": 480, "high": 30, "urgent": 10},
            "close_hours": 48,
        },
    )
    assert queue.status_code == 201, queue.text
    queue_id = queue.json()["id"]
    token = secrets.token_urlsafe()
    secret = secrets.token_urlsafe()
    subscription: dict[str, Any] = {}
    sent: list[dict[str, Any]] = []
    answers: list[str] = []

    async def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == token
        if request.url.path == "/me":
            return httpx.Response(200, json={"user_id": 27, "username": "test_bot"})
        if request.url.path == "/subscriptions":
            if request.method == "POST":
                subscription.update(json.loads(request.content))
                return httpx.Response(200, json={"success": True})
            return httpx.Response(
                200, json={"subscriptions": [subscription] if subscription else []}
            )
        if request.url.path == "/answers":
            answers.append(request.url.params["callback_id"])
            return httpx.Response(200, json={"success": True})
        assert request.url.path == "/messages"
        assert request.url.params["user_id"] == "31" and "chat_id" not in request.url.params
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"body": {"mid": f"mid.out.{len(sent)}"}}})

    cipher = SecretCipher(secrets.token_bytes(32))
    root = "/api/v1/admin/integrations/channels"
    client.base_url = "https://testserver"
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        factory = ChannelAdapterFactory(cipher, http_client=http)
        monkeypatch.setattr(app.state, "integration_secret_cipher", cipher, raising=False)
        monkeypatch.setattr(app.state, "channel_adapter_factory", factory, raising=False)
        handlers = RuntimeHandlers(adapter_factory=factory.build)
        setup: dict[str, Any] = {
            "kind": "max",
            "status": "active",
            "name": "Тестовый MAX",
            "default_pipeline_id": str(pipeline.id),
            "default_stage_id": str(stage.id),
            "default_assignee_id": str(owner),
            "credentials": {"access_token": token, "webhook_secret": secret},
            "settings": {"max_mode": "mixed", "max_asr_enabled": True, "max_asr_minutes": 10},
        }
        assert (await client.post(root, json=setup)).status_code == 422
        setup["settings"]["max_queue_id"] = queue_id
        created = await client.post(root, json=setup)
        assert created.status_code == 201, created.text
        assert token not in created.text and secret not in created.text
        channel = created.json()
        channel_url = f"{root}/{channel['id']}"
        check = await client.post(f"{channel_url}/max/check")
        assert (
            check.status_code == 200 and check.json()["healthy"] and not check.json()["subscribed"]
        )
        assert isinstance(check.json()["tinyasr_available"], bool)
        assert (await client.get("/api/v1/max/invites/public-links")).json() == []
        subscription["url"] = "https://other.test/hook"
        blocked = await client.post(f"{channel_url}/max/subscribe")
        assert blocked.status_code == 409 and subscription["url"] == "https://other.test/hook"
        subscribe = await client.post(f"{channel_url}/max/subscribe?confirm_other=true")
        assert subscribe.status_code == 200 and subscribe.json()["subscribed"]
        hook = f"/hooks/v1/max/{channel['id']}"
        assert subscription == {
            "url": "https://testserver" + hook,
            "update_types": list(MAX_UPDATES),
            "secret": secret,
        }
        assert secret not in subscribe.text and token not in subscribe.text
        from app.integrations.max_transport_invites import BOT_HOST

        public_url = f"https://{BOT_HOST}/test_bot"
        links = (await client.get("/api/v1/max/invites/public-links")).json()
        assert links == [{"name": setup["name"], "url": public_url}]
        assert (await client.get(root)).json()[0]["max_public_url"] == public_url
        assert not await db.scalar(sa.select(MaxInvite.token_hash))
        another = await client.post(root, json={**setup, "name": "Другой канал"})
        assert another.status_code == 201
        duplicate_bot = await client.post(f"{root}/{another.json()['id']}/max/check")
        assert duplicate_bot.status_code == 409
        rejected = await client.patch(channel_url, json={"expected_version": 1, "settings": {}})
        assert rejected.status_code == 422

        at = int(datetime.now(UTC).timestamp() * 1000)
        user = {"user_id": 31, "first_name": "Тест"}
        message: dict[str, Any] = {
            "recipient": {"chat_id": 52, "chat_type": "dialog", "user_id": 27},
            "sender": user,
            "body": {
                "mid": "mid.in.1",
                "text": "Не открывается заказ",
                "attachments": [
                    {
                        "type": "audio",
                        "payload": {
                            "url": "https://cdn.test/voice?key=test-voice",
                            "token": "test-audio-token",
                        },
                    },
                    {
                        "type": "file",
                        "filename": "instructions.pdf",
                        "size": 521,
                        "payload": {"url": "https://cdn.test/file"},
                    },
                ],
            },
        }
        update = {"update_type": "message_created", "timestamp": at, "message": message}
        assert (await client.post(hook, json=update)).status_code == 401
        headers = {"X-Max-Bot-Api-Secret": secret}
        wrong_bot = {**update, "message": {**message, "recipient": {"chat_id": 52, "user_id": 500}}}
        assert (await client.post(hook, json=wrong_bot, headers=headers)).status_code == 401
        group = {
            **update,
            "message": {**message, "recipient": {"chat_id": 55, "chat_type": "chat"}},
        }
        ignored = await client.post(hook, json=group, headers=headers)
        assert ignored.status_code == 200 and not ignored.json()["accepted"]
        assert not await db.scalar(sa.select(InboundEvent))

        async def deliver(payload: dict[str, Any]) -> InboundEvent:
            first = await client.post(hook, json=payload, headers=headers)
            assert first.status_code == 200 and not first.json()["duplicate"], first.text
            duplicate = await client.post(hook, json=payload, headers=headers)
            assert duplicate.status_code == 200 and duplicate.json()["duplicate"]
            event_id = uuid.UUID(first.json()["event_id"])
            stored = await db.get(InboundEvent, event_id)
            assert stored is not None and set(stored.payload) == {"max_encrypted", "key_id"}
            await db.commit()
            await handlers.process_inbound(job(workspace, event=event_id))
            return stored

        event = await deliver(update)
        conn = await db.get(ChannelConnection, uuid.UUID(channel["id"]))
        assert conn is not None
        normalized = factory.build(conn).normalize_inbound(event.payload)
        assert normalized.message_id == "mid.in.1" and normalized.sender_id == "31"
        assert [file.provider_type for file in normalized.attachments] == ["audio", "file"]
        assert normalized.attachments[1].size_bytes == 521
        assert normalized.attachments[1].filename == "instructions.pdf"
        assert "test-voice" not in repr(normalized) and "test-audio-token" not in repr(normalized)
        with pytest.raises(ChannelPayloadError):
            MaxAdapter(
                secret, MaxHTTPTransport(token, http), connection_id=uuid.uuid4(), cipher=cipher
            ).normalize_inbound(event.payload)
        menu = await db.scalar(
            sa.select(Message).where(Message.direction == MessageDirection.outbound)
        )
        assert menu is not None
        action = menu.metadata_json["buttons"][1][0]["payload"]
        await db.commit()
        await handlers.send_message(job(workspace, message=menu.id))
        assert sent[0]["attachments"][0]["payload"]["buttons"][1][0]["payload"] == action
        await deliver(
            {
                "update_type": "message_callback",
                "timestamp": at + 1000,
                "callback": {"callback_id": "cb.test", "payload": action, "user": user},
                "message": {
                    "sender": {"is_bot": True, "user_id": 27},
                    "recipient": {"chat_id": 52, "chat_type": "dialog", "user_id": 31},
                    "body": {"mid": "mid.out.1"},
                },
            }
        )
        ticket = (await db.scalars(sa.select(SupportTicket))).one()
        assert ticket.title == message["body"]["text"] and str(ticket.queue_id) == queue_id
        topic = await db.get(ConversationTopic, ticket.topic_id)
        assert topic and topic.kind == "support" and topic.deal_id is None
        assert not await db.scalar(sa.select(Deal.id).where(Deal.workspace_id == workspace))
        received = (
            await db.scalars(
                sa.select(Message).where(Message.direction == MessageDirection.inbound)
            )
        ).one()
        assert received.topic_id == topic.id
        conflicting = {
            **update,
            "message": {**message, "body": {"mid": "mid.in.1", "text": "Другой текст"}},
        }
        conflict = await client.post(hook, json=conflicting, headers=headers)
        assert conflict.status_code == 200 and conflict.json()["duplicate"]
        await db.refresh(conn)
        await db.refresh(received)
        assert conn.last_error and "Конфликт" in conn.last_error
        assert received.body == message["body"]["text"]
        media = list(
            await db.scalars(sa.select(MaxMedia).where(MaxMedia.message_id == received.id))
        )
        assert {item.kind for item in media} == {"audio", "file"}
        assert all(item.event_id == event.id for item in media)
        confirmation = (
            await db.scalars(sa.select(Message).where(Message.status == MessageStatus.queued))
        ).one()
        assert confirmation.topic_id == topic.id
        await db.commit()
        await handlers.send_message(job(workspace, message=confirmation.id))
        await handlers.send_message(job(workspace, message=confirmation.id))
        assert answers == ["cb.test"] and len(sent) == 2
        assert f"№{ticket.number}" in sent[1]["text"]
        await db.refresh(ticket)
        assert ticket.first_response_at is None
        # Updating an attachment must invalidate the old job, source URL and transcript.
        revised = {
            **update,
            "timestamp": at + 2000,
            "update_type": "message_edited",
            "message": {**message, "body": {"mid": "mid.in.1", "text": "Исправлено"}},
        }
        await db.commit()
        revision = await deliver(revised)
        await db.refresh(received)
        await db.refresh(event)
        await db.refresh(revision)
        assert received.body == "Исправлено" and received.metadata_json["edited"]
        assert not await db.scalar(sa.select(MaxMedia.id).where(MaxMedia.message_id == received.id))
        assert event.payload == revision.payload == {}
        await db.commit()
        await deliver(
            {
                "update_type": "message_removed",
                "timestamp": at + 3000,
                "chat_id": 52,
                "message_id": "mid.in.1",
                "user_id": 31,
            }
        )
        # A stale edit cannot resurrect deleted data.
        await deliver({**revised, "timestamp": at + 2500})
        await db.refresh(received)
        assert received.body == "" and received.metadata_json["removed"]


@pytest.mark.asyncio
async def test_invites_require_previously_verified_identity(
    db: AsyncSession,
    client: httpx.AsyncClient,
    owner_auth: dict[str, Any],
) -> None:
    from app.integrations.max_transport_invites import accept_invite

    workspace = uuid.UUID(owner_auth["workspace"]["id"])
    owner = uuid.UUID(owner_auth["user"]["id"])
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    stage = (
        await db.scalars(
            sa.select(Stage).where(Stage.workspace_id == workspace, Stage.stage_type == "open")
        )
    ).first()
    assert stage
    contact = Contact(workspace_id=workspace, first_name="Тест")
    deal = Deal(
        workspace_id=workspace, pipeline_id=stage.pipeline_id, stage_id=stage.id, title="Тест"
    )
    channel = ChannelConnection(
        workspace_id=workspace,
        name="MAX",
        kind=ChannelKind.max,
        status=ConnectionStatus.active,
        settings={"max_mode": "mixed"},
        default_pipeline_id=stage.pipeline_id,
        default_stage_id=stage.id,
    )
    db.add_all([contact, deal, channel])
    await db.flush()
    db.add(
        MaxBotBinding(
            connection_id=channel.id,
            workspace_id=workspace,
            bot_user_id="27",
            username="test_bot",
            webhook_url="https://crm.test/webhook",
            subscribed=True,
        )
    )
    db.add(DealContact(workspace_id=workspace, contact_id=contact.id, deal_id=deal.id))
    await db.commit()
    channels = await client.get("/api/v1/max/invites/channels", params={"deal_id": str(deal.id)})
    assert channels.json() == [{"id": str(channel.id), "name": "MAX"}]
    for sender, known in (("41", False), ("42", True)):
        result = await client.post(
            "/api/v1/max/invites",
            json={
                "deal_id": str(deal.id),
                "connection_id": str(channel.id),
            },
        )
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        url = urlsplit(result.json()["url"])
        code = parse_qs(url.query)["start"][0]
        assert url.path == "/test_bot" and len(code) <= 128 and str(deal.id) not in result.text
        invite = (await db.scalars(sa.select(MaxInvite))).one()
        assert invite.token_hash != code and invite.author_id == owner
        chat = Conversation(
            workspace_id=workspace,
            channel_connection_id=channel.id,
            external_thread_id=sender,
            participant={"recipient_id": sender},
        )
        db.add(chat)
        if known:
            chat.contact_id = contact.id
            db.add(
                ExternalIdentity(
                    workspace_id=workspace,
                    provider="max",
                    channel_connection_id=channel.id,
                    connection_scope=str(channel.id),
                    contact_id=contact.id,
                    external_user_id=sender,
                )
            )
        await db.flush()
        async with httpx.AsyncClient() as http:
            adapter = MaxAdapter(
                secrets.token_urlsafe(), MaxHTTPTransport(secrets.token_urlsafe(), http)
            )
            update = adapter.normalize_inbound(
                {
                    "update_type": "bot_started",
                    "user": {"user_id": sender},
                    "timestamp": int(datetime.now(UTC).timestamp() * 1000),
                    "payload": code,
                    "chat_id": sender,
                }
            )
            assert await accept_invite(db, chat, channel, update)
            await db.flush()
            assert not await accept_invite(db, chat, channel, update)
        topic = (
            await db.scalars(
                sa.select(ConversationTopic).where(ConversationTopic.conversation_id == chat.id)
            )
        ).one()
        assert topic.kind == ("sale" if known else "review")
        assert topic.deal_id == (deal.id if known else None)
        if not known:
            assert not chat.contact_id and topic.assignee_id == owner
        await db.commit()


@pytest.mark.asyncio
async def test_max_network_timeout_fences_outbound_retry(
    db: AsyncSession,
    integration_domain: dict[str, Any],
) -> None:
    workspace = integration_domain["workspace"].id
    connection = ChannelConnection(
        workspace_id=workspace, kind=ChannelKind.max, status=ConnectionStatus.active, name="Тест"
    )
    db.add(connection)
    await db.flush()
    chat = Conversation(
        workspace_id=workspace,
        channel_connection_id=connection.id,
        external_thread_id="51",
        participant={"recipient_id": "31"},
    )
    db.add(chat)
    await db.flush()
    message = Message(
        workspace_id=workspace,
        conversation_id=chat.id,
        direction=MessageDirection.outbound,
        status=MessageStatus.queued,
        body="Тест",
    )
    db.add(message)
    await db.commit()
    calls = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        async with AsyncSession(bind=db.bind) as other:
            assert (
                await other.scalar(sa.select(Message.status).where(Message.id == message.id))
                == MessageStatus.sending
            )
        raise httpx.ReadTimeout("sensitive detail", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        adapter = MaxAdapter(
            secrets.token_urlsafe(), MaxHTTPTransport(secrets.token_urlsafe(), http)
        )
        handlers = RuntimeHandlers(adapter_factory=lambda _: adapter)
        await handlers.send_message(job(workspace, message=message.id))
        await handlers.send_message(job(workspace, message=message.id, attempts=2))
    await db.refresh(message)
    assert calls == 1 and message.status == MessageStatus.unknown
    assert message.last_error and "sensitive detail" not in message.last_error


@pytest.mark.asyncio
async def test_max_media_restrictions_and_retry_reuses_encrypted_upload() -> None:
    calls = []

    async def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/uploads":
            return httpx.Response(200, json={"url": "https://cdn.test/upload"})
        if request.url.host == "cdn.test":
            assert "Authorization" not in request.headers
            if request.method == "GET":
                return httpx.Response(302, headers={"Location": "https://other.test/file"})
            return httpx.Response(200, json={"photos": {"photoIds": {"token": "test-image-token"}}})
        assert (
            json.loads(request.content)["attachments"][0]["payload"]["token"] == "test-image-token"
        )
        if calls.count("/messages") == 1:
            return httpx.Response(400, json={"code": "attachment.not.ready"})
        return httpx.Response(200, json={"message": {"body": {"mid": "mid.retry"}}})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as http:
        provider = MaxHTTPTransport(
            secrets.token_urlsafe(),
            http,
            media_hosts=("cdn.test",),
            cipher=SecretCipher(secrets.token_bytes(32)),
        )
        for url in (
            "https://other.test/test",
            "https://cdn.test:1234/a",
            "http://cdn.test/file",
            "https://cdn.test@other.test/file",
            "https://cdn.test/redirect",
        ):
            with pytest.raises(MaxAttachmentBlocked):
                await provider.download_file(url)
        assert calls == ["/redirect"]
        attachment = OutboundAttachment("test.png", "image/png", b"test")
        with pytest.raises(MaxDeliveryRejected) as first:
            await provider.send_message(
                chat_id="52",
                user_id="31",
                text="Тест",
                attachments=(attachment,),
                reply_to_message_id=None,
            )
        receipt = first.value.upload_receipt
        assert first.value.retryable and receipt and "test-image-token" not in receipt
        mid, _ = await provider.send_message(
            chat_id="52",
            user_id="31",
            text="Тест",
            attachments=(attachment,),
            reply_to_message_id=None,
            upload_receipt=receipt,
        )
        assert mid == "mid.retry" and calls.count("/uploads") == 1


@pytest.mark.asyncio
async def test_max_http_200_business_error_is_not_success() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/me":
            return httpx.Response(200, json={"user_id": 1})
        return httpx.Response(200, json={"success": False, "message": "private upstream data"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        transport = MaxHTTPTransport(secrets.token_urlsafe(), http)
        with pytest.raises(ChannelTransportError, match="MAX rejected request"):
            await transport.inspect_bot("https://crm.test/hook", secrets.token_urlsafe())


@pytest.mark.asyncio
async def test_expired_media_link_reloads_the_same_attachment_and_never_logs_urls(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="httpx")
    tag = secrets.token_urlsafe()
    original = {
        "type": "audio",
        "payload": {"token": tag, "url": f"https://cdn.test/old?key={tag}"},
    }

    async def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/messages":
            assert request.url.params["message_ids"] == "mid.original"
            fresh = {
                "type": "audio",
                "payload": {"token": tag, "url": f"https://cdn.test/new?key={tag}"},
            }
            return httpx.Response(
                200, json={"messages": [{"body": {"mid": "mid.original", "attachments": [fresh]}}]}
            )
        assert "Authorization" not in request.headers
        return (
            httpx.Response(403)
            if request.url.path == "/old"
            else httpx.Response(200, content=b"test")
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        adapter = MaxAdapter(
            secrets.token_urlsafe(),
            MaxHTTPTransport(secrets.token_urlsafe(), http, media_hosts=("cdn.test",)),
        )
        normalized = adapter.normalize_inbound(
            {
                "update_type": "message_created",
                "timestamp": 1000,
                "message": {
                    "recipient": {"chat_type": "dialog", "chat_id": None},
                    "sender": {"user_id": 10},
                    "link": {"type": "reply", "message": {"mid": "old"}},
                    "body": {"mid": "mid.original", "attachments": [original]},
                },
            }
        )
        assert normalized.thread_id == "user:10" and normalized.reply_to_message_id == "old"
        assert await adapter.download_attachment(normalized.attachments[0]) == b"test"
        assert tag not in caplog.text


@pytest.mark.asyncio
async def test_public_links_filter_unsafe_and_unrelated_bots(
    db: AsyncSession, client: httpx.AsyncClient, owner_auth: dict[str, Any]
) -> None:
    from app.integrations.max_transport_invites import BOT_HOST

    ws = uuid.UUID(owner_auth["workspace"]["id"])
    user = uuid.UUID(owner_auth["user"]["id"])
    for i, username in enumerate(("staff_bot", "other_bot", "bad?start=test", "off_bot")):
        channel = ChannelConnection(
            workspace_id=ws,
            name=f"Бот {i}",
            kind=ChannelKind.max,
            status=ConnectionStatus.disabled if i == 3 else ConnectionStatus.active,
            settings={"max_mode": "sales"},
            default_assignee_id=None if i == 1 else user,
        )
        db.add(channel)
        await db.flush()
        db.add(
            MaxBotBinding(
                workspace_id=ws,
                connection_id=channel.id,
                bot_user_id=str(i),
                username=username,
                subscribed=True,
                webhook_url="https://crm.example.test/hook",
            )
        )
    await db.commit()
    path = "/api/v1/max/invites/public-links"
    staff = {"name": "Бот 0", "url": f"https://{BOT_HOST}/staff_bot"}
    assert (await client.get(path)).json() == [
        staff,
        {"name": "Бот 1", "url": f"https://{BOT_HOST}/other_bot"},
    ]
    await db.execute(
        sa.update(Membership).where(Membership.user_id == user).values(role=Role.employee)
    )
    await db.commit()
    assert (await client.get(path)).json() == [staff]
