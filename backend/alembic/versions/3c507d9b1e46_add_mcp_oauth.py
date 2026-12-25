"""Add owner-approved record access and OAuth clients, grants and refresh tokens."""

import sqlalchemy as sa

from alembic import op

revision = "3c507d9b1e46"
down_revision = "2b4f6c8a0d35"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mcp_grants",
        sa.Column("records_read", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "mcp_oauth_clients",
        sa.Column("id", sa.String(43), primary_key=True),
        sa.Column("issuer", sa.String(255), nullable=False),
        sa.Column("redirect_uri", sa.String(1024), nullable=False),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("auth_method", sa.String(32), nullable=False),
        sa.Column("secret_hash", sa.String(64), nullable=True),
        sa.Column("allow_refresh", sa.Boolean(), nullable=False),
        sa.Column("authorized", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_mcp_oauth_clients_created_at", "mcp_oauth_clients", ["created_at"])
    op.create_table(
        "mcp_oauth_grants",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("membership_id", sa.Uuid(), nullable=True),
        sa.Column("client_id", sa.String(43), nullable=False),
        sa.Column("resource", sa.String(320), nullable=False),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("flow_hash", sa.String(64), nullable=True, unique=True),
        sa.Column("state", sa.String(2048), nullable=True),
        sa.Column("challenge", sa.String(43), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=True, unique=True),
        sa.Column("access_hash", sa.String(64), nullable=True, unique=True),
        sa.Column("access_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["membership_id"], ["memberships.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["client_id"], ["mcp_oauth_clients.id"], ondelete="CASCADE"),
    )
    for column in ("membership_id", "client_id", "expires_at"):
        op.create_index(f"ix_mcp_oauth_grants_{column}", "mcp_oauth_grants", [column])
    op.create_table(
        "mcp_oauth_refresh",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("grant_id", sa.Uuid(), nullable=False),
        sa.Column("used", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.ForeignKeyConstraint(["grant_id"], ["mcp_oauth_grants.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_mcp_oauth_refresh_grant_id", "mcp_oauth_refresh", ["grant_id"])


def downgrade() -> None:
    op.drop_table("mcp_oauth_refresh")
    op.drop_table("mcp_oauth_grants")
    op.drop_table("mcp_oauth_clients")
    op.drop_column("mcp_grants", "records_read")
