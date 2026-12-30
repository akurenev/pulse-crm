"""Private MAX attachments and their local speech recognition results."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import JSON_TYPE, UUID_TYPE, TimestampMixin, UUIDPrimaryKeyMixin


class MaxMedia(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "max_media"
    __table_args__ = (
        sa.Index("ix_max_media_message", "workspace_id", "message_id", "position"),
        sa.UniqueConstraint("event_id", "position", name="uq_max_media_event_position"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID_TYPE, sa.ForeignKey("messages.id", ondelete="CASCADE")
    )
    # Never copy the provider URL, token or webhook into media/job payloads.
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID_TYPE, sa.ForeignKey("inbound_events.id", ondelete="SET NULL")
    )
    position: Mapped[int] = mapped_column(default=0)
    kind: Mapped[str] = mapped_column(sa.String(24))
    filename: Mapped[str] = mapped_column(sa.String(240))
    content_type: Mapped[str | None] = mapped_column(sa.String(255))
    size_bytes: Mapped[int | None] = mapped_column(sa.BigInteger)
    object_key: Mapped[str | None] = mapped_column(sa.String(1024))
    sha256: Mapped[str | None] = mapped_column(sa.String(64))
    status: Mapped[str] = mapped_column(sa.String(24), default="pending")
    error: Mapped[str | None] = mapped_column(sa.String(255))
    duration_seconds: Mapped[float | None] = mapped_column()
    asr_status: Mapped[str] = mapped_column(sa.String(24), default="disabled")
    asr_error: Mapped[str | None] = mapped_column(sa.String(255))
    model_version: Mapped[str | None] = mapped_column(sa.String(100))
    transcript: Mapped[str | None] = mapped_column(sa.Text)
    words: Mapped[list[dict[str, Any]]] = mapped_column(JSON_TYPE, default=list)
    revisions: Mapped[list[dict[str, Any]]] = mapped_column(JSON_TYPE, default=list)
    corrected_text: Mapped[str | None] = mapped_column(sa.Text)
    corrected_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID_TYPE, sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    corrected_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    version: Mapped[int] = mapped_column(default=1)
