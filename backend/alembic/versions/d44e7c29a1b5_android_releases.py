"""Publish a single revocable Android build per workspace."""

import sqlalchemy as sa

from alembic import op

revision = "d44e7c29a1b5"
down_revision = "c9b38d71e265"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "android_releases",
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("signer_sha256", sa.String(64), nullable=False),
        sa.Column("version_code", sa.Integer(), nullable=False),
        sa.Column("version_name", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("download_token", sa.String(43), unique=True),
        sa.Column("apk", sa.LargeBinary()),
    )


def downgrade() -> None:
    op.drop_table("android_releases")
