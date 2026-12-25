"""First-party MCP OAuth server. Only registered HTTPS callbacks, code + S256."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import parse_qsl, urlencode

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.private import PrivateValidationRoute
from app.config import Settings
from app.db import get_session
from app.integrations.mcp_access import (
    METADATA_PATH,
    RECORDS,
    REPORTS,
    RESOURCE_PATH,
    client_host,
    lock_owner,
    scopes,
)
from app.models import McpOAuthClient as Client
from app.models import McpOAuthGrant as Grant
from app.models import McpOAuthRefresh as Refresh
from app.models import Membership, Role, User
from app.security import CurrentOwner, SettingsDependency, digest_token, new_token
from app.services.events import record_audit_event

OAUTH = RESOURCE_PATH + "/oauth"
CONSENT = "/api/v1/admin/integrations/mcp/consent"
FLOW_COOKIE = "__Host-pulse-mcp"
METHODS = ["none", "client_secret_basic", "client_secret_post"]
GRANTS = ["authorization_code", "refresh_token"]
DB = Annotated[AsyncSession, Depends(get_session)]


def _configured(request: Request, settings: SettingsDependency) -> None:
    if not settings.mcp_oauth_enabled:
        raise HTTPException(404, "not found")
    if str(request.base_url).rstrip("/") != settings.mcp_oauth_issuer:
        raise HTTPException(403, "invalid OAuth origin")


router = APIRouter(
    tags=["MCP OAuth"], dependencies=[Depends(_configured)], route_class=PrivateValidationRoute
)


@router.get(METADATA_PATH)
@router.get(METADATA_PATH + RESOURCE_PATH)
async def protected_resource(settings: SettingsDependency) -> dict[str, Any]:
    return {
        "resource": settings.mcp_oauth_issuer + RESOURCE_PATH,
        "authorization_servers": [settings.mcp_oauth_issuer],
        "scopes_supported": scopes(settings),
        "bearer_methods_supported": ["header"],
    }


@router.get("/.well-known/oauth-authorization-server")
async def metadata(settings: SettingsDependency) -> dict[str, Any]:
    endpoint = settings.mcp_oauth_issuer + OAUTH
    return {
        "issuer": settings.mcp_oauth_issuer,
        "authorization_endpoint": endpoint + "/authorize",
        "token_endpoint": endpoint + "/token",
        "registration_endpoint": endpoint + "/register",
        "revocation_endpoint": endpoint + "/revoke",
        "authorization_response_iss_parameter_supported": True,
        "token_endpoint_auth_methods_supported": METHODS,
        "revocation_endpoint_auth_methods_supported": METHODS,
        "scopes_supported": scopes(settings),
        "grant_types_supported": GRANTS,
        "response_types_supported": ["code"],
        "code_challenge_methods_supported": ["S256"],
    }


def _error(error: str = "invalid_request") -> JSONResponse:
    if error == "invalid_client":
        return JSONResponse(
            {"error": error}, 401, headers={"WWW-Authenticate": 'Basic realm="MCP"'}
        )
    if error == "temporarily_unavailable":
        return JSONResponse({"error": error}, 429, headers={"Retry-After": "60"})
    return JSONResponse({"error": error}, 400)


async def _body(request: Request, content_type: str) -> bytes:
    if (
        request.url.query
        or request.headers.get("content-type", "").split(";")[0].strip().lower() != content_type
    ):
        raise ValueError
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 16384:
            raise ValueError
        body.extend(chunk)
    return bytes(body)


def _params(raw: bytes) -> dict[str, str]:
    if len(raw) > 16384:
        raise ValueError
    fields = parse_qsl(
        raw.decode("utf8"),
        keep_blank_values=True,
        strict_parsing=True,
        errors="strict",
        max_num_fields=32,
    )
    result = dict(fields)
    if len(result) != len(fields) or any("\0" in part for pair in fields for part in pair):
        raise ValueError
    return result


def _scope(allowed: list[str], requested: str | None) -> str | None:
    values = allowed if requested is None else requested.split(" ")
    if not values or not set(values).issubset(allowed):
        return None
    return " ".join(v for v in allowed if v in values)


class Registration(BaseModel):
    # No fetching client-provided names, icons or URLs. Identify the recipient
    # on the consent screen only by the configured callback hostname.
    redirect_uris: list[str] = Field(min_length=1, max_length=1)
    token_endpoint_auth_method: Literal["none", "client_secret_post", "client_secret_basic"] = (
        "client_secret_basic"
    )
    grant_types: list[str] = GRANTS
    response_types: list[str] = ["code"]
    scope: str | None = None


@router.post(OAUTH + "/register")
async def register(request: Request, settings: SettingsDependency, db: DB) -> Response:
    try:
        data = Registration.model_validate_json(await _body(request, "application/json"))
    except (ValidationError, ValueError):
        return _error("invalid_client_metadata")
    callback = data.redirect_uris[0]
    if callback not in settings.mcp_oauth_redirect_uris:
        return _error("invalid_redirect_uri")
    scope = _scope(scopes(settings), data.scope)
    if (
        not scope
        or set(data.grant_types) not in ({"authorization_code"}, set(GRANTS))
        or data.response_types != ["code"]
    ):
        return _error("invalid_client_metadata")
    now = datetime.now(UTC)
    # Bound public registration and clear abandoned clients without expiring live links.
    recent = await db.scalar(
        sa.select(sa.func.count())
        .select_from(Client)
        .where(Client.created_at > now - timedelta(minutes=1))
    )
    if recent and recent >= 60:
        return _error("temporarily_unavailable")
    await db.execute(sa.delete(Grant).where(Grant.expires_at <= now))
    await db.execute(
        sa.delete(Client)
        .where(
            Client.created_at < now - timedelta(days=30),
            Client.authorized.is_(False),
            ~sa.exists().where(Grant.client_id == Client.id),
        )
        .execution_options(synchronize_session=False)
    )
    secret = None if data.token_endpoint_auth_method == "none" else new_token()
    client = Client(
        id=new_token(),
        issuer=settings.mcp_oauth_issuer,
        redirect_uri=callback,
        auth_method=data.token_endpoint_auth_method,
        allow_refresh="refresh_token" in data.grant_types,
        scope=scope,
        secret_hash=digest_token(secret) if secret else None,
        created_at=now,
    )
    db.add(client)
    await db.commit()
    result = data.model_dump()
    result.update(client_id=client.id, client_id_issued_at=int(now.timestamp()), scope=scope)
    if secret:
        result.update(client_secret=secret, client_secret_expires_at=0)
    return JSONResponse(result, 201)


async def _client(db: AsyncSession, settings: Settings, key: str) -> Client | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
        return None
    client = await db.get(Client, key)
    if (
        not client
        or client.issuer != settings.mcp_oauth_issuer
        or client.redirect_uri not in settings.mcp_oauth_redirect_uris
    ):
        return None
    return client


@router.get(OAUTH + "/authorize")
async def authorize(request: Request, settings: SettingsDependency, db: DB) -> Response:
    try:
        params = _params(request.scope["query_string"])
    except ValueError:
        return _error()
    client = await _client(db, settings, params.get("client_id", ""))
    if not client or client.redirect_uri != params.get("redirect_uri"):
        return _error()
    state = params.get("state", "")
    challenge = params.get("code_challenge", "")
    resource = settings.mcp_oauth_issuer + RESOURCE_PATH
    if not 1 <= len(state) <= 2048:
        return _error()

    def deny(reason: str) -> Response:
        # Only return errors to the exact verified URI, with RFC 9207 issuer binding.
        values = {"error": reason, "state": state, "iss": settings.mcp_oauth_issuer}
        return RedirectResponse(client.redirect_uri + "?" + urlencode(values), 303)

    if params.get("response_type") != "code":
        return deny("unsupported_response_type")
    if params.get("code_challenge_method") != "S256" or not re.fullmatch(
        r"[a-zA-Z0-9_-]{43}", challenge
    ):
        return deny("invalid_request")
    if params.get("resource") != resource:
        return deny("invalid_target")
    allowed = [s for s in scopes(settings) if s in client.scope.split()]
    scope = _scope(allowed, params.get("scope"))
    if not scope:
        return deny("invalid_scope")
    now = datetime.now(UTC)
    await db.execute(sa.delete(Grant).where(Grant.expires_at <= now))
    pending = await db.scalar(
        sa.select(sa.func.count())
        .select_from(Grant)
        .where(Grant.client_id == client.id, Grant.flow_hash.is_not(None))
    )
    if pending and pending >= 100:
        return deny("temporarily_unavailable")
    flow = new_token()
    db.add(
        Grant(
            client_id=client.id,
            resource=resource,
            scope=scope,
            state=state,
            challenge=challenge,
            flow_hash=digest_token(flow),
            expires_at=now + timedelta(minutes=10),
        )
    )
    await db.commit()
    response = RedirectResponse("/mcp/consent", 303)
    response.set_cookie(
        FLOW_COOKIE, flow, max_age=600, httponly=True, secure=True, samesite="lax", path="/"
    )
    return response


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str
    approve: bool
    records_read: bool


async def _pending(
    request: Request,
    settings: Settings,
    db: AsyncSession,
    context: CurrentOwner,
    *,
    lock: bool = False,
) -> tuple[Grant, Client, str]:
    flow = request.cookies.get(FLOW_COOKIE)
    if not context.via_cookie or not flow:
        raise HTTPException(400, "invalid request")
    query = sa.select(Grant).where(
        Grant.flow_hash == digest_token(flow),
        Grant.expires_at > datetime.now(UTC),
        Grant.membership_id.is_(None),
        Grant.resource == settings.mcp_oauth_issuer + RESOURCE_PATH,
    )
    grant = await db.scalar(query.with_for_update() if lock else query)
    client = await _client(db, settings, grant.client_id) if grant else None
    if not grant or not client:
        raise HTTPException(400, "invalid request")
    # A second authorization in another tab or a login change invalidates this form.
    key = hmac.digest(
        settings.secret_key.encode(), f"mcp:{grant.id}:{context.session.id}".encode(), "sha256"
    ).hex()
    return grant, client, key


@router.get(CONSENT)
async def consent(
    request: Request, settings: SettingsDependency, db: DB, context: CurrentOwner
) -> dict[str, Any]:
    grant, client, key = await _pending(request, settings, db, context)
    return {
        "request_id": key,
        "client_host": client_host(client),
        "records_available": settings.mcp_records_enabled and RECORDS in grant.scope.split(),
        "reports_available": REPORTS in grant.scope.split(),
    }


@router.post(CONSENT)
async def decide(
    request: Request,
    settings: SettingsDependency,
    db: DB,
    context: CurrentOwner,
    decision: Decision,
) -> Response:
    await lock_owner(db, context.membership)
    grant, client, key = await _pending(request, settings, db, context, lock=True)
    if not secrets.compare_digest(key.encode(), decision.request_id.encode()):
        raise HTTPException(400, "invalid request")
    result = {"iss": settings.mcp_oauth_issuer, "state": grant.state or ""}
    if decision.approve:
        requested = grant.scope.split()
        if decision.records_read and (not settings.mcp_records_enabled or RECORDS not in requested):
            raise HTTPException(400, "invalid scope")
        if REPORTS not in requested and not decision.records_read:
            raise HTTPException(400, "empty scope")
        grant.scope = grant.scope if decision.records_read else REPORTS
        grant.flow_hash = grant.state = None
        grant.membership_id = context.membership.id
        result["code"] = new_token()
        grant.code_hash = digest_token(result["code"])
        grant.expires_at = datetime.now(UTC) + timedelta(minutes=2)
    else:
        result["error"] = "access_denied"
        await db.delete(grant)
    record_audit_event(
        db,
        workspace_id=context.workspace_id,
        actor_id=context.user_id,
        entity_type="user",
        entity_id=context.user_id,
        event_type="mcp.oauth_approved" if decision.approve else "mcp.oauth_denied",
        payload={"records_read": decision.approve and decision.records_read},
    )
    await db.commit()
    response = JSONResponse({"redirect_uri": client.redirect_uri + "?" + urlencode(result)})
    response.delete_cookie(FLOW_COOKIE, secure=True, httponly=True)
    return response


async def _authenticate(
    request: Request, db: AsyncSession, settings: Settings, params: dict[str, str]
) -> Client | None:
    headers = request.headers.getlist("authorization")
    client_id = params.get("client_id", "")
    secret = params.get("client_secret")
    if headers:
        scheme, _, encoded = headers[0].partition(" ")
        if len(headers) != 1 or scheme.lower() != "basic" or secret is not None:
            return None
        try:
            key, secret = base64.b64decode(encoded, validate=True).decode("ascii").split(":", 1)
        except ValueError:
            return None
        if client_id and client_id != key:
            return None
        client_id = key
        method = "client_secret_basic"
    else:
        method = "client_secret_post" if secret is not None else "none"
    client = await _client(db, settings, client_id)
    if not client or method != client.auth_method:
        return None
    if client.secret_hash and (
        not secret or not secrets.compare_digest(client.secret_hash, digest_token(secret))
    ):
        return None
    return client


async def _revoke(db: AsyncSession, grant: Grant, event_type: str) -> None:
    member = await db.get(Membership, grant.membership_id)
    if member:
        record_audit_event(
            db,
            workspace_id=member.workspace_id,
            actor_id=member.user_id,
            entity_type="user",
            entity_id=member.user_id,
            event_type=event_type,
        )
    await db.delete(grant)
    await db.commit()


@router.post(OAUTH + "/revoke")
async def revoke(request: Request, settings: SettingsDependency, db: DB) -> Response:
    try:
        params = _params(await _body(request, "application/x-www-form-urlencoded"))
    except ValueError:
        return _error()
    client = await _authenticate(request, db, settings, params)
    if not client:
        return _error("invalid_client")
    if not params.get("token"):
        return _error()
    token_hash = digest_token(params["token"])
    grant = await db.scalar(
        sa.select(Grant)
        .where(
            Grant.client_id == client.id,
            sa.or_(
                Grant.access_hash == token_hash,
                sa.exists().where(Refresh.grant_id == Grant.id, Refresh.token_hash == token_hash),
            ),
        )
        .with_for_update()
    )
    if grant:
        await _revoke(db, grant, "mcp.oauth_revoked")
    return Response(status_code=200)


@router.post(OAUTH + "/token")
async def token(request: Request, settings: SettingsDependency, db: DB) -> Response:
    try:
        params = _params(await _body(request, "application/x-www-form-urlencoded"))
    except ValueError:
        return _error()
    client = await _authenticate(request, db, settings, params)
    if not client:
        return _error("invalid_client")
    kind = params.get("grant_type")
    now = datetime.now(UTC)
    resource = settings.mcp_oauth_issuer + RESOURCE_PATH
    if params.get("resource", resource if kind == "refresh_token" else "") != resource:
        return _error("invalid_target")
    # Serialize code consumption, refresh rotation, revocation and replay detection.
    query = (
        sa.select(Grant)
        .join(Membership, Membership.id == Grant.membership_id)
        .join(User, User.id == Membership.user_id)
        .where(
            Grant.client_id == client.id,
            Grant.resource == resource,
            Grant.expires_at > now,
            Membership.role == Role.owner,
            User.is_active.is_(True),
        )
        .with_for_update(of=Grant)
    )
    if kind == "authorization_code":
        verifier = params.get("code_verifier", "")
        if params.get("redirect_uri") != client.redirect_uri or not re.fullmatch(
            r"[0-9A-Za-z._~-]{43,128}", verifier
        ):
            return _error("invalid_grant")
        grant = await db.scalar(
            query.where(Grant.code_hash == digest_token(params.get("code", "")))
        )
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        if not grant or not secrets.compare_digest(grant.challenge, challenge):
            return _error("invalid_grant")
        # Retain only the digest to recognize a verified replay after a successful exchange.
        if grant.access_hash is not None:
            await _revoke(db, grant, "mcp.oauth_replay")
            return _error("invalid_grant")
        client.authorized = True
        grant.expires_at = now + (
            timedelta(days=30) if client.allow_refresh else timedelta(minutes=15)
        )
    elif kind == "refresh_token" and client.allow_refresh:
        refresh_hash = digest_token(params.get("refresh_token", ""))
        grant = await db.scalar(
            query.where(
                Grant.id
                == sa.select(Refresh.grant_id)
                .where(Refresh.token_hash == refresh_hash)
                .scalar_subquery()
            )
        )
        if not grant:
            return _error("invalid_grant")
        # Read after acquiring the grant lock, even if two refreshes arrived together.
        previous = await db.get(Refresh, refresh_hash)
        if previous is None or previous.used:
            await _revoke(db, grant, "mcp.oauth_replay")
            return _error("invalid_grant")
        previous.used = True
    else:
        return _error("unsupported_grant_type")

    allowed = [s for s in scopes(settings) if s in grant.scope.split()]
    effective = _scope(allowed, params.get("scope"))
    if not effective:
        return _error("invalid_scope")
    # Never restore rights removed by a narrower refresh request or a server switch.
    grant.scope = effective
    expires_at = grant.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    lifetime = min(900, int((expires_at - now).total_seconds()))
    if lifetime <= 0:
        return _error("invalid_grant")
    access = "pulse_mcp_" + new_token()
    grant.access_hash = digest_token(access)
    grant.access_expires_at = now + timedelta(seconds=lifetime)
    result: dict[str, Any] = {
        "token_type": "Bearer",
        "access_token": access,
        "expires_in": lifetime,
        "scope": effective,
        "resource": resource,
    }
    if client.allow_refresh:
        refresh = new_token()
        db.add(Refresh(grant_id=grant.id, token_hash=digest_token(refresh)))
        result["refresh_token"] = refresh
    await db.commit()
    return JSONResponse(result)
