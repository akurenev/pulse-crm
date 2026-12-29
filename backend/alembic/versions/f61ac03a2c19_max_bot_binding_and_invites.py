"""Bind a MAX bot to one connection and store expiring invitation digests."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f61ac03a2c19"
down_revision: str | None = "e55a9c8071d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "max_bot_bindings",
        sa.Column(
            "connection_id",
            sa.Uuid(),
            sa.ForeignKey("channel_connections.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("bot_user_id", sa.String(64), nullable=False, unique=True),
        sa.Column("username", sa.String(160)),
        sa.Column("webhook_url", sa.String(512), nullable=False),
        sa.Column("subscribed", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_max_bot_bindings_workspace_id", "max_bot_bindings", ["workspace_id"])
    op.create_table(
        "max_invites",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column(
            "connection_id",
            sa.Uuid(),
            sa.ForeignKey("max_bot_bindings.connection_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "deal_id", sa.Uuid(), sa.ForeignKey("deals.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "author_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_max_invites_expires_at", "max_invites", ["expires_at"])


def downgrade() -> None:
    op.drop_table("max_invites")
    op.drop_table("max_bot_bindings")
