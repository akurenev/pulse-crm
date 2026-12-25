from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import httpx2
import pytest
import sqlalchemy as sa
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from app.config import get_settings
from app.db import SessionLocal
from app.integrations import mcp_api, mcp_server
from app.main import app, lifespan
from app.models import ActivityEvent, Contact, McpGrant, Membership, Role, Session, User
from app.security import SESSION_COOKIE, digest_token, new_token
from app.services.mcp_records import RECORD_TOOLS

ADMIN = "/api/v1/admin/integrations/mcp"
DEFAULTS = {
    "oauth_enabled": False,
    "records_enabled": False,
    "records_read": False,
    "oauth_connections": [],
}
MCP = "/api/v1/mcp"
HEADERS = {"Accept": "application/json, text/event-stream"}
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


@pytest.fixture
def csrf(owner_auth: dict[str, object]) -> dict[str, str]:
    return {"X-CSRF-Token": str(owner_auth["csrf_token"])}


@pytest.fixture
def enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "mcp_enabled", True)


async def current_grant(client: httpx.AsyncClient) -> dict[str, str | None]:
    return {"expected_expires_at": (await client.get(ADMIN)).json()["expires_at"]}


@pytest.fixture
async def auth(client: httpx.AsyncClient, enabled: None, csrf: dict[str, str]) -> dict[str, str]:
    response = await client.post(ADMIN, headers=csrf, json=await current_grant(client))
    assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
    body = response.json()
    assert timedelta(days=29) < datetime.fromisoformat(body["expires_at"]) - datetime.now(UTC)
    status = await client.get(ADMIN)
    assert status.json() == {**DEFAULTS, "enabled": True, "expires_at": body["expires_at"]}
    async with SessionLocal() as db:
        assert await db.scalar(sa.select(McpGrant.token_hash)) == digest_token(body["token"])
    return {**HEADERS, "Authorization": "Bearer " + body["token"]}


async def test_disabled_by_default(client: httpx.AsyncClient, csrf: dict[str, str]) -> None:
    assert (await client.get(ADMIN)).json() == {**DEFAULTS, "enabled": False, "expires_at": None}
    assert (
        await client.post(ADMIN, headers=csrf, json=await current_grant(client))
    ).status_code == 403
    assert (await client.post(MCP, json=LIST)).status_code == 404


@pytest.mark.parametrize("role", [Role.admin, Role.manager, Role.employee])
async def test_grant_requires_current_owner(
    client: httpx.AsyncClient, auth: dict[str, str], csrf: dict[str, str], role: Role
) -> None:
    async with SessionLocal() as db:
        await db.execute(sa.update(Membership).values(role=role))
        await db.commit()
    for method in ("GET", "POST", "DELETE"):
        assert (await client.request(method, ADMIN, headers=csrf)).status_code == 403
    assert (await client.post(MCP, headers=auth, json=LIST)).status_code == 401


@lifespan(app)
async def test_token_is_not_a_session_and_requires_authorization_header(
    client: httpx.AsyncClient, auth: dict[str, str], csrf: dict[str, str]
) -> None:
    assert (await client.post(ADMIN)).status_code == 403
    assert (await client.delete(ADMIN)).status_code == 403
    invalid = await client.post(
        ADMIN, headers=csrf, json={"expected_expires_at": auth["Authorization"]}
    )
    assert invalid.status_code == 422 and auth["Authorization"] not in invalid.text
    assert (await client.get("/api/v1/deals", headers=auth)).status_code == 401
    assert (await client.get(ADMIN, headers=auth)).status_code == 401
    for headers in ({}, {"Authorization": "Bearer " + client.cookies[SESSION_COOKIE]}):
        response = await client.post(MCP, headers=headers, json=LIST)
        assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"
    assert (await client.post(MCP + "?token=invalid", json=LIST)).status_code == 400
    foreign = {**auth, "Origin": "https://other.example.com"}
    assert (await client.post(MCP, headers=foreign, json=LIST)).status_code == 403
    assert (await client.get(MCP, headers=auth)).status_code == 405
    assert (await client.post(MCP, headers=auth, json={"x": "a" * 32768})).status_code == 413
    async with SessionLocal() as db:
        await db.execute(sa.update(User).values(is_active=False))
        await db.commit()
    assert (await client.post(MCP, headers=auth, json=LIST)).status_code == 401


