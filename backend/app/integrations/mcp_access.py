"""Authorization shared by MCP transport, tool dispatch and OAuth."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.models import McpGrant, McpOAuthClient, McpOAuthGrant, Membership, Role, User

REPORTS = "reports:read"
RECORDS = "crm:read"
RESOURCE_PATH = "/api/v1/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource"


def scopes(settings: Settings) -> list[str]:
    return [REPORTS, RECORDS] if settings.mcp_records_enabled else [REPORTS]


def bearer_challenge(settings: Settings, required: str | None = None) -> str:
    if not settings.mcp_oauth_enabled:
        return "Bearer"
    metadata = settings.mcp_oauth_issuer + METADATA_PATH + RESOURCE_PATH
    scope = required or " ".join(scopes(settings))
    challenge = f'Bearer resource_metadata="{metadata}", scope="{scope}"'
    if required:
        challenge += ', error="insufficient_scope"'
    return challenge


def client_host(client: McpOAuthClient) -> str:
    return urlsplit(client.redirect_uri).hostname or ""


async def lock_owner(db: AsyncSession, membership: Membership) -> None:
    # Serialize issuing credentials and accepting OAuth requests with role changes.
    found = await db.scalar(
        sa.select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.id == membership.id,
            Membership.workspace_id == membership.workspace_id,
            Membership.role == Role.owner,
            User.is_active.is_(True),
        )
        .with_for_update(of=Membership)
    )
    if found is None:
        raise HTTPException(403, "insufficient role")


@dataclass(frozen=True)
class Access:
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    reports_read: bool
    records_read: bool


async def find_owner(db: AsyncSession, token_hash: str) -> Access | None:
    settings = get_settings()
    if not settings.mcp_enabled:
        return None
    now = datetime.now(UTC)
    owner = (
        sa.select(Membership)
        .join(User, User.id == Membership.user_id)
        .where(Membership.role == Role.owner, User.is_active.is_(True))
    )
    manual = (
        await db.execute(
            owner.add_columns(McpGrant.records_read)
            .join(McpGrant, McpGrant.membership_id == Membership.id)
            .where(McpGrant.token_hash == token_hash, McpGrant.expires_at > now)
        )
    ).one_or_none()
    if manual:
        member = manual.Membership
        return Access(
            member.workspace_id,
            member.user_id,
            True,
            manual.records_read and settings.mcp_records_enabled,
        )
    if not settings.mcp_oauth_enabled:
        return None
    oauth = (
        await db.execute(
            owner.add_columns(McpOAuthGrant.scope)
            .join(McpOAuthGrant, McpOAuthGrant.membership_id == Membership.id)
            .join(McpOAuthClient, McpOAuthClient.id == McpOAuthGrant.client_id)
            .where(
                McpOAuthGrant.access_hash == token_hash,
                McpOAuthGrant.access_expires_at > now,
                McpOAuthGrant.expires_at > now,
                McpOAuthGrant.resource == settings.mcp_oauth_issuer + RESOURCE_PATH,
                McpOAuthClient.issuer == settings.mcp_oauth_issuer,
                McpOAuthClient.redirect_uri.in_(settings.mcp_oauth_redirect_uris),
            )
        )
    ).one_or_none()
    if not oauth:
        return None
    member = oauth.Membership
    allowed = set(oauth.scope.split()) & set(scopes(settings))
    if not allowed:
        return None
    return Access(member.workspace_id, member.user_id, REPORTS in allowed, RECORDS in allowed)
