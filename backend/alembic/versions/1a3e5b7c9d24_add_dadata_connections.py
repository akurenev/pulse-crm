"""Store workspace DaData credentials and the companies selected for bulk lookup.

Revision ID: 1a3e5b7c9d24
Revises: 7a2c9d4e1b63
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "1a3e5b7c9d24"
down_revision: str | None = "7a2c9d4e1b63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dadata_connections",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("encrypted_api_key", sa.LargeBinary(), nullable=True),
        sa.Column("credentials_key_id", sa.String(100), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id"),
    )
    op.create_table(
        "dadata_bulk_items",
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("company_version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["import_jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("job_id", "company_id"),
    )
    op.create_index("ix_companies_workspace_inn", "companies", ["workspace_id", "inn"])


def downgrade() -> None:
    op.drop_index("ix_companies_workspace_inn", table_name="companies")
    op.drop_table("dadata_bulk_items")
    op.drop_table("dadata_connections")