@lifespan(app)
async def test_rotate_expire_and_revoke_even_while_disabled(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    csrf: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale = await current_grant(client)
    assert (
        await client.post(ADMIN, headers=csrf, json={"expected_expires_at": None})
    ).status_code == 409
    rotated = (await client.post(ADMIN, headers=csrf, json=await current_grant(client))).json()[
        "token"
    ]
    assert (await client.post(MCP, headers=auth, json=LIST)).status_code == 401
    assert (await client.request("DELETE", ADMIN, headers=csrf, json=stale)).status_code == 409
    new_auth = {**HEADERS, "Authorization": "Bearer " + rotated}
    ok = await client.post(MCP, headers=new_auth, json=LIST)
    assert ok.status_code == 200 and ok.headers["cache-control"] == "no-store"
    async with SessionLocal() as db:
        await db.execute(sa.update(McpGrant).values(expires_at=datetime.now(UTC) - timedelta(1)))
        await db.commit()
    assert (await client.post(MCP, headers=new_auth, json=LIST)).status_code == 401
    assert (await client.get(ADMIN)).json()["expires_at"] is None
    current = (await client.post(ADMIN, headers=csrf, json=await current_grant(client))).json()[
        "token"
    ]
    monkeypatch.setattr(get_settings(), "mcp_enabled", False)
    assert (
        await client.request("DELETE", ADMIN, headers=csrf, json=await current_grant(client))
    ).status_code == 204
    monkeypatch.setattr(get_settings(), "mcp_enabled", True)
    revoked = {**HEADERS, "Authorization": "Bearer " + current}
    assert (await client.post(MCP, headers=revoked, json=LIST)).status_code == 401
    async with SessionLocal() as db:
        assert await db.scalar(sa.select(McpGrant)) is None


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@lifespan(app)
async def test_official_client_lists_and_calls_only_fixed_reports(
    auth: dict[str, str],
    mode: str,
) -> None:
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=auth) as http:
        transport = streamable_http_client("http://testserver" + MCP, http_client=http)
        async with Client(transport, mode=mode) as client:
            tools = (await client.list_tools()).tools
            assert {tool.name for tool in tools} == {
                "sales_summary",
                "pipeline_risks",
                "task_summary",
                "renewal_summary",
            }
            for tool in tools:
                assert tool.annotations is not None
                assert tool.annotations.read_only_hint and not tool.annotations.open_world_hint
                assert tool.input_schema["additionalProperties"] is False
                result = await client.call_tool(tool.name, {})
                assert not result.is_error
                assert isinstance(result.content[0], TextContent)
                report = json.loads(result.content[0].text)
                assert report == result.structured_content and report["as_of"]
                assert "example.com" not in result.content[0].text
    async with SessionLocal() as db:
        calls = (
            await db.scalars(
                sa.select(ActivityEvent).where(ActivityEvent.event_type == "mcp.report_requested")
            )
        ).all()
        assert len(calls) == 4
        assert all(set(event.payload) == {"tool"} for event in calls)


