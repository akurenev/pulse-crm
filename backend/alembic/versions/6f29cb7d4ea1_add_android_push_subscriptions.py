"""Keep encrypted Android push registrations scoped to CRM sessions."""

import sqlalchemy as sa

from alembic import op

revision = "6f29cb7d4ea1"
down_revision = "4d6a2bc1e98f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "android_push_subscriptions",
        sa.Column(
            "session_id",
            sa.Uuid(),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("binding_hash", sa.String(64), nullable=False),
        sa.Column("encrypted_subscription", sa.LargeBinary(), nullable=False),
        sa.Column("encryption_key_id", sa.String(100), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("android_push_subscriptions")
