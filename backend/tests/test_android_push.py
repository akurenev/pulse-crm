from __future__ import annotations

import base64
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.config import Settings, get_settings
from app.db import SessionLocal
from app.integrations.android_push import PACKAGE, SCOPE, TOKEN_URL, load_android_push
from app.integrations.android_subscriptions import decrypt_device
from app.integrations.models import AndroidPushSubscription as Device
from app.integrations.models import NotificationDelivery
from app.integrations.runtime import RuntimeHandlers
from app.integrations.secrets import SecretCipher
from app.integrations.web_push import (
    WebPushDeliveryError,
    enqueue_personal_mail_push_delivery,
    enqueue_web_push_delivery,
    register_subscription,
)
from app.mail.models import MailAccount, MailFolder, MailMessage
from app.main import app
from app.models import DeliveryStatus, Membership, Role, Session
from app.services.jobs import ClaimedJob

CONFIG = "/api/v1/push/android/config"
SUBSCRIPTIONS = "/api/v1/push/android/subscriptions"
TEST = "/api/v1/push/test"
TOKEN = "example-registration-token"
BINDING = "a" * 32


def _job(delivery: NotificationDelivery) -> ClaimedJob:
    return ClaimedJob(
        id=uuid.uuid4(),
        job_type="notification.deliver",
        payload={"notification_delivery_id": str(delivery.id)},
        attempts=1,
        max_attempts=1,
        lease_owner="test",
        workspace_id=delivery.workspace_id,
    )


