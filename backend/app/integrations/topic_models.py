"""MAX transport chats can carry many independent sales and support topics."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import JSON_TYPE, UUID_TYPE, TimestampMixin, UUIDPrimaryKeyMixin, utcnow


class Scoped(UUIDPrimaryKeyMixin, TimestampMixin):
    workspace_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("workspaces.id", ondelete="CASCADE")
    )


class ConversationTopic(Scoped, Base):
    __tablename__ = "conversation_topics"
    __table_args__ = (
        sa.UniqueConstraint("workspace_id", "conversation_id", "id", name="uq_topic_scope"),
        sa.CheckConstraint(
            "(kind = 'sale' AND deal_id IS NOT NULL) OR "
            "(kind IN ('review','support','menu') AND deal_id IS NULL)",
            name="target",
        ),
        sa.Index("ix_topics_chat_kind", "conversation_id", "kind"),
        sa.Index("ix_topics_workspace_last", "workspace_id", "last_message_at", "id"),
        sa.Index("ix_topics_deal", "deal_id"),
    )
    conversation_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("conversations.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(sa.String(12))
    deal_id: Mapped[UUID | None] = mapped_column(UUID_TYPE, sa.ForeignKey("deals.id"))
    assignee_id: Mapped[UUID | None] = mapped_column(UUID_TYPE, sa.ForeignKey("users.id"))
    version: Mapped[int] = mapped_column(default=1)
    last_message_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)
    transfer_count: Mapped[int] = mapped_column(default=0)
    previous_activity_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    archived: Mapped[bool] = mapped_column(default=False)


class TopicRead(Scoped, Base):
    __tablename__ = "topic_reads"
    __table_args__ = (sa.UniqueConstraint("topic_id", "user_id"),)
    topic_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("conversation_topics.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(UUID_TYPE, sa.ForeignKey("users.id", ondelete="CASCADE"))
    read_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class SupportQueue(Scoped, Base):
    __tablename__ = "support_queues"
    __table_args__ = (sa.UniqueConstraint("workspace_id", "name"),)
    name: Mapped[str] = mapped_column(sa.String(120))
    version: Mapped[int] = mapped_column(default=1)
    sla_minutes: Mapped[dict[str, int]] = mapped_column(JSON_TYPE)
    close_hours: Mapped[int] = mapped_column(default=48)


class QueueMember(Scoped, Base):
    __tablename__ = "support_queue_members"
    __table_args__ = (
        sa.UniqueConstraint("queue_id", "user_id"),
        sa.Index("ix_support_user", "workspace_id", "user_id"),
        sa.CheckConstraint("role IN ('dispatcher','agent','duty')", name="role"),
    )
    queue_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("support_queues.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID] = mapped_column(UUID_TYPE, sa.ForeignKey("users.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(sa.String(12))


class SupportTicket(Scoped, Base):
    __tablename__ = "support_tickets"
    __table_args__ = (
        sa.UniqueConstraint("workspace_id", "number"),
        sa.CheckConstraint(
            "status IN ('new','in_progress','waiting','resolved','closed')", name="state"
        ),
        sa.Index("ix_support_due", "queue_id", "status", "first_response_due_at"),
        sa.Index("ix_support_agent", "workspace_id", "assignee_id", "updated_at"),
        sa.Index("ix_support_deal", "deal_id"),
    )
    topic_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("conversation_topics.id", ondelete="CASCADE"), unique=True
    )
    queue_id: Mapped[UUID] = mapped_column(UUID_TYPE, sa.ForeignKey("support_queues.id"))
    number: Mapped[int]
    title: Mapped[str] = mapped_column(sa.String(240))
    status: Mapped[str] = mapped_column(sa.String(20), default="new")
    priority: Mapped[str] = mapped_column(sa.String(12), default="normal")
    version: Mapped[int] = mapped_column(default=1)
    assignee_id: Mapped[UUID | None] = mapped_column(UUID_TYPE, sa.ForeignKey("users.id"))
    deal_id: Mapped[UUID | None] = mapped_column(
        UUID_TYPE, sa.ForeignKey("deals.id", ondelete="SET NULL")
    )
    previous_ticket_id: Mapped[UUID | None] = mapped_column(
        UUID_TYPE, sa.ForeignKey("support_tickets.id")
    )
    opened_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    first_response_due_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    first_response_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    overdue_notified_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    close_after: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    result: Mapped[str | None] = mapped_column(sa.String(500))


class TicketNote(Scoped, Base):
    __tablename__ = "support_notes"
    ticket_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("support_tickets.id", ondelete="CASCADE"), index=True
    )
    author_id: Mapped[UUID] = mapped_column(UUID_TYPE, sa.ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(sa.Text)


class MaxAction(Scoped, Base):
    """Server-side, expiring choices. Only an opaque nonce goes to MAX."""

    __tablename__ = "max_actions"
    conversation_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(sa.String(64), unique=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE)
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), index=True)


class MaxRevision(Scoped, Base):
    """Tombstones must survive a late create even when it has no local message yet."""

    __tablename__ = "max_revisions"
    __table_args__ = (sa.UniqueConstraint("connection_id", "mid"),)
    connection_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("channel_connections.id", ondelete="CASCADE")
    )
    mid: Mapped[str] = mapped_column(sa.String(512))
    removed: Mapped[bool] = mapped_column(default=False)
    occurred_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class MaxQuickReplies(Base):
    """A workspace's small, ordered list is edited as one versioned resource."""

    __tablename__ = "max_quick_replies"

    workspace_id: Mapped[UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int]
    items: Mapped[list[dict[str, str]]] = mapped_column(JSON_TYPE)
