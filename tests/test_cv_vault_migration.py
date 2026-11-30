from pathlib import Path

from sqlalchemy import create_engine, inspect

from careerhunter.cv_vault import history, metadata


ROOT = Path(__file__).resolve().parents[1]


def test_history_migration_matches_orm_schema_and_is_idempotent():
    migration = ROOT / "migrations/20261128_cv_vault_history.sql"
    sql = migration.read_text(encoding="utf-8")

    # Exercise the same CREATE TABLE IF NOT EXISTS contract locally with SQLite,
    # translated only for its binary type; no live database is contacted.
    create_statement = next(
        statement.strip()
        for statement in sql.split(";")
        if "CREATE TABLE" in statement.upper()
    )
    sqlite_sql = create_statement.replace("public.", "").replace("bytea", "BLOB")
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(sqlite_sql)
            connection.exec_driver_sql(sqlite_sql)

        inspector = inspect(engine)
        assert inspector.has_table(history.name)
        columns = {column["name"]: column for column in inspector.get_columns(history.name)}
        assert set(columns) == {column.name for column in history.columns}
        assert all(not column["nullable"] for column in columns.values())
        primary_key = inspector.get_pk_constraint(history.name)["constrained_columns"]
        assert set(primary_key) == {"language", "integrity_mac"}
        assert "DROP TABLE" not in sql.upper()
        assert "careerhunter_cv_vault" not in sql
        assert metadata.tables[history.name] is history
    finally:
        engine.dispose()
