"""Keep mail subjects private by default on every push subscription."""

import sqlalchemy as sa

from alembic import op

revision = "c9b38d71e265"
down_revision = "a42e573b19cf"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("web_push_subscriptions", "android_push_subscriptions"):
        op.add_column(
            table,
            sa.Column("show_mail_subject", sa.Boolean(), server_default=sa.false(), nullable=False),
        )


def downgrade() -> None:
    for table in ("android_push_subscriptions", "web_push_subscriptions"):
        op.drop_column(table, "show_mail_subject")
