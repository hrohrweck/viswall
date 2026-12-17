"""Advisory lock that serializes concurrent Alembic migration runners.

Several runners can execute ``alembic upgrade head`` against the same
database at the same time: the two gunicorn workers during an in-process
upgrade, scaled-out API gateway containers sharing one PostgreSQL, and
manual CLI runs.  ``MIGRATION_LOCK_ID`` (738920001) is taken as a
PostgreSQL *transaction-level* advisory lock (``pg_advisory_xact_lock``),
so concurrent runners queue on it and the lock is released automatically
when the migration transaction commits or rolls back.

This module is side-effect free so tests can import it by path.
"""

from sqlalchemy import text

MIGRATION_LOCK_ID = 738920001


def acquire_migration_lock(connection) -> None:
    """Take the migration advisory lock on PostgreSQL; no-op on other dialects.

    Executes ``SELECT pg_advisory_xact_lock(738920001)`` as the first
    statement inside Alembic's migration transaction.  The repository's
    revision chain is PostgreSQL-only, so on SQLite and every other dialect
    the call returns without touching the connection.
    """
    if connection.dialect.name == "postgresql":
        connection.execute(text(f"SELECT pg_advisory_xact_lock({MIGRATION_LOCK_ID})"))
