"""Tests that user writes audit-log and that admins cannot lock themselves out.

Plan todo 12: the users API previously had no audit trail at all (the module
never imported ``log_audit`` — every create/update/delete raised NameError
after the commit) and nothing stopped an admin from deactivating, deleting
their own account or wiping out the last active superadmin.

SQLite foreign keys are enabled per connection so the ``ON DELETE SET NULL``
action on ``audit_logs.user_id`` actually fires in the delete test.
"""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from main import app
from shared.database import get_db
from shared.models import AuditLog, Base, User
from shared.security import get_password_hash

pytestmark = pytest.mark.asyncio

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(
    test_engine, class_=AsyncSession, expire_on_commit=False
)


@event.listens_for(test_engine.sync_engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
    """SQLite does not enforce foreign keys by default; enable per-connection so
    the ON DELETE SET NULL defined on audit_logs.user_id actually fires."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


async def override_get_db():
    async with TestSessionLocal() as session:
        yield session


@pytest_asyncio.fixture
async def client():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest_asyncio.fixture(autouse=True)
async def setup_database():
    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    if previous_override is None:
        app.dependency_overrides.pop(get_db, None)
    else:
        app.dependency_overrides[get_db] = previous_override


def _make_user(username: str, role: str) -> User:
    return User(
        username=username,
        email=f"{username}@example.com",
        password_hash=get_password_hash(f"{username}-pass"),
        auth_backend="local",
        role=role,
        is_active=True,
    )


@pytest_asyncio.fixture
async def admin_user():
    async with TestSessionLocal() as session:
        user = _make_user("usersadmin", "admin")
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


@pytest_asyncio.fixture
async def target_user():
    async with TestSessionLocal() as session:
        user = _make_user("targetuser", "user")
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


@pytest_asyncio.fixture
async def superadmin_user():
    async with TestSessionLocal() as session:
        user = _make_user("onlysuper", "superadmin")
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


async def _login(client: AsyncClient) -> str:
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": "usersadmin", "password": "usersadmin-pass"},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


async def _auth_headers(client: AsyncClient) -> dict:
    token = await _login(client)
    return {"Authorization": f"Bearer {token}"}


async def _audit_rows(resource_type: str) -> list[AuditLog]:
    async with TestSessionLocal() as session:
        result = await session.execute(
            select(AuditLog).where(AuditLog.resource_type == resource_type)
        )
        return list(result.scalars().all())


class TestUserWriteAudit:
    async def test_create_returns_201_and_audits_by_admin(
        self, client: AsyncClient, admin_user
    ):
        headers = await _auth_headers(client)
        response = await client.post(
            "/api/v1/users",
            headers=headers,
            json={
                "username": "newmember",
                "email": "newmember@example.com",
                "password": "newmemberpassword",
                "role": "user",
            },
        )

        assert response.status_code == 201
        created_id = response.json()["id"]

        rows = await _audit_rows("user")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "create"
        assert row.user_id == admin_user.id
        assert row.resource_id == str(created_id)
        assert row.new_value == {"username": "newmember", "role": "user"}
        assert "password" not in row.new_value

    async def test_update_returns_200_and_audits_target_id(
        self, client: AsyncClient, admin_user, target_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{target_user.id}",
            headers=headers,
            json={"role": "readonly"},
        )

        assert response.status_code == 200

        rows = await _audit_rows("user")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "update"
        assert row.user_id == admin_user.id
        assert row.resource_id == str(target_user.id)
        assert row.old_value == {"role": "user"}
        assert row.new_value == {"role": "readonly"}


class TestSelfLockoutGuards:
    async def test_cannot_deactivate_self(
        self, client: AsyncClient, admin_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{admin_user.id}",
            headers=headers,
            json={"is_active": False},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "You cannot deactivate your own account"

    async def test_cannot_delete_self(self, client: AsyncClient, admin_user):
        headers = await _auth_headers(client)
        response = await client.delete(
            f"/api/v1/users/{admin_user.id}",
            headers=headers,
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "You cannot delete your own account"

    async def test_explicit_null_is_active_rejected_for_self(
        self, client: AsyncClient, admin_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{admin_user.id}",
            headers=headers,
            json={"is_active": None},
        )

        assert response.status_code == 422

        async with TestSessionLocal() as session:
            current = await session.get(User, admin_user.id)
        assert current is not None
        assert current.is_active is True
        assert await _audit_rows("user") == []


class TestLastSuperadminGuards:
    async def test_cannot_demote_only_active_superadmin(
        self, client: AsyncClient, admin_user, superadmin_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{superadmin_user.id}",
            headers=headers,
            json={"role": "admin"},
        )

        assert response.status_code == 400
        assert (
            response.json()["detail"]
            == "Cannot deactivate or demote the last active superadmin"
        )

    async def test_cannot_deactivate_only_active_superadmin(
        self, client: AsyncClient, admin_user, superadmin_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{superadmin_user.id}",
            headers=headers,
            json={"is_active": False},
        )

        assert response.status_code == 400
        assert (
            response.json()["detail"]
            == "Cannot deactivate or demote the last active superadmin"
        )

    async def test_second_active_superadmin_can_be_demoted(
        self, client: AsyncClient, admin_user, superadmin_user
    ):
        async with TestSessionLocal() as session:
            session.add(_make_user("secondsuper", "superadmin"))
            await session.commit()

        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{superadmin_user.id}",
            headers=headers,
            json={"role": "admin"},
        )

        assert response.status_code == 200
        assert response.json()["role"] == "admin"

        rows = await _audit_rows("user")
        assert len(rows) == 1
        assert rows[0].action == "update"
        assert rows[0].resource_id == str(superadmin_user.id)
        assert rows[0].old_value == {"role": "superadmin"}
        assert rows[0].new_value == {"role": "admin"}

    async def test_explicit_null_role_rejected_for_last_active_superadmin(
        self, client: AsyncClient, admin_user, superadmin_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{superadmin_user.id}",
            headers=headers,
            json={"role": None},
        )

        assert response.status_code == 422

        async with TestSessionLocal() as session:
            current = await session.get(User, superadmin_user.id)
        assert current is not None
        assert current.role == "superadmin"
        assert await _audit_rows("user") == []

        login = await client.post(
            "/api/v1/auth/login",
            json={"username": "onlysuper", "password": "onlysuper-pass"},
        )
        assert login.status_code == 200

    async def test_partial_email_update_returns_200_and_audits(
        self, client: AsyncClient, admin_user, target_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{target_user.id}",
            headers=headers,
            json={"email": "target.updated@example.com"},
        )

        assert response.status_code == 200
        assert response.json()["email"] == "target.updated@example.com"

        rows = await _audit_rows("user")
        assert len(rows) == 1
        assert rows[0].action == "update"
        assert rows[0].user_id == admin_user.id
        assert rows[0].resource_id == str(target_user.id)

    async def test_explicit_null_instances_rejected_and_user_list_still_works(
        self, client: AsyncClient, admin_user, target_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{target_user.id}",
            headers=headers,
            json={"instances": None},
        )

        assert response.status_code == 422

        async with TestSessionLocal() as session:
            current = await session.get(User, target_user.id)
        assert current is not None
        assert current.instances == []
        assert await _audit_rows("user") == []

        listing = await client.get("/api/v1/users", headers=headers)
        assert listing.status_code == 200

    async def test_explicit_null_email_rejected(
        self, client: AsyncClient, admin_user, target_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{target_user.id}",
            headers=headers,
            json={"email": None},
        )

        assert response.status_code == 422

        async with TestSessionLocal() as session:
            current = await session.get(User, target_user.id)
        assert current is not None
        assert current.email == "targetuser@example.com"
        assert await _audit_rows("user") == []

    async def test_partial_update_omitting_rejected_fields_still_applies(
        self, client: AsyncClient, admin_user, target_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{target_user.id}",
            headers=headers,
            json={"role": "readonly"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["role"] == "readonly"
        assert body["email"] == "targetuser@example.com"
        assert body["instances"] == []

    async def test_explicit_null_preferences_rejected_and_user_list_still_works(
        self, client: AsyncClient, admin_user, target_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{target_user.id}",
            headers=headers,
            json={"preferences": None},
        )

        assert response.status_code == 422

        async with TestSessionLocal() as session:
            current = await session.get(User, target_user.id)
        assert current is not None
        assert current.preferences == {}
        assert await _audit_rows("user") == []

        listing = await client.get("/api/v1/users", headers=headers)
        assert listing.status_code == 200

    async def test_preferences_dict_update_persists(
        self, client: AsyncClient, admin_user, target_user
    ):
        headers = await _auth_headers(client)
        response = await client.patch(
            f"/api/v1/users/{target_user.id}",
            headers=headers,
            json={"preferences": {"theme": "dark"}},
        )

        assert response.status_code == 200
        assert response.json()["preferences"] == {"theme": "dark"}

        async with TestSessionLocal() as session:
            current = await session.get(User, target_user.id)
        assert current is not None
        assert current.preferences == {"theme": "dark"}

    async def test_cannot_delete_last_active_superadmin(
        self, client: AsyncClient, admin_user, superadmin_user
    ):
        headers = await _auth_headers(client)
        response = await client.delete(
            f"/api/v1/users/{superadmin_user.id}",
            headers=headers,
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "Cannot delete the last active superadmin"


class TestDeleteKeepsAuditRows:
    async def test_delete_returns_204_audits_and_orphans_earlier_rows(
        self, client: AsyncClient, admin_user, target_user
    ):
        async with TestSessionLocal() as session:
            session.add(
                AuditLog(
                    user_id=target_user.id,
                    action="create",
                    resource_type="user",
                    resource_id=str(target_user.id),
                )
            )
            await session.commit()

        headers = await _auth_headers(client)
        response = await client.delete(
            f"/api/v1/users/{target_user.id}",
            headers=headers,
        )

        assert response.status_code == 204

        async with TestSessionLocal() as session:
            gone = await session.execute(
                select(User).where(User.id == target_user.id)
            )
            assert gone.scalar_one_or_none() is None
            result = await session.execute(
                select(AuditLog).where(AuditLog.resource_type == "user")
            )
            rows = list(result.scalars().all())

        assert len(rows) == 2

        delete_row = next(r for r in rows if r.action == "delete")
        assert delete_row.user_id == admin_user.id
        assert delete_row.resource_id == str(target_user.id)
        assert delete_row.old_value == {
            "username": "targetuser",
            "email": "targetuser@example.com",
            "role": "user",
        }

        earlier_row = next(r for r in rows if r.action == "create")
        assert earlier_row.resource_id == str(target_user.id)
        assert earlier_row.user_id is None
