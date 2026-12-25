"""Keep the original creation date separately from the local import date."""

import sqlalchemy as sa

from alembic import op

revision = "4d6a2bc1e98f"
down_revision = "3c507d9b1e46"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("deals", sa.Column("source_created_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("deals", "source_created_at")
