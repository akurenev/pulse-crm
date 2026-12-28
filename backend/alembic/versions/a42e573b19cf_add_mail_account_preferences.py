"""Allow a personal mailbox order and one default per owner and workspace."""

import sqlalchemy as sa

from alembic import op

revision = "a42e573b19cf"
down_revision = "6f29cb7d4ea1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mail_accounts", sa.Column("sort_order", sa.Integer(), nullable=True))
    op.add_column(
        "mail_accounts",
        sa.Column("is_default", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_index(
        "uq_mail_accounts_default",
        "mail_accounts",
        ["workspace_id", "owner_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
        sqlite_where=sa.text("is_default"),
    )


def downgrade() -> None:
    op.drop_index("uq_mail_accounts_default", table_name="mail_accounts")
    op.drop_column("mail_accounts", "is_default")
    op.drop_column("mail_accounts", "sort_order")
