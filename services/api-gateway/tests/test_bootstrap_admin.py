"""Tests for the first-superadmin bootstrap (plan todo 11).

bootstrap_first_admin runs at API startup: with ADMIN_USERNAME and
ADMIN_PASSWORD set and an empty users table it creates one superadmin with
a hashed password and an audit row. Every other combination logs and skips.
The insert-race case is exercised by monkeypatching the count helper to 0
while the winning row is already present, so no clocks or sleeps are needed.
"""

import logging

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import bootstrap
from shared.models import AuditLog, Base, User
from shared.security import verify_password

pytestmark = pytest.mark.asyncio

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(
    test_engine, class_=AsyncSession, expire_on_commit=False
)


@pytest_asyncio.fixture(autouse=True)
async def setup_database():
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


async def _all_users() -> list[User]:
    async with TestSessionLocal() as session:
        result = await session.execute(select(User).order_by(User.id))
        return list(result.scalars().all())


async def _all_audit_rows() -> list[AuditLog]:
    async with TestSessionLocal() as session:
        result = await session.execute(select(AuditLog).order_by(AuditLog.id))
        return list(result.scalars().all())


class TestBootstrapFirstAdmin:
    async def test_creates_superadmin_and_audit_row(self):
        env = {
            "ADMIN_USERNAME": "rootadmin",
            "ADMIN_PASSWORD": "supersecret-pass-1",
            "ADMIN_EMAIL": "root@viswall.test",
        }
        async with TestSessionLocal() as db:
            user_id = await bootstrap.bootstrap_first_admin(db, env=env)

        assert user_id is not None
        users = await _all_users()
        assert len(users) == 1
        user = users[0]
        assert user.id == user_id
        assert user.username == "rootadmin"
        assert user.email == "root@viswall.test"
        assert user.role == "superadmin"
        assert user.auth_backend == "local"
        assert user.is_active is True
        assert user.password_hash
        assert user.password_hash != "supersecret-pass-1"
        assert verify_password("supersecret-pass-1", user.password_hash)

        audit_rows = await _all_audit_rows()
        assert len(audit_rows) == 1
        row = audit_rows[0]
        assert row.user_id == user_id
        assert row.action == "create"
        assert row.resource_type == "user"
        assert row.resource_id == str(user_id)
        assert row.new_value == {
            "username": "rootadmin",
            "role": "superadmin",
            "via": "bootstrap",
        }

    async def test_skips_when_users_already_exist(self):
        async with TestSessionLocal() as session:
            session.add(
                User(
                    username="existing",
                    email="existing@viswall.test",
                    auth_backend="local",
                    role="user",
                    is_active=True,
                )
            )
            await session.commit()

        env = {
            "ADMIN_USERNAME": "lateadmin",
            "ADMIN_PASSWORD": "another-secret-pass",
        }
        async with TestSessionLocal() as db:
            result = await bootstrap.bootstrap_first_admin(db, env=env)

        assert result is None
        users = await _all_users()
        assert len(users) == 1
        assert users[0].username == "existing"
        assert await _all_audit_rows() == []

    async def test_warns_when_only_admin_username_is_set(self, caplog):
        caplog.set_level(logging.INFO, logger="bootstrap")

        async with TestSessionLocal() as db:
            result = await bootstrap.bootstrap_first_admin(
                db, env={"ADMIN_USERNAME": "halfadmin"}
            )

        assert result is None
        assert await _all_users() == []
        assert await _all_audit_rows() == []
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any(
            "ADMIN_USERNAME and ADMIN_PASSWORD must both be set" in m for m in warnings
        )

    async def test_loses_insert_race_returns_none_without_raising(
        self, monkeypatch, caplog
    ):
        caplog.set_level(logging.INFO, logger="bootstrap")
        async with TestSessionLocal() as session:
            session.add(
                User(
                    username="racer",
                    email="racer@viswall.test",
                    auth_backend="local",
                    role="superadmin",
                    is_active=True,
                )
            )
            await session.commit()

        async def fake_count(db):
            return 0

        monkeypatch.setattr(bootstrap, "_user_count", fake_count)

        env = {"ADMIN_USERNAME": "racer", "ADMIN_PASSWORD": "race-secret-pass-9"}
        async with TestSessionLocal() as db:
            result = await bootstrap.bootstrap_first_admin(db, env=env)

        assert result is None
        users = await _all_users()
        assert len(users) == 1
        assert users[0].username == "racer"
        info_messages = [
            r.getMessage() for r in caplog.records if r.levelno == logging.INFO
        ]
        assert any("created concurrently" in m for m in info_messages)

    async def test_rejects_two_character_username_with_validation_warning(self, caplog):
        async with TestSessionLocal() as db:
            result = await bootstrap.bootstrap_first_admin(
                db,
                env={
                    "ADMIN_USERNAME": "ab",
                    "ADMIN_PASSWORD": "valid-password-123",
                },
            )

        assert result is None
        assert await _all_users() == []
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert len(warnings) == 1
        assert "ADMIN_" in warnings[0]
        assert "username" in warnings[0]

    async def test_validation_failure_does_not_log_password(self, caplog):
        caplog.set_level(logging.WARNING, logger="bootstrap")
        secret = "shortpw"
        async with TestSessionLocal() as db:
            result = await bootstrap.bootstrap_first_admin(
                db,
                env={
                    "ADMIN_USERNAME": "rootadmin",
                    "ADMIN_PASSWORD": secret,
                },
            )

        assert result is None
        assert await _all_users() == []
        warnings = [
            r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING
        ]
        assert len(warnings) == 1
        assert "ADMIN_" in warnings[0]
        assert "password" in warnings[0]
        assert secret not in caplog.text
