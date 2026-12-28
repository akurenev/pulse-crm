from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from app.api import push
from app.db import SessionLocal
from app.integrations.android_subscriptions import register_android_device
from app.integrations.models import WebPushSubscription
from app.integrations.secrets import SecretCipher
from app.integrations.web_push import endpoint_hash, register_subscription
from app.models import Session, User, Workspace

WEB = "/api/v1/push/subscriptions/mail-subject"
ANDROID = "/api/v1/push/android/subscriptions/mail-subject"
ENDPOINT = "https://push.example.com/example-subscription"
BINDING = "a" * 32
TOKEN = "example-device-token"
CIPHER = SecretCipher(b"t" * 32)


@pytest.fixture
def headers(owner_auth: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setattr(push, "PUSH_PROVIDER_HOSTS", frozenset({"push.example.com"}))
    return {"X-CSRF-Token": str(owner_auth["csrf_token"])}


async def _web(endpoint: str = ENDPOINT, *, reassign: str = "") -> None:
    async with SessionLocal() as db, db.begin():
        session = (await db.scalars(sa.select(Session))).one()
        user_id, workspace_id = session.user_id, session.workspace_id
        if reassign == "user":
            user = User(email="other@example.com", full_name="Other", password_hash="unused")
            db.add(user)
            await db.flush()
            user_id = user.id
        elif reassign == "workspace":
            workspace = Workspace(name="Other", slug="other")
            db.add(workspace)
            await db.flush()
            workspace_id = workspace.id
        await register_subscription(
            db,
            cipher=CIPHER,
            workspace_id=workspace_id,
            user_id=user_id,
            endpoint=endpoint,
            p256dh="example",
            auth="example",
            expiration_time=None,
        )


async def _android(token: str = TOKEN, binding: str = BINDING) -> None:
    async with SessionLocal() as db, db.begin():
        session = (await db.scalars(sa.select(Session).order_by(Session.created_at.desc()))).first()
        assert session is not None
        await register_android_device(db, session, CIPHER, token=token, binding=binding, limit=5)


@pytest.mark.parametrize(
    ("path", "identity"), [(WEB, {"endpoint": ENDPOINT}), (ANDROID, {"binding": BINDING})]
)
async def test_mail_subject_requires_csrf_and_strict_private_input(
    client: httpx.AsyncClient, headers: dict[str, str], path: str, identity: dict[str, str]
) -> None:
    assert (await client.post(path, json=identity)).status_code == 403
    for extra in (
        {"show_mail_subject": "true"},
        {"show_mail_subject": 1},
        {"show_mail_subject": None},
        {"token": TOKEN},
    ):
        response = await client.post(path, headers=headers, json={**identity, **extra})
        assert response.status_code == 422
        assert next(iter(identity.values())) not in response.text and TOKEN not in response.text
    malformed = {"endpoint": f"https://[{TOKEN}]/"} if path == WEB else {"binding": TOKEN}
    response = await client.post(path, headers=headers, json=malformed)
    assert response.status_code == 422 and TOKEN not in response.text
    client.cookies.clear()
    assert (await client.post(path, headers=headers, json=identity)).status_code == 401


@pytest.mark.parametrize(
    ("path", "identity"), [(WEB, {"endpoint": ENDPOINT}), (ANDROID, {"binding": BINDING})]
)
async def test_mail_subject_is_opt_in_per_device_and_survives_sync(
    client: httpx.AsyncClient, headers: dict[str, str], path: str, identity: dict[str, str]
) -> None:
    await _android()
    await _web()
    await _web(ENDPOINT + "-other")
    initial = await client.post(path, headers=headers, json=identity)
    assert initial.json() == {"show_mail_subject": False}
    assert "no-store" in initial.headers["cache-control"]
    for value in (True, False):
        setting = {"show_mail_subject": value}
        write = await client.post(path, headers=headers, json={**identity, **setting})
        assert write.status_code == 200 and write.json() == setting
        await _android()
        await _web()
        assert (await client.post(path, headers=headers, json=identity)).json() == setting
        other = await client.post(WEB, headers=headers, json={"endpoint": ENDPOINT + "-other"})
        assert other.json() == {"show_mail_subject": False}
        if path == WEB:
            other = await client.post(ANDROID, headers=headers, json={"binding": BINDING})
        else:
            other = await client.post(WEB, headers=headers, json={"endpoint": ENDPOINT})
        assert other.json() == {"show_mail_subject": False}


@pytest.mark.parametrize("reason", ["user", "workspace", "inactive", "expired"])
async def test_web_preference_requires_own_active_subscription(
    client: httpx.AsyncClient, headers: dict[str, str], reason: str
) -> None:
    await _web()
    payload = {"endpoint": ENDPOINT, "show_mail_subject": True}
    assert (await client.post(WEB, headers=headers, json=payload)).status_code == 200
    if reason in {"user", "workspace"}:
        await _web(reassign=reason)
    else:
        async with SessionLocal() as db, db.begin():
            row = (await db.scalars(sa.select(WebPushSubscription))).one()
            if reason == "inactive":
                row.is_active = False
            else:
                row.expiration_time = datetime.now(UTC) - timedelta(seconds=10)
    for request in ({"endpoint": ENDPOINT}, payload):
        result = await client.post(WEB, headers=headers, json=request)
        assert result.status_code == 404 and ENDPOINT not in result.text
    await _web()
    async with SessionLocal() as db:
        enabled = await db.scalar(
            sa.select(WebPushSubscription.show_mail_subject).where(
                WebPushSubscription.endpoint_hash == endpoint_hash(ENDPOINT)
            )
        )
        assert enabled is False


@pytest.mark.parametrize("change", ["token", "binding", "disable"])
async def test_android_preference_resets_after_replacement_or_removal(
    client: httpx.AsyncClient, headers: dict[str, str], change: str
) -> None:
    await _android()
    enabled = {"binding": BINDING, "show_mail_subject": True}
    assert (await client.post(ANDROID, headers=headers, json=enabled)).status_code == 200
    binding = "b" * 32 if change == "binding" else BINDING
    if change == "disable":
        response = await client.request(
            "DELETE",
            ANDROID.removesuffix("/mail-subject"),
            headers=headers,
            json={"binding": BINDING},
        )
        assert response.status_code == 204
    else:
        await _android(token=TOKEN + "-new" if change == "token" else TOKEN, binding=binding)
    if change != "token":
        missing = await client.post(ANDROID, headers=headers, json=enabled)
        assert missing.status_code == 404 and BINDING not in missing.text
    if change == "disable":
        await _android()
    current = await client.post(ANDROID, headers=headers, json={"binding": binding})
    assert current.json() == {"show_mail_subject": False}


async def test_android_binding_requires_current_session_even_for_same_owner(
    client: httpx.AsyncClient, headers: dict[str, str], owner_payload: dict[str, str]
) -> None:
    await _android()
    enabled = {"binding": BINDING, "show_mail_subject": True}
    assert (await client.post(ANDROID, headers=headers, json=enabled)).status_code == 200
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": owner_payload["email"], "password": owner_payload["password"]},
    )
    assert login.status_code == 200
    second = {"X-CSRF-Token": login.json()["csrf_token"]}
    for request in ({"binding": BINDING}, enabled):
        result = await client.post(ANDROID, headers=second, json=request)
        assert result.status_code == 404 and BINDING not in result.text
    await _android()
    result = await client.post(ANDROID, headers=second, json={"binding": BINDING})
    assert result.json() == {"show_mail_subject": False}


def test_mail_subject_migration_keeps_existing_subscriptions_private() -> None:
    migration = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision(
        "c9b38d71e265"
    )
    assert migration is not None and migration.down_revision == "a42e573b19cf"
    tables = ("web_push_subscriptions", "android_push_subscriptions")
    with sa.create_engine("sqlite://").begin() as connection:
        for table in tables:
            connection.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql(f"INSERT INTO {table} VALUES (1)")
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.module.upgrade()
        for table in tables:
            connection.exec_driver_sql(f"INSERT INTO {table} (id) VALUES (2)")
            rows = connection.exec_driver_sql(f"SELECT show_mail_subject FROM {table}")
            assert [row[0] for row in rows] == [False, False]
            with pytest.raises(sa.exc.IntegrityError):
                connection.exec_driver_sql(f"UPDATE {table} SET show_mail_subject = NULL")
        with Operations.context(context):
            migration.module.downgrade()
        for table in tables:
            assert {col["name"] for col in sa.inspect(connection).get_columns(table)} == {"id"}
            assert connection.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar() == 2
