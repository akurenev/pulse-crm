"""Owner-only token lifecycle and the authenticated MCP transport boundary."""

from __future__ import annotations

import math
import re
import uuid
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Receive, Scope, Send

from app.api.private import PrivateValidationRoute
from app.db import SessionLocal, get_session
from app.integrations.mcp_access import (
    RECORDS,
    REPORTS,
    bearer_challenge,
    client_host,
    find_owner,
    lock_owner,
)
from app.models import McpGrant, McpOAuthClient, McpOAuthGrant, Membership
from app.security import CurrentOwner, SettingsDependency, digest_token, new_token
from app.services.data_access import consume_cursor_page_budget
from app.services.events import record_audit_event


def _require_secure_transport(request: Request, settings: SettingsDependency) -> None:
    if settings.environment == "production" and request.url.scheme != "https":
        raise HTTPException(403, "HTTPS required")


router = APIRouter(
    tags=["MCP"],
    dependencies=[Depends(_require_secure_transport)],
    route_class=PrivateValidationRoute,
)
GRANT_PATH = "/admin/integrations/mcp"
REQUEST_LIMIT = 60


class OAuthConnection(BaseModel):
    id: uuid.UUID
    client_host: str
    records_read: bool
    reports_read: bool
    expires_at: datetime


class McpStatus(BaseModel):
    records_enabled: bool
    records_read: bool
    oauth_enabled: bool
    oauth_connections: list[OAuthConnection]
    enabled: bool
    expires_at: datetime | None


class McpToken(BaseModel):
    records_read: bool
    token: str
    expires_at: datetime


class McpChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    records_read: StrictBool = False
    expected_expires_at: AwareDatetime | None


async def _active(db: AsyncSession, membership: Membership) -> McpGrant | None:
    return await db.scalar(
        sa.select(McpGrant).where(
            McpGrant.membership_id == membership.id,
            McpGrant.expires_at > datetime.now(UTC),
        )
    )


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _expiry(grant: McpGrant | None) -> datetime | None:
    return _utc(grant.expires_at) if grant else None


@router.get(GRANT_PATH)
async def status(
    context: CurrentOwner, settings: SettingsDependency, db: AsyncSession = Depends(get_session)
) -> McpStatus:
    manual = await _active(db, context.membership)
    rows = await db.execute(
        sa.select(McpOAuthGrant, McpOAuthClient)
        .join(McpOAuthClient, McpOAuthClient.id == McpOAuthGrant.client_id)
        .where(
            McpOAuthGrant.membership_id == context.membership.id,
            McpOAuthGrant.expires_at > datetime.now(UTC),
            McpOAuthGrant.access_hash.is_not(None),
        )
        .order_by(McpOAuthGrant.expires_at.desc())
    )
    return McpStatus(
        enabled=settings.mcp_enabled,
        expires_at=_expiry(manual),
        records_enabled=settings.mcp_records_enabled,
        records_read=bool(manual and manual.records_read),
        oauth_enabled=settings.mcp_oauth_enabled,
        oauth_connections=[
            OAuthConnection(
                id=grant.id,
                client_host=client_host(client),
                records_read=RECORDS in grant.scope.split(),
                reports_read=REPORTS in grant.scope.split(),
                expires_at=_utc(grant.expires_at),
            )
            for grant, client in rows
        ],
    )


@router.delete(GRANT_PATH + "/oauth/{grant_id}", status_code=204)
async def revoke_connection(
    grant_id: uuid.UUID, context: CurrentOwner, db: AsyncSession = Depends(get_session)
) -> None:
    await lock_owner(db, context.membership)
    found = await db.scalar(
        sa.delete(McpOAuthGrant)
        .where(McpOAuthGrant.id == grant_id, McpOAuthGrant.membership_id == context.membership.id)
        .returning(McpOAuthGrant.id)
    )
    if found is None:
        raise HTTPException(404, "connection not found")
    record_audit_event(
        db,
        workspace_id=context.workspace_id,
        actor_id=context.user_id,
        entity_id=context.user_id,
        entity_type="user",
        event_type="mcp.oauth_revoked",
    )
    await db.commit()


async def _lock_owner(db: AsyncSession, membership: Membership, change: McpChange) -> None:
    await lock_owner(db, membership)
    if change.expected_expires_at != _expiry(await _active(db, membership)):
        raise HTTPException(409, "MCP token changed")


