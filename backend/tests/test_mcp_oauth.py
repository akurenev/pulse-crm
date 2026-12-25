"""Exercise the remote OAuth client and the signed-in CRM browser over ASGI."""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import httpx2
import pytest
import sqlalchemy as sa
from mcp import Client
from mcp.client.oauth import Challenge, InMemoryOAuthStore, OAuthApp, ServerSettings, UserAuth
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.db import SessionLocal
from app.main import app, lifespan
from app.models import Contact, McpOAuthClient, McpOAuthGrant, Membership, Role
from app.security import digest_token

ISSUER = "https://testserver"
CALLBACK = "https://assistant.example.com/callback"
MCP = "/api/v1/mcp"
RESOURCE = ISSUER + MCP
OAUTH = MCP + "/oauth"
ADMIN = "/api/v1/admin/integrations/mcp"
CONSENT = ADMIN + "/consent"
METADATA = "/.well-known/oauth-protected-resource" + MCP


@pytest.fixture(autouse=True)
def enabled(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    client.base_url = ISSUER
    settings = get_settings()
    monkeypatch.setattr(settings, "mcp_enabled", True)
    monkeypatch.setattr(settings, "mcp_records_enabled", True)
    monkeypatch.setattr(settings, "mcp_oauth_issuer", ISSUER)
    monkeypatch.setattr(settings, "mcp_oauth_redirect_uris", [CALLBACK])


@pytest.fixture
def csrf(owner_auth: dict[str, object]) -> dict[str, str]:
    return {"X-CSRF-Token": str(owner_auth["csrf_token"])}


async def _register(client: httpx.AsyncClient, method: str = "none") -> dict[str, str]:
    response = await client.post(
        OAUTH + "/register",
        json={
            "redirect_uris": [CALLBACK],
            "token_endpoint_auth_method": method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    assert response.status_code == 201
    registration: dict[str, str] = response.json()
    assert registration["client_id"]
    assert bool(registration.get("client_secret")) == (method != "none")
    return registration


def _authorize(client_id: str, verifier: str) -> dict[str, str]:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "code_challenge": challenge.decode().rstrip("="),
        "code_challenge_method": "S256",
        "resource": RESOURCE,
        "state": secrets.token_urlsafe(),
    }


async def _begin(client: httpx.AsyncClient, params: dict[str, str]) -> str:
    response = await client.get(OAUTH + "/authorize", params=params)
    assert response.is_redirect
    assert response.headers["location"] in {"/mcp/consent", ISSUER + "/mcp/consent"}
    for cookie in client.cookies.jar:
        if cookie.name.startswith("__Host-"):
            assert cookie.secure and cookie.path == "/" and not cookie.domain_specified
            assert cookie.has_nonstandard_attr("HttpOnly")
            break
    else:
        pytest.fail("Missing consent cookie")
    response = await client.get(CONSENT)
    assert response.status_code == 200
    request = response.json()
    assert request["client_host"] == urlsplit(CALLBACK).hostname
    requested = params.get("scope", "reports:read crm:read").split()
    assert request["records_available"] is ("crm:read" in requested)
    assert request["reports_available"] is ("reports:read" in requested)
    return str(request["request_id"])


def _callback(response: httpx.Response, state: str) -> dict[str, list[str]]:
    assert response.status_code == 200
    uri = urlsplit(response.json()["redirect_uri"])
    assert uri._replace(query="").geturl() == CALLBACK
    values = parse_qs(uri.query)
    assert values["state"] == [state] and values["iss"] == [ISSUER]
    return values


async def _code(
    client: httpx.AsyncClient,
    csrf: dict[str, str],
    client_id: str,
    *,
    records: bool = False,
    scope: str | None = None,
) -> dict[str, str]:
    verifier = secrets.token_urlsafe(48)
    params = _authorize(client_id, verifier)
    if scope:
        params["scope"] = scope
    request_id = await _begin(client, params)
    response = await client.post(
        CONSENT,
        headers=csrf,
        json={"request_id": request_id, "approve": True, "records_read": records},
    )
    (code,) = _callback(response, params["state"])["code"]
    return {
        "client_id": client_id,
        "grant_type": "authorization_code",
        "redirect_uri": CALLBACK,
        "resource": RESOURCE,
        "code": code,
        "code_verifier": verifier,
    }


async def _mcp(client: httpx.AsyncClient, access: str, tool: str = "") -> httpx.Response:
    body: dict[str, object] = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    if tool:
        args = {"query": "Client"} if tool == "search_contacts" else {}
        body.update(method="tools/call", params={"name": tool, "arguments": args})
    return await client.post(
        MCP,
        json=body,
        headers={
            "Authorization": f"Bearer {access}",
            "Accept": "application/json, text/event-stream",
        },
    )


async def test_discovery_and_bearer_challenge(client: httpx.AsyncClient) -> None:
    denied = await client.post(MCP)
    assert denied.status_code == 401
    assert ISSUER + METADATA in denied.headers["www-authenticate"]
    protected = (await client.get(METADATA)).json()
    assert protected["resource"] == RESOURCE and protected["authorization_servers"] == [ISSUER]
    metadata = (await client.get("/.well-known/oauth-authorization-server")).json()
    assert metadata["issuer"] == ISSUER
    for key, path in (
        ("registration_endpoint", "/register"),
        ("authorization_endpoint", "/authorize"),
        ("token_endpoint", "/token"),
        ("revocation_endpoint", "/revoke"),
    ):
        assert metadata[key] == ISSUER + OAUTH + path
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert set(metadata["scopes_supported"]) == {"reports:read", "crm:read"}
    assert (await client.get("http://testserver" + METADATA)).status_code == 403


async def test_registration_and_authorization_are_bound_to_exact_urls(
    client: httpx.AsyncClient,
) -> None:
    for uris in ([], [CALLBACK + "/other"], [CALLBACK, CALLBACK + "/other"]):
        response = await client.post(
            OAUTH + "/register", json={"redirect_uris": uris, "token_endpoint_auth_method": "none"}
        )
        assert response.status_code == 400
    registration = await _register(client)
    params = _authorize(registration["client_id"], secrets.token_urlsafe(48))
    for field, value in (
        ("redirect_uri", CALLBACK + "/other"),
        ("resource", None),
        ("resource", ISSUER + "/api/v1/deals"),
        ("state", None),
        ("code_challenge", None),
        ("code_challenge_method", "plain"),
        ("scope", "crm:write"),
    ):
        changed = params.copy()
        if value is None:
            del changed[field]
        else:
            changed[field] = value
        denied = await client.get(OAUTH + "/authorize", params=changed)
        if field in {"redirect_uri", "state"}:
            assert denied.status_code == 400 and "location" not in denied.headers
        else:
            target = urlsplit(denied.headers["location"])
            assert target._replace(query="").geturl() == CALLBACK
            error = parse_qs(target.query)
            assert (
                error["error"] and error["state"] == [params["state"]] and error["iss"] == [ISSUER]
            )
            assert "code" not in error


async def test_consent_requires_owner_csrf_and_current_request_and_can_be_declined(
    client: httpx.AsyncClient,
    csrf: dict[str, str],
) -> None:
    registration = await _register(client)
    params = _authorize(registration["client_id"], secrets.token_urlsafe(48))
    request_id = await _begin(client, params)
    decision = {"request_id": request_id, "approve": False, "records_read": False}
    assert (await client.post(CONSENT, json=decision)).status_code == 403
    # A second tab replaces the flow cookie. The first tab cannot approve that request.
    next_id = await _begin(client, params)
    stale = {**decision, "approve": True}
    assert (await client.post(CONSENT, headers=csrf, json=stale)).status_code == 400
    decision["request_id"] = next_id
    denied = await client.post(CONSENT, headers=csrf, json=decision)
    result = _callback(denied, params["state"])
    assert result["error"] == ["access_denied"] and "code" not in result
    assert (await client.post(CONSENT, headers=csrf, json=decision)).status_code == 400
    assert (await client.get(ADMIN)).json()["oauth_connections"] == []
    decision["request_id"] = await _begin(client, params)
    async with SessionLocal() as db:
        await db.execute(sa.update(Membership).values(role=Role.admin))
        await db.commit()
    assert (await client.get(CONSENT)).status_code == 403
    decision["approve"] = True
    assert (await client.post(CONSENT, headers=csrf, json=decision)).status_code == 403


@pytest.mark.parametrize("method", ["none", "client_secret_basic", "client_secret_post"])
@lifespan(app)
async def test_report_consent_cannot_be_used_to_read_records_or_the_crm_api(
    client: httpx.AsyncClient,
    csrf: dict[str, str],
    method: str,
) -> None:
    registration = await _register(client, method)
    form = await _code(client, csrf, registration["client_id"])
    # The OAuth client has no access to the browser's authenticated CRM session.
    client.cookies.clear()
    auth = None
    if method != "none":
        assert (await client.post(OAUTH + "/token", data=form)).status_code in {400, 401}
        if method == "client_secret_basic":
            auth = httpx.BasicAuth(form.pop("client_id"), registration["client_secret"])
        else:
            form["client_secret"] = registration["client_secret"]
    response = await client.post(OAUTH + "/token", data=form, auth=auth)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    tokens = response.json()
    assert tokens["token_type"].lower() == "bearer" and tokens["expires_in"] == 900
    assert tokens["scope"] == "reports:read"
    access = tokens["access_token"]
    tools = (await _mcp(client, access)).json()["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "sales_summary",
        "pipeline_risks",
        "task_summary",
        "renewal_summary",
    }
    report = (await _mcp(client, access, "task_summary")).json()["result"]
    assert report["structuredContent"]["as_of"]
    blocked = (await _mcp(client, access, "search_contacts")).json()["result"]
    assert blocked["isError"]
    assert "crm:read" in blocked["_meta"]["mcp/www_authenticate"][0]
    assert (await _mcp(client, tokens["refresh_token"])).status_code == 401
    denied = await client.get(ADMIN, headers={"Authorization": f"Bearer {access}"})
    assert denied.status_code == 401
    assert (await client.post(OAUTH + "/token", data=form, auth=auth)).status_code == 400
    assert (await _mcp(client, access)).status_code == 401


async def test_exchange_requires_original_client_verifier_redirect_and_resource(
    client: httpx.AsyncClient,
    csrf: dict[str, str],
) -> None:
    original, other = await _register(client), await _register(client)
    for field, value in (
        ("client_id", other["client_id"]),
        ("code_verifier", secrets.token_urlsafe(48)),
        ("redirect_uri", CALLBACK + "/other"),
        ("resource", ISSUER),
        ("resource", None),
    ):
        form = await _code(client, csrf, original["client_id"])
        if value is None:
            del form[field]
        else:
            form[field] = value
        denied = await client.post(OAUTH + "/token", data=form)
        assert denied.status_code == 400 and "access_token" not in denied.json()


@pytest.mark.parametrize("scope", ["reports:read", "crm:read"])
@lifespan(app)
async def test_only_requested_tools_are_visible_and_callable(
    client: httpx.AsyncClient, csrf: dict[str, str], scope: str
) -> None:
    client_id = (await _register(client))["client_id"]
    records = scope == "crm:read"
    form = await _code(client, csrf, client_id, scope=scope, records=records)
    tokens = (await client.post(OAUTH + "/token", data=form)).json()
    assert tokens["scope"] == scope
    tools = (await _mcp(client, tokens["access_token"])).json()["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert ("search_contacts" in names) is records
    assert ("sales_summary" in names) is not records
    forbidden = "sales_summary" if records else "search_contacts"
    result = await _mcp(client, tokens["access_token"], forbidden)
    assert result.json()["result"]["isError"]


@lifespan(app)
async def test_explicit_record_consent_and_owner_revocation(
    client: httpx.AsyncClient,
    csrf: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registration = await _register(client)
    form = await _code(client, csrf, registration["client_id"], records=True)
    tokens = (await client.post(OAUTH + "/token", data=form)).json()
    assert set(tokens["scope"].split()) == {"reports:read", "crm:read"}
    access = tokens["access_token"]
    async with SessionLocal() as db:
        workspace_id = await db.scalar(sa.select(Membership.workspace_id))
        contact = Contact(
            workspace_id=workspace_id,
            first_name="Test",
            last_name="Client",
            primary_email="private@example.test",
        )
        db.add(contact)
        await db.commit()
    tools = (await _mcp(client, access)).json()["result"]["tools"]
    assert "search_contacts" in {t["name"] for t in tools}
    result = await _mcp(client, access, "search_contacts")
    assert result.json()["result"]["structuredContent"]["items"] == [
        {
            "id": str(contact.id),
            "name": "Test Client",
            "url": f"{ISSUER}/contacts?contact={contact.id}",
        }
    ]
    assert "private@example.test" not in result.text
    status = await client.get(ADMIN)
    assert access not in status.text and tokens["refresh_token"] not in status.text
    (connection,) = status.json()["oauth_connections"]
    assert connection["records_read"] and connection["reports_read"]
    monkeypatch.setattr(get_settings(), "mcp_records_enabled", False)
    blocked = (await _mcp(client, access, "search_contacts")).json()["result"]
    assert blocked["isError"]
    endpoint = ADMIN + "/oauth/" + connection["id"]
    assert (await client.delete(endpoint)).status_code == 403
    assert (await client.delete(endpoint, headers=csrf)).status_code == 204
    assert (await _mcp(client, access)).status_code == 401
    assert (await client.get(ADMIN)).json()["oauth_connections"] == []


@pytest.mark.parametrize("replay", [True, False])
@lifespan(app)
async def test_rotating_refresh_family_is_revoked_on_replay_or_explicit_revocation(
    client: httpx.AsyncClient,
    csrf: dict[str, str],
    replay: bool,
) -> None:
    client_id = (await _register(client))["client_id"]
    form = await _code(client, csrf, client_id)
    client.cookies.clear()
    tokens = (await client.post(OAUTH + "/token", data=form)).json()
    async with SessionLocal() as db:
        grant = (await db.scalars(sa.select(McpOAuthGrant))).one()
        assert grant.access_hash == digest_token(tokens["access_token"])
        assert grant.code_hash == digest_token(form["code"]) and grant.flow_hash is None
        grant.access_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await db.commit()
    assert (await _mcp(client, tokens["access_token"])).status_code == 401
    refresh = {
        "client_id": client_id,
        "grant_type": "refresh_token",
        "resource": RESOURCE,
        "refresh_token": tokens["refresh_token"],
    }
    denied = await client.post(OAUTH + "/token", data={**refresh, "scope": "crm:read"})
    assert denied.status_code == 400 and denied.json()["error"] == "invalid_scope"
    rotated = (await client.post(OAUTH + "/token", data=refresh)).json()
    assert rotated["refresh_token"] != tokens["refresh_token"]
    assert rotated["access_token"] != tokens["access_token"]
    assert rotated["scope"] == "reports:read"
    assert (await _mcp(client, rotated["access_token"])).status_code == 200
    if replay:
        assert (await client.post(OAUTH + "/token", data=refresh)).status_code == 400
    else:
        revoke = {"client_id": client_id, "token": rotated["refresh_token"]}
        assert (await client.post(OAUTH + "/revoke", data=revoke)).status_code == 200
    assert (await _mcp(client, rotated["access_token"])).status_code == 401
    refresh["refresh_token"] = rotated["refresh_token"]
    assert (await client.post(OAUTH + "/token", data=refresh)).status_code == 400


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@lifespan(app)
async def test_sdk_discovers_registers_and_authorizes_without_manual_token(
    client: httpx.AsyncClient, csrf: dict[str, str], mode: str
) -> None:
    def transport() -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app))

    async def browser(auth: UserAuth, challenge: Challenge | None) -> None:
        flow = await auth.start_authorization(challenge, session_id="test-browser")
        redirect = await client.get(flow.url)
        assert redirect.headers["location"] == "/mcp/consent"
        details = (await client.get(CONSENT)).json()
        decision = await client.post(
            CONSENT,
            headers=csrf,
            json={"request_id": details["request_id"], "approve": True, "records_read": True},
        )
        await auth.finish_authorization(decision.json()["redirect_uri"], session_id="test-browser")

    oauth = OAuthApp(
        "Test assistant",
        store=InMemoryOAuthStore(),
        server_settings={
            RESOURCE: ServerSettings(redirect_uri=CALLBACK, allow_fixed_redirect_uri=True)
        },
        http_client_factory=transport,
        authorization_handler=browser,
    )
    auth = oauth.auth(RESOURCE, user_id="test")
    async with transport() as http:
        http.auth = auth
        async with Client(streamable_http_client(RESOURCE, http_client=http), mode=mode) as sdk:
            tools = (await sdk.list_tools()).tools
            assert len(tools) == 13
            assert all(t.meta and "securitySchemes" in t.meta for t in tools)
            for name, arguments in [
                ("manager_summary", {"window": "older"}),
                ("data_quality", {"issue": "duplicate_contacts"}),
                ("pipeline_risks", {"window": "all"}),
            ]:
                review = await sdk.call_tool(name, arguments)
                assert not review.is_error and review.structured_content
            await auth.refresh()
            result = await sdk.call_tool("list_problem_deals", {"reason": "overdue"})
            assert result.structured_content and result.structured_content["items"] == []
    assert await auth.delete_tokens(revoke=True)
    assert (await client.get(ADMIN)).json()["oauth_connections"] == []


def test_settings_require_trusted_https_issuer_and_exact_callbacks() -> None:
    for issuer, callbacks in [
        (ISSUER, []),
        ("", [CALLBACK]),
        (ISSUER + "/", [CALLBACK]),
        ("https://another.example.com", [CALLBACK]),
        ("http://testserver", [CALLBACK]),
        (ISSUER, [CALLBACK + "#fragment"]),
        (ISSUER, [CALLBACK + "?param=value"]),
        (ISSUER, ["https://*.example.com/callback"]),
        (ISSUER, ["https://test@assistant.example.com/callback"]),
    ]:
        with pytest.raises(ValidationError):
            Settings(mcp_oauth_issuer=issuer, mcp_oauth_redirect_uris=callbacks)
    assert Settings(
        mcp_enabled=True, mcp_oauth_issuer=ISSUER, mcp_oauth_redirect_uris=[CALLBACK]
    ).mcp_oauth_enabled


async def test_code_only_and_reuse_of_registered_client_after_expiry(
    client: httpx.AsyncClient, csrf: dict[str, str]
) -> None:
    data = {
        "redirect_uris": [CALLBACK],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code"],
    }
    registration = (await client.post(OAUTH + "/register", json=data)).json()
    client_id = registration["client_id"]
    form = await _code(client, csrf, client_id)
    tokens = (await client.post(OAUTH + "/token", data=form)).json()
    assert "refresh_token" not in tokens and tokens["expires_in"] == 900
    async with SessionLocal() as db:
        old = datetime.now(UTC) - timedelta(days=31)
        await db.execute(sa.update(McpOAuthClient).values(created_at=old))
        await db.execute(sa.update(McpOAuthGrant).values(expires_at=old))
        await db.commit()
    assert (await _mcp(client, tokens["access_token"])).status_code == 401
    await _register(client)
    assert await _begin(client, _authorize(client_id, secrets.token_urlsafe(48)))


async def test_expired_flow_and_code_cannot_be_used(
    client: httpx.AsyncClient, csrf: dict[str, str]
) -> None:
    async def expire() -> None:
        async with SessionLocal() as db:
            await db.execute(
                sa.update(McpOAuthGrant).values(expires_at=datetime.now(UTC) - timedelta(seconds=5))
            )
            await db.commit()

    client_id = (await _register(client))["client_id"]
    await _begin(client, _authorize(client_id, secrets.token_urlsafe(48)))
    await expire()
    assert (await client.get(CONSENT)).status_code == 400
    form = await _code(client, csrf, client_id)
    await expire()
    assert (await client.post(OAUTH + "/token", data=form)).json()["error"] == "invalid_grant"
    assert (await client.post("http://testserver" + MCP)).status_code == 403
