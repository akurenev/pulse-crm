from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory


def test_mail_preferences_migration_preserves_accounts_and_scopes_default() -> None:
    scripts = ScriptDirectory(str(Path(__file__).parents[1] / "alembic"))
    migration = scripts.get_revision("a42e573b19cf")
    assert migration is not None and migration.down_revision == "6f29cb7d4ea1"
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE mail_accounts (id INTEGER PRIMARY KEY, workspace_id INT, owner_id INT)"
        )
        connection.exec_driver_sql(
            "INSERT INTO mail_accounts VALUES (1, 1, 1), (2, 1, 1), (3, 1, 2), (4, 2, 1)"
        )
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.module.upgrade()
        defaults = connection.exec_driver_sql(
            "SELECT sort_order, is_default FROM mail_accounts"
        ).all()
        assert [tuple(row) for row in defaults] == [(None, False)] * 4
        connection.exec_driver_sql("UPDATE mail_accounts SET is_default = TRUE WHERE id != 2")
        with pytest.raises(sa.exc.IntegrityError):
            connection.exec_driver_sql("UPDATE mail_accounts SET is_default = TRUE WHERE id = 2")
        with Operations.context(context):
            migration.module.downgrade()
        assert connection.exec_driver_sql("SELECT count(*) FROM mail_accounts").scalar() == 4
        assert {c["name"] for c in sa.inspect(connection).get_columns("mail_accounts")} == {
            "id",
            "workspace_id",
            "owner_id",
        }
