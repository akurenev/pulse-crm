"""MAX bot ownership and short-lived links to the sales intake."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import UUID_TYPE


class MaxBotBinding(Base):
    __tablename__ = "max_bot_bindings"

    connection_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("channel_connections.id", ondelete="CASCADE"), primary_key=True
    )
    workspace_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    bot_user_id: Mapped[str] = mapped_column(sa.String(64), unique=True)
    username: Mapped[str | None] = mapped_column(sa.String(160))
    webhook_url: Mapped[str] = mapped_column(sa.String(512))
    subscribed: Mapped[bool] = mapped_column(default=False)


class MaxInvite(Base):
    __tablename__ = "max_invites"

    token_hash: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    connection_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("max_bot_bindings.connection_id", ondelete="CASCADE")
    )
    workspace_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    deal_id: Mapped[UUID] = mapped_column(UUID_TYPE, sa.ForeignKey("deals.id", ondelete="CASCADE"))
    author_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("users.id", ondelete="CASCADE")
    )
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), index=True)
