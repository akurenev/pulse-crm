from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from app.integrations.models import DaDataBulkItem, DaDataConnection


def test_dadata_migration_creates_workspace_key_and_bulk_snapshot_and_is_reversible() -> None:
    scripts = ScriptDirectory(str(Path(__file__).parents[1] / "alembic"))
    migration = scripts.get_revision("1a3e5b7c9d24")
    assert migration is not None and migration.down_revision == "7a2c9d4e1b63"
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE workspaces (id TEXT PRIMARY KEY)")
        connection.exec_driver_sql("CREATE TABLE import_jobs (id TEXT PRIMARY KEY)")
        connection.exec_driver_sql("CREATE TABLE companies (workspace_id TEXT, inn TEXT)")
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.module.upgrade()
        inspector = sa.inspect(connection)
        for model in (DaDataConnection, DaDataBulkItem):
            name = model.__tablename__
            columns = inspector.get_columns(name)
            assert {c["name"] for c in columns} == set(model.__table__.columns.keys())
            pk = inspector.get_pk_constraint(name)
            assert pk["constrained_columns"] == model.__table__.primary_key.columns.keys()
            [foreign] = inspector.get_foreign_keys(name)
            assert foreign["options"]["ondelete"] == "CASCADE"
        [index] = inspector.get_indexes("companies")
        assert index["name"] == "ix_companies_workspace_inn"
        assert index["column_names"] == ["workspace_id", "inn"]
        with Operations.context(context):
            migration.module.downgrade()
        assert sa.inspect(connection).get_table_names() == [
            "companies",
            "import_jobs",
            "workspaces",
        ]
        assert not sa.inspect(connection).get_indexes("companies")