@pytest.fixture
async def fcm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SimpleNamespace]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    services = tmp_path / "client.json"
    account = tmp_path / "credentials.json"
    services.write_text(
        json.dumps(
            {
                "project_info": {"project_id": "example-project", "project_number": "123"},
                "client": [
                    {"client_info": {"android_client_info": {"package_name": "com.example.other"}}},
                    {
                        "client_info": {
                            "android_client_info": {"package_name": PACKAGE},
                            "mobilesdk_app_id": "1:123:android:abcd",
                        },
                        "api_key": [{"current_key": "example-client-key"}],
                    },
                ],
            }
        )
    )
    account.write_text(
        json.dumps(
            {
                "type": "service_account",
                "project_id": "example-project",
                "token_uri": TOKEN_URL,
                "client_email": "test@example.com",
                "private_key": key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                ).decode(),
            }
        )
    )
    for source in ("CLIENT_FILE", "CREDENTIALS_FILE", "CLIENT_B64", "CREDENTIALS_B64"):
        monkeypatch.delenv(f"PULSE_FCM_{source}", raising=False)
    settings = Settings(
        _env_file=None,
        job_runner_enabled=True,
        fcm_client_file=services,
        fcm_credentials_file=account,
    )
    cipher = SecretCipher(b"t" * 32)
    record = SimpleNamespace(
        requests=[],
        response=httpx.Response(200, json={}),
        cipher=cipher,
        settings=settings,
        expire_on_auth=False,
    )

    async def respond(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            assertion = parse_qs(request.content.decode())["assertion"][0]
            claims = jwt.decode(
                assertion, key.public_key(), algorithms=["RS256"], audience=TOKEN_URL
            )
            assert claims["scope"] == SCOPE and claims["iss"] == "test@example.com"
            if record.expire_on_auth:
                async with SessionLocal() as db, db.begin():
                    await db.execute(
                        sa.update(Session).values(
                            expires_at=datetime.now(UTC) - timedelta(minutes=1)
                        )
                    )
            return httpx.Response(200, json={"access_token": "example-bearer", "expires_in": 3600})
        assert (
            str(request.url)
            == "https://fcm.googleapis.com/v1/projects/example-project/messages:send"
        )
        assert request.headers["authorization"] == "Bearer example-bearer"
        record.requests.append(json.loads(request.content)["message"])
        assert isinstance(record.response, httpx.Response)
        return record.response

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        record.http = http
        sender = load_android_push(settings, http, cipher, SessionLocal)
        assert sender is not None
        record.handlers = RuntimeHandlers(android_push_sender=sender)
        runtime = SimpleNamespace(
            handlers=record.handlers,
            supervisor=SimpleNamespace(running=True),
            scheduler=SimpleNamespace(running=True),
            is_healthy=lambda **kwargs: True,
        )
        monkeypatch.setattr(app.state, "integration_runtime", runtime, raising=False)
        monkeypatch.setattr(app.state, "integration_secret_cipher", cipher, raising=False)
        overrides = app.dependency_overrides.copy()
        overrides[get_settings] = lambda: settings
        monkeypatch.setattr(app, "dependency_overrides", overrides)
        yield record


@pytest.fixture
async def registered(
    client: httpx.AsyncClient, owner_auth: dict[str, object], fcm: SimpleNamespace
) -> dict[str, str]:
    headers = {"X-CSRF-Token": str(owner_auth["csrf_token"])}
    result = await client.post(
        SUBSCRIPTIONS, headers=headers, json={"binding": BINDING, "token": TOKEN}
    )
    assert result.status_code == 204
    return headers


async def _queued(client: httpx.AsyncClient, headers: dict[str, str]) -> NotificationDelivery:
    response = await client.post(TEST, headers=headers)
    assert response.status_code == 202
    async with SessionLocal() as db:
        delivery = await db.get(NotificationDelivery, uuid.UUID(response.json()["delivery_id"]))
        assert delivery and delivery.channel == "android_push"
        return delivery


async def test_android_config_from_environment(
    fcm: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client = fcm.settings.fcm_client_file
    account = fcm.settings.fcm_credentials_file
    client_json = client.read_bytes()
    client_b64 = base64.b64encode(client_json).decode()
    account_b64 = base64.b64encode(account.read_bytes()).decode()

    def load(settings: Settings) -> bool:
        return load_android_push(settings, fcm.http, fcm.cipher, SessionLocal) is not None

    assert not load(Settings(_env_file=None))
    assert "Android push disabled" not in caplog.text
    monkeypatch.setenv("PULSE_FCM_CLIENT_B64", client_b64)
    assert not load(Settings(_env_file=None))
    assert not load(Settings(_env_file=None, fcm_credentials_file=account))
    monkeypatch.setenv("PULSE_FCM_CREDENTIALS_B64", account_b64)
    settings = Settings(_env_file=None)
    sender = load_android_push(settings, fcm.http, fcm.cipher, SessionLocal)
    assert sender is not None and sender.firebase.api_key == "example-client-key"
    assert await sender._access_token() == "example-bearer"
    assert not load(Settings(_env_file=None, fcm_client_file=client, fcm_credentials_file=account))
    for invalid in (
        "",
        "!" + client_b64,
        base64.b64encode(b"not JSON").decode(),
        base64.b64encode(client_json.replace(PACKAGE.encode(), b"com.example.wrong")).decode(),
        base64.b64encode(client_json.ljust(1_048_577)).decode(),
    ):
        assert not load(Settings(_env_file=None, fcm_client_b64=invalid))

    assert "Android push disabled" in caplog.text
    secrets = (client_b64, account_b64, "example-client-key", "test@example.com", "PRIVATE KEY")
    for secret in secrets:
        assert secret not in repr(settings) + settings.model_dump_json() + caplog.text


async def test_android_config_is_private(
    client: httpx.AsyncClient,
    fcm: SimpleNamespace,
    owner_payload: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert (await client.get(CONFIG)).status_code == 401
    boot = await client.post(
        "/api/v1/auth/bootstrap",
        headers={"X-Bootstrap-Token": "test-bootstrap-token"},
        json=owner_payload,
    )
    response = await client.get(CONFIG)
    assert response.json() == {
        "enabled": True,
        "firebase": {
            "project_id": "example-project",
            "sender_id": "123",
            "app_id": "1:123:android:abcd",
            "api_key": "example-client-key",
        },
    }
    assert "no-store" in response.headers["cache-control"]
    assert not (await client.get("/api/v1/push/config")).json()["enabled"]
    headers = {"X-CSRF-Token": boot.json()["csrf_token"]}
    assert (await client.post(TEST, headers=headers)).status_code == 409
    assert (
        await client.post(SUBSCRIPTIONS, json={"binding": BINDING, "token": TOKEN})
    ).status_code == 403
    invalid = await client.post(SUBSCRIPTIONS, headers=headers, json={"token": TOKEN + " bad"})
    assert invalid.status_code == 422 and TOKEN not in invalid.text
    app.state.integration_runtime.scheduler.running = False
    assert (await client.get(CONFIG)).json() == {"enabled": False, "firebase": None}
    services = fcm.settings.fcm_client_file
    services.write_text(services.read_text().replace(PACKAGE, "com.example.wrong"))
    assert load_android_push(fcm.settings, fcm.http, fcm.cipher, SessionLocal) is None
    assert "example-client-key" not in caplog.text and str(services) not in caplog.text


async def test_android_token_rotation_and_session_scoping(
    client: httpx.AsyncClient, registered: dict[str, str], fcm: SimpleNamespace
) -> None:
    for token in (TOKEN, TOKEN + "-new"):
        assert (
            await client.post(
                SUBSCRIPTIONS, headers=registered, json={"binding": BINDING, "token": token}
            )
        ).status_code == 204
    async with SessionLocal() as db:
        device, session = (await db.execute(sa.select(Device, Session).join(Session))).one()
        assert TOKEN.encode() not in device.encrypted_subscription
        assert BINDING.encode() not in device.encrypted_subscription
        assert decrypt_device(device, session, fcm.cipher) == (TOKEN + "-new", BINDING)
    for binding, expected in (("b" * 32, 1), (BINDING, 0), (BINDING, 0)):
        response = await client.request(
            "DELETE", SUBSCRIPTIONS, headers=registered, json={"binding": binding}
        )
        assert response.status_code == 204
        async with SessionLocal() as db:
            assert await db.scalar(sa.select(sa.func.count()).select_from(Device)) == expected


@pytest.mark.parametrize(
    "status",
    [
        "success", "logout", "expiry", "revoked", "unauthorized",
        "unregistered", "invalid_token", "invalid_payload", "failure",
    ],
)
async def test_android_dispatch(
    client: httpx.AsyncClient,
    registered: dict[str, str],
    fcm: SimpleNamespace,
    status: str,
) -> None:
    delivery = await _queued(client, registered)
    if status == "logout":
        assert (await client.post("/api/v1/auth/logout", headers=registered)).status_code == 204
    if status == "expiry":
        fcm.expire_on_auth = True
    if status == "revoked":
        async with SessionLocal() as db, db.begin():
            await db.execute(sa.update(Session).values(revoked_at=datetime.now(UTC)))
    if status == "unauthorized":
        async with SessionLocal() as db, db.begin():
            await db.execute(sa.delete(Membership))
    if status in {"unregistered", "invalid_token", "invalid_payload"}:
        fcm.response = httpx.Response(
            404 if status == "unregistered" else 400,
            json={
                "error": {
                    "message": "Not a valid FCM registration token"
                    if status == "invalid_token"
                    else "Invalid input",
                    "details": [
                        {
                            "@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
                            "errorCode": "UNREGISTERED"
                            if status == "unregistered"
                            else "INVALID_ARGUMENT",
                        }
                    ]
                }
            },
        )
    if status == "failure":
        fcm.response = httpx.Response(503, text=TOKEN)
    if status in {"failure", "invalid_payload"}:
        with pytest.raises(WebPushDeliveryError) as exc:
            await fcm.handlers.deliver_notification(_job(delivery))
        assert TOKEN not in str(exc.value)
    else:
        await fcm.handlers.deliver_notification(_job(delivery))
    if status in {"logout", "expiry", "revoked", "unauthorized"}:
        assert not fcm.requests
    else:
        assert fcm.requests == [
            {
                "token": TOKEN,
                "data": {
                    "binding": BINDING,
                    "kind": "test",
                    "url": "/",
                    "tag": f"notification:{delivery.id}",
                },
                "android": {"priority": "HIGH", "ttl": "60s", "restricted_package_name": PACKAGE},
            }
        ]
    async with SessionLocal() as db:
        saved = await db.get(NotificationDelivery, delivery.id)
        assert saved and TOKEN not in (saved.last_error or "")
        assert saved.status == (
            DeliveryStatus.failed
            if status in {"failure", "invalid_payload", "unauthorized"}
            else DeliveryStatus.delivered
        )
        assert (await db.scalar(sa.select(Device)) is None) == (
            status in {"logout", "unregistered", "invalid_token"}
        )


async def test_android_and_browser_independent_and_private(
    registered: dict[str, str],
    fcm: SimpleNamespace,
) -> None:
    async with SessionLocal() as db, db.begin():
        session = (await db.scalars(sa.select(Session))).one()
        workspace, user = session.workspace_id, session.user_id
        await register_subscription(
            db,
            cipher=fcm.cipher,
            workspace_id=workspace,
            user_id=user,
            endpoint="https://example.com/browser",
            expiration_time=None,
            p256dh="test",
            auth="test",
        )
        task = uuid.uuid4()
        for _ in range(2):
            await enqueue_web_push_delivery(
                db,
                workspace_id=workspace,
                user_id=user,
                subject="Private",
                body="Private",
                dedupe_key="test-task",
                target_entity_type="task",
                target_entity_id=task,
            )
        await db.execute(sa.update(Membership).values(role=Role.employee))
        await enqueue_personal_mail_push_delivery(
            db,
            workspace_id=workspace,
            user_id=user,
            account_id=uuid.uuid4(),
            message_id=uuid.uuid4(),
        )
    async with SessionLocal() as db:
        rows = (await db.scalars(sa.select(NotificationDelivery))).all()
        assert sorted(row.channel for row in rows) == ["android_push"] * 2 + ["web_push"] * 2
        native = [row for row in rows if row.channel == "android_push"]
    for row in native:
        await fcm.handlers.deliver_notification(_job(row))
    assert not fcm.requests  # neither an assigned task nor a real owned mail message
    async with SessionLocal() as db, db.begin():
        await db.execute(sa.update(Membership).values(role=Role.owner))
        await enqueue_web_push_delivery(
            db,
            workspace_id=workspace,
            user_id=user,
            subject="Private",
            body="Private",
            dedupe_key="test-owner",
            target_entity_type="task",
            target_entity_id=task,
        )
        delivery = (
            await db.scalars(
                sa.select(NotificationDelivery).where(
                    NotificationDelivery.dedupe_key == "android:test-owner"
                )
            )
        ).one()
    await fcm.handlers.deliver_notification(_job(delivery))
    assert fcm.requests[0]["data"]["url"] == f"/tasks?task={task}"
    assert fcm.requests[0]["data"]["kind"] == "task" and "Private" not in str(fcm.requests)


@pytest.mark.parametrize("preview", [False, True])
async def test_android_mail_shares_only_the_opted_in_subject(
    registered: dict[str, str], fcm: SimpleNamespace, preview: bool
) -> None:
    async with SessionLocal() as db, db.begin():
        session = (await db.scalars(sa.select(Session))).one()
        workspace, user = session.workspace_id, session.user_id
        await db.execute(sa.update(Membership).values(role=Role.employee))
        account = MailAccount(
            workspace_id=workspace,
            owner_id=user,
            email="inbox@example.com",
            username="inbox@example.com",
            imap_host="imap.example.com",
            smtp_host="smtp.example.com",
        )
        db.add(account)
        await db.flush()
        folder = MailFolder(
            workspace_id=workspace,
            account_id=account.id,
            name="INBOX",
            display_name="Inbox",
            kind="inbox",
        )
        db.add(folder)
        await db.flush()
        message = MailMessage(
            workspace_id=workspace,
            account_id=account.id,
            folder_id=folder.id,
            from_address="sender@example.com",
            subject="Example subject",
            body_text="Example body",
            direction="inbound",
            status="received",
        )
        db.add(message)
        await db.flush()
        delivery = await enqueue_personal_mail_push_delivery(
            db, workspace_id=workspace, user_id=user, account_id=account.id, message_id=message.id
        )
        assert delivery and delivery.channel == "android_push"
        if preview:
            # Read this device's choice when sending, not when queuing.
            await db.execute(sa.update(Device).values(show_mail_subject=True))
    await fcm.handlers.deliver_notification(_job(delivery))
    assert fcm.requests[0]["data"] == {
        "kind": "mail",
        "binding": BINDING,
        "url": "/mail",
        "tag": f"notification:{delivery.id}",
        **({"mail_subject": "Example subject"} if preview else {}),
    }
    assert "Example subject" not in delivery.body
    assert "Example body" not in str(fcm.requests)


async def test_android_token_moves_to_new_login_and_stale_delete_cannot_remove_it(
    client: httpx.AsyncClient,
    registered: dict[str, str],
    owner_payload: dict[str, str],
    fcm: SimpleNamespace,
) -> None:
    old = client.cookies
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver", cookies=old
    ) as previous:
        signed_in = await client.post(
            "/api/v1/auth/login",
            json={"email": owner_payload["email"], "password": owner_payload["password"]},
        )
        assert signed_in.status_code == 200
        headers = {"X-CSRF-Token": signed_in.json()["csrf_token"]}
        binding = "f" * 32
        assert (
            await client.post(
                SUBSCRIPTIONS, headers=headers, json={"binding": binding, "token": TOKEN}
            )
        ).status_code == 204
        assert (
            await previous.request(
                "DELETE", SUBSCRIPTIONS, headers=registered, json={"binding": binding}
            )
        ).status_code == 204
    await fcm.handlers.deliver_notification(_job(await _queued(client, headers)))
    assert [message["data"]["binding"] for message in fcm.requests] == [binding]