@lifespan(app)
async def test_no_custom_queries_or_untrusted_strings_in_audit_or_error_responses(
    client: httpx.AsyncClient, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    private = "private@example.test"

    async def unavailable(*args: object) -> None:
        raise RuntimeError(private)

    monkeypatch.setitem(mcp_server._TOOLS, "task_summary", ("Test", unavailable))
    for name, arguments in [
        (private, {}),
        ("sales_summary", {"workspace_id": private}),
        ("task_summary", {}),
    ]:
        result = await client.post(
            MCP,
            headers=auth,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        assert result.json()["result"]["isError"]
        assert private not in result.text
    async with SessionLocal() as db:
        entries = (
            await db.scalars(sa.select(ActivityEvent).where(ActivityEvent.event_type.like("mcp.%")))
        ).all()
        assert [e.event_type for e in entries].count("mcp.report_rejected") == 2
        for entry in entries:
            assert private not in str(entry.payload)
            assert auth["Authorization"].split()[1] not in str(entry.payload)


@lifespan(app)
async def test_budget_is_shared_across_rotations(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    csrf: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instant = datetime.now(UTC)

    class Clock:
        @staticmethod
        def now(tz: object) -> datetime:
            return instant

    monkeypatch.setattr(mcp_api, "datetime", Clock)
    monkeypatch.setattr(mcp_api, "REQUEST_LIMIT", 1)
    assert (await client.post(MCP, headers=auth, json=LIST)).status_code == 200
    token = (await client.post(ADMIN, headers=csrf, json=await current_grant(client))).json()[
        "token"
    ]
    for _ in range(2):
        blocked = await client.post(
            MCP, headers={**HEADERS, "Authorization": "Bearer " + token}, json=LIST
        )
        assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
    async with SessionLocal() as db:
        hits = await db.scalar(
            sa.select(sa.func.count(ActivityEvent.id)).where(
                ActivityEvent.event_type == "mcp.rate_limited"
            )
        )
        assert hits == 1


async def test_production_requires_https_for_issue_and_transport(
    client: httpx.AsyncClient,
    csrf: dict[str, str],
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "environment", "production")
    assert (
        await client.post(ADMIN, headers=csrf, json={"expected_expires_at": None})
    ).status_code == 403
    assert (await client.post(MCP, headers=auth, json=LIST)).status_code == 403


async def test_demotion_permanently_removes_grant(
    client: httpx.AsyncClient,
    auth: dict[str, str],
) -> None:
    token = new_token()
    async with SessionLocal() as db:
        original = (await db.scalars(sa.select(Membership))).one()
        actor = User(full_name="Second Owner", email="second@example.com", password_hash="unused")
        db.add(actor)
        await db.flush()
        db.add(Membership(workspace_id=original.workspace_id, user_id=actor.id, role=Role.owner))
        db.add(
            Session(
                user_id=actor.id,
                workspace_id=original.workspace_id,
                token_hash=digest_token(token),
                csrf_token_hash=digest_token(new_token()),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        await db.commit()
    for version, role in enumerate(("admin", "owner"), 1):
        r = await client.patch(
            f"/api/v1/users/{original.user_id}",
            headers={"Authorization": "Bearer " + token},
            json={"role": role, "expected_version": version},
        )
        assert r.status_code == 200
    assert (await client.post(MCP, headers=auth, json=LIST)).status_code == 401
    assert (await client.get(ADMIN)).json()["expires_at"] is None


async def _enable_records(client: httpx.AsyncClient, csrf: dict[str, str]) -> dict[str, str]:
    response = await client.post(
        ADMIN, headers=csrf, json={**await current_grant(client), "records_read": True}
    )
    assert response.status_code == 201 and response.json()["records_read"] is True
    return {**HEADERS, "Authorization": "Bearer " + response.json()["token"]}


async def _call_mcp(
    client: httpx.AsyncClient, headers: dict[str, str], tool: str, **arguments: object
) -> httpx.Response:
    return await client.post(
        MCP,
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )


@lifespan(app)
async def test_manual_record_access_requires_server_and_fresh_owner_opt_in(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    csrf: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    denied = await client.post(
        ADMIN, headers=csrf, json={**await current_grant(client), "records_read": True}
    )
    assert denied.status_code == 403
    monkeypatch.setattr(get_settings(), "mcp_records_enabled", True)
    # Enabling the server setting must neither upgrade existing tokens nor change defaults.
    renewed = (await client.post(MCP, headers=auth, json=LIST)).json()["result"]["tools"]
    assert {t["name"] for t in renewed} == set(mcp_server._TOOLS)
    assert (await _call_mcp(client, auth, "list_problem_deals")).json()["result"]["isError"]
    default = await client.post(ADMIN, headers=csrf, json=await current_grant(client))
    assert default.status_code == 201 and default.json()["records_read"] is False
    prior = {**HEADERS, "Authorization": "Bearer " + default.json()["token"]}
    assert (await _call_mcp(client, prior, "list_problem_deals")).json()["result"]["isError"]

    headers = await _enable_records(client, csrf)
    assert (await client.get(ADMIN)).json()["records_read"] is True
    assert (await client.post(MCP, headers=prior, json=LIST)).status_code == 401
    tools = (await client.post(MCP, headers=headers, json=LIST)).json()["result"]["tools"]
    assert {t["name"] for t in tools} == set(mcp_server._TOOLS) | set(RECORD_TOOLS)
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["inputSchema"]["additionalProperties"] is False
    async with SessionLocal() as db:
        owner = (await db.scalars(sa.select(Membership))).one()
        person = Contact(
            workspace_id=owner.workspace_id,
            first_name="Sample",
            last_name="Contact",
            primary_email="sample-contact@example.test",
        )
        db.add(person)
        await db.commit()
    client.base_url = "https://testserver"
    result = await _call_mcp(client, headers, "search_contacts", query="Sample")
    assert "sample-contact@example.test" not in result.text
    assert result.json()["result"]["structuredContent"]["items"] == [
        {
            "id": str(person.id),
            "name": "Sample Contact",
            "url": f"https://testserver/contacts?contact={person.id}",
        }
    ]
    monkeypatch.setattr(get_settings(), "mcp_records_enabled", False)
    tools = (await client.post(MCP, headers=headers, json=LIST)).json()["result"]["tools"]
    assert {t["name"] for t in tools} == set(mcp_server._TOOLS)
    blocked = await _call_mcp(client, headers, "get_contact", contact_id=str(person.id))
    assert blocked.json()["result"]["isError"] and str(person.id) not in blocked.text
    assert (await _call_mcp(client, headers, "task_summary")).json()["result"]["structuredContent"]
    revoke = await client.request("DELETE", ADMIN, headers=csrf, json=await current_grant(client))
    assert revoke.status_code == 204
    monkeypatch.setattr(get_settings(), "mcp_records_enabled", True)
    assert (await client.post(MCP, headers=headers, json=LIST)).status_code == 401


@lifespan(app)
async def test_record_budget_survives_rotation_and_errors_and_audit_keep_arguments_private(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    csrf: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instant = datetime.now(UTC)

    class Clock:
        @staticmethod
        def now(tz: object) -> datetime:
            return instant

    secret = "private-search@example.test"
    search = "Sample Personal Query"

    async def unavailable(*args: object) -> None:
        raise RuntimeError(secret)

    monkeypatch.setattr(mcp_server, "datetime", Clock)
    monkeypatch.setattr(mcp_server, "RECORD_LIMIT", 2)
    monkeypatch.setattr(get_settings(), "mcp_records_enabled", True)
    headers = await _enable_records(client, csrf)
    invalid = await _call_mcp(client, headers, "search_contacts", query=secret, extra=secret)
    assert invalid.json()["result"]["isError"] and secret not in invalid.text
    allowed = await _call_mcp(client, headers, "search_contacts", query=search)
    assert allowed.json()["result"]["structuredContent"]["items"] == []
    description, model, _ = RECORD_TOOLS["search_companies"]
    monkeypatch.setitem(RECORD_TOOLS, "search_companies", (description, model, unavailable))
    failure = await _call_mcp(client, headers, "search_companies", query=search)
    assert failure.json()["result"]["isError"]
    assert secret not in failure.text and search not in failure.text
    rotated = await _enable_records(client, csrf)
    limited = await _call_mcp(client, rotated, "search_deals", query=search)
    assert limited.json()["result"]["isError"] and search not in limited.text
    assert "15" in limited.json()["result"]["content"][0]["text"]
    report = await _call_mcp(client, rotated, "sales_summary")
    assert report.json()["result"]["structuredContent"]["cohorts"]
    async with SessionLocal() as db:
        audit = (
            await db.scalars(sa.select(ActivityEvent).where(ActivityEvent.event_type.like("mcp.%")))
        ).all()
        actions = [e for e in audit if e.event_type.startswith("mcp.record_")]
        assert len(actions) == 4
        assert all(set(e.payload) == {"tool"} for e in actions)
        assert sorted((e.event_type, e.payload["tool"]) for e in actions) == [
            ("mcp.record_rejected", "search_contacts"),
            ("mcp.record_rejected", "search_deals"),
            ("mcp.record_requested", "search_companies"),
            ("mcp.record_requested", "search_contacts"),
        ]
        payload = json.dumps([e.payload for e in audit])
        assert secret not in payload and search not in payload
        for credential in (auth, headers, rotated):
            assert credential["Authorization"].split()[1] not in payload
