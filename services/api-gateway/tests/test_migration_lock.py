import importlib.util
import os
from pathlib import Path

import pytest
from sqlalchemy import text

_MIGRATION_LOCK_PATH = (
    Path(__file__).resolve().parent.parent / "migrations" / "migration_lock.py"
)

_spec = importlib.util.spec_from_file_location("migration_lock", _MIGRATION_LOCK_PATH)
migration_lock = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration_lock)

LOCK_SQL = f"SELECT pg_advisory_xact_lock({migration_lock.MIGRATION_LOCK_ID})"
TRY_LOCK_SQL = f"SELECT pg_try_advisory_xact_lock({migration_lock.MIGRATION_LOCK_ID})"


class _StubDialect:
    def __init__(self, name):
        self.name = name


class _StubConnection:
    def __init__(self, dialect_name):
        self.dialect = _StubDialect(dialect_name)
        self.executed = []

    def execute(self, statement):
        self.executed.append(str(statement))


class TestDialectGuard:
    def test_postgresql_connection_takes_the_lock_exactly_once(self):
        connection = _StubConnection("postgresql")

        migration_lock.acquire_migration_lock(connection)

        assert len(connection.executed) == 1
        assert "pg_advisory_xact_lock(738920001)" in connection.executed[0]

    @pytest.mark.parametrize("dialect_name", ["sqlite", "mysql"])
    def test_other_dialects_are_a_noop(self, dialect_name):
        connection = _StubConnection(dialect_name)

        migration_lock.acquire_migration_lock(connection)

        assert connection.executed == []


@pytest.mark.skipif(
    not os.environ.get("DATABASE_URL", "").startswith("postgresql"),
    reason="advisory-lock semantics require a real PostgreSQL database",
)
async def test_advisory_lock_blocks_concurrent_transaction_until_commit():
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(os.environ["DATABASE_URL"])
    try:
        async with engine.connect() as connection_a, engine.connect() as connection_b:
            transaction_a = await connection_a.begin()
            await connection_a.execute(text(LOCK_SQL))

            blocked = (
                await connection_b.execute(text(TRY_LOCK_SQL))
            ).scalar_one()
            assert blocked is False

            await transaction_a.commit()

            acquired = (
                await connection_b.execute(text(TRY_LOCK_SQL))
            ).scalar_one()
            assert acquired is True

            await connection_b.rollback()

            free_again = (
                await connection_a.execute(text(TRY_LOCK_SQL))
            ).scalar_one()
            assert free_again is True
    finally:
        await engine.dispose()