@router.post(GRANT_PATH, status_code=201)
async def issue_token(
    change: McpChange,
    context: CurrentOwner,
    settings: SettingsDependency,
    db: AsyncSession = Depends(get_session),
) -> McpToken:
    if not settings.mcp_enabled:
        raise HTTPException(403, "MCP disabled")
    await _lock_owner(db, context.membership, change)
    if change.records_read and not settings.mcp_records_enabled:
        raise HTTPException(403, "record access disabled")
    token = "pulse_mcp_" + new_token()
    expires_at = datetime.now(UTC) + timedelta(days=30)
    await db.merge(
        McpGrant(
            membership_id=context.membership.id,
            token_hash=digest_token(token),
            records_read=change.records_read,
            expires_at=expires_at,
        )
    )
    record_audit_event(
        db,
        workspace_id=context.workspace_id,
        actor_id=context.user_id,
        entity_id=context.user_id,
        entity_type="user",
        event_type="mcp.token_issued",
        payload={"records_read": change.records_read},
    )
    await db.commit()
    return McpToken(token=token, expires_at=expires_at, records_read=change.records_read)


@router.delete(GRANT_PATH, status_code=204)
async def revoke_token(
    change: McpChange, context: CurrentOwner, db: AsyncSession = Depends(get_session)
) -> None:
    # Allow cleanup even while MCP is disabled.
    await _lock_owner(db, context.membership, change)
    removed = await db.scalar(
        sa.delete(McpGrant)
        .where(McpGrant.membership_id == context.membership.id)
        .returning(McpGrant.membership_id)
    )
    if removed is not None:
        record_audit_event(
            db,
            workspace_id=context.workspace_id,
            actor_id=context.user_id,
            entity_id=context.user_id,
            entity_type="user",
            event_type="mcp.token_revoked",
        )
    await db.commit()


class McpResponse(Response):
    """Let the SDK own the ASGI body and protocol headers after FastAPI authorization."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = [(k, v) for k, v in scope["headers"] if k not in {b"authorization", b"cookie"}]
        await scope["app"].state.mcp_manager.handle_request(
            {**scope, "headers": headers}, receive, send
        )


@router.api_route("/mcp", methods=["GET", "POST", "DELETE"], include_in_schema=False)
async def mcp_endpoint(request: Request, settings: SettingsDependency) -> Response:
    if not settings.mcp_enabled:
        raise HTTPException(404, "not found")
    if request.url.query:
        raise HTTPException(400, "query parameters are not supported")
    if request.headers.getlist("origin") not in ([], [str(request.base_url).rstrip("/")]):
        raise HTTPException(403, "invalid origin")

    if (
        settings.mcp_oauth_enabled
        and str(request.base_url).rstrip("/") != settings.mcp_oauth_issuer
    ):
        raise HTTPException(403, "invalid MCP origin")
    challenge = bearer_challenge(settings)
    unauthorized = HTTPException(401, "invalid MCP token", headers={"WWW-Authenticate": challenge})
    headers = request.headers.getlist("authorization")
    if len(headers) != 1:
        raise unauthorized
    match = re.fullmatch(r"(?i:Bearer) (pulse_mcp_[A-Za-z0-9_-]{43})", headers[0])
    if not match:
        raise unauthorized
    token_hash = digest_token(match[1])
    async with SessionLocal() as db:
        owner = await find_owner(db, token_hash)
        if owner is None:
            raise unauthorized
        if request.method != "POST":
            raise HTTPException(405, "method not allowed", headers={"Allow": "POST"})
        now = datetime.now(UTC)
        count, start = await consume_cursor_page_budget(
            db,
            workspace_id=owner.workspace_id,
            user_id=owner.user_id,
            resource="mcp",
            window_seconds=60,
            now=now,
        )
        if count == REQUEST_LIMIT + 1:
            record_audit_event(
                db,
                workspace_id=owner.workspace_id,
                actor_id=owner.user_id,
                entity_id=owner.user_id,
                entity_type="user",
                event_type="mcp.rate_limited",
            )
        await db.commit()
        if count > REQUEST_LIMIT:
            retry = max(1, math.ceil((start + timedelta(minutes=1) - now).total_seconds()))
            raise HTTPException(429, "MCP rate limit exceeded", headers={"Retry-After": str(retry)})
    request.state.mcp_token_hash = token_hash
    request.state.mcp_access = owner
    return McpResponse()
