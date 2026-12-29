"""One-use MAX links carry context, never proof of a customer's identity."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.integrations.channels.base import NormalizedInboundMessage
from app.integrations.max_transport_models import MaxBotBinding, MaxInvite
from app.integrations.models import (
    ChannelConnection,
    ChannelKind,
    ConnectionStatus,
    Conversation,
    ExternalIdentity,
)
from app.integrations.topic_models import ConversationTopic
from app.integrations.topics import bot_reply
from app.integrations.transports import MAX_API_ROOT
from app.models import Contact, Deal, DealContact, Membership, Role, Stage, StageType, User, utcnow
from app.security import CurrentMutationUser, CurrentUser
from app.services.access import ensure_deal_access
from app.services.events import record_audit_event

router = APIRouter(prefix="/max/invites", tags=["max-dialogs"])
BOT_HOST = urlsplit(MAX_API_ROOT).netloc.partition(".")[2]


class InviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deal_id: UUID
    connection_id: UUID


class InviteLink(BaseModel):
    url: str
    expires_at: datetime


def _channels(workspace: UUID, deal: Deal) -> Any:
    return (
        sa.select(ChannelConnection.id, ChannelConnection.name, MaxBotBinding.username)
        .join(MaxBotBinding, MaxBotBinding.connection_id == ChannelConnection.id)
        .where(
            ChannelConnection.workspace_id == workspace,
            ChannelConnection.default_pipeline_id == deal.pipeline_id,
            ChannelConnection.kind == ChannelKind.max,
            ChannelConnection.status == ConnectionStatus.active,
            ChannelConnection.settings["max_mode"].as_string().in_(("sales", "mixed")),
            MaxBotBinding.workspace_id == workspace,
            MaxBotBinding.subscribed.is_(True),
            MaxBotBinding.username.is_not(None),
            sa.exists(
                sa.select(Stage.id).where(
                    Stage.id == deal.stage_id,
                    Stage.workspace_id == workspace,
                    Stage.stage_type == StageType.open,
                )
            ),
        )
        .order_by(ChannelConnection.name)
    )


@router.get("/channels")
async def invite_channels(
    deal_id: UUID,
    context: CurrentUser,
    db: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    deal = await ensure_deal_access(db, context, deal_id)
    rows = await db.execute(_channels(context.workspace_id, deal))
    return [{"id": cid, "name": name} for cid, name, _ in rows]


@router.post("")
async def create_invite(
    payload: InviteRequest,
    response: Response,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> InviteLink:
    deal = await ensure_deal_access(db, context, payload.deal_id, for_update=True)
    row = (
        await db.execute(
            _channels(context.workspace_id, deal).where(
                ChannelConnection.id == payload.connection_id
            )
        )
    ).first()
    if not row or not re.fullmatch(r"[a-zA-Z0-9_]{1,160}", row.username):
        raise HTTPException(404, "Канал MAX недоступен")
    token = secrets.token_urlsafe(32)
    expires = utcnow() + timedelta(hours=24)
    db.add(
        MaxInvite(
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=expires,
            connection_id=payload.connection_id,
            workspace_id=context.workspace_id,
            deal_id=deal.id,
            author_id=context.user_id,
        )
    )
    record_audit_event(
        db,
        workspace_id=context.workspace_id,
        entity_type="deal",
        entity_id=deal.id,
        event_type="max.invite.created",
        actor_id=context.user_id,
    )
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return InviteLink(url=f"https://{BOT_HOST}/{row.username}?start={token}", expires_at=expires)


async def accept_invite(
    db: AsyncSession,
    chat: Conversation,
    channel: ChannelConnection,
    update: NormalizedInboundMessage,
) -> bool:
    from app.integrations.topic_inbound import make_topic, remember

    token = update.metadata.get("payload")
    if (
        not isinstance(token, str)
        or not 1 <= len(token) <= 128
        or channel.settings.get("max_mode") not in ("sales", "mixed")
    ):
        return False
    invite = await db.scalar(
        sa.select(MaxInvite)
        .where(
            MaxInvite.token_hash == hashlib.sha256(token.encode()).hexdigest(),
            MaxInvite.workspace_id == chat.workspace_id,
            MaxInvite.connection_id == channel.id,
            MaxInvite.expires_at > utcnow(),
        )
        .with_for_update()
    )
    if invite is None:
        return False
    await db.delete(invite)
    deal = await db.scalar(
        sa.select(Deal)
        .join(Stage, Stage.id == Deal.stage_id)
        .join(Membership, Membership.workspace_id == Deal.workspace_id)
        .join(User, User.id == Membership.user_id)
        .where(
            Deal.workspace_id == chat.workspace_id,
            Deal.id == invite.deal_id,
            Deal.pipeline_id == channel.default_pipeline_id,
            Deal.deleted_at.is_(None),
            Stage.stage_type == StageType.open,
            User.id == invite.author_id,
            User.is_active.is_(True),
            sa.or_(Membership.role != Role.employee, Deal.assignee_id == invite.author_id),
        )
    )
    if not deal:
        return False
    # Only an existing, verified identity on this exact bot can select the sale.
    known = chat.contact_id and await db.scalar(
        sa.select(ExternalIdentity.id)
        .join(Contact, Contact.id == ExternalIdentity.contact_id)
        .join(DealContact, DealContact.contact_id == Contact.id)
        .where(
            ExternalIdentity.provider == "max",
            ExternalIdentity.workspace_id == chat.workspace_id,
            ExternalIdentity.channel_connection_id == channel.id,
            ExternalIdentity.external_user_id == update.sender_id,
            Contact.id == chat.contact_id,
            Contact.deleted_at.is_(None),
            Contact.workspace_id == chat.workspace_id,
            DealContact.workspace_id == chat.workspace_id,
            DealContact.deal_id == deal.id,
        )
    )
    topic = await db.scalar(
        sa.select(ConversationTopic)
        .where(
            ConversationTopic.workspace_id == chat.workspace_id,
            ConversationTopic.conversation_id == chat.id,
            ConversationTopic.archived.is_(False),
            ConversationTopic.kind == ("sale" if known else "review"),
            ConversationTopic.deal_id == (deal.id if known else None),
        )
        .with_for_update()
    )
    if not topic:
        topic = await make_topic(
            db,
            chat,
            "sale" if known else "review",
            deal_id=deal.id if known else None,
            assignee=None if known else invite.author_id,
            at=update.occurred_at,
        )
    if known:
        remember(chat, update.occurred_at, topic=topic)
    else:
        # A forwarded link should not disclose even whether a deal or a contact exists.
        # Leave customer matching to the assignee via the regular review flow.
        chat.participant = {**chat.participant, "manual_review": str(topic.id)}
    await bot_reply(db, topic, "Напишите ваш вопрос. Можно приложить голосовое сообщение или файл.")
    return True
