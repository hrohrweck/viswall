"""Tests for instance deletion guardrails and atomic audit.

Plan todo 13: deleting an instance that still has dependent rows must be
refused with a 409 listing per-table counts, and a successful delete must
persist the instance row and its audit entry in one transaction. The audit
FK is ON DELETE SET NULL, so earlier audit rows referencing the instance
survive the delete with instance_id NULLed; metric_snapshots cascade away.

SQLite runs with PRAGMA foreign_keys=ON (connect listener), so the SET NULL
and CASCADE actions actually fire in this harness.
"""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from main import app
from shared.database import get_db
from shared.models import (
    AuditLog,
    Base,
    DNSServer,
    FirewallRule,
    Instance,
    MailDomain,
    MetricSnapshot,
    User,
)
from shared.security import get_password_hash

pytestmark = pytest.mark.asyncio

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(
    test_engine, class_=AsyncSession, expire_on_commit=False
)

TEST_INSTANCE_KEY = "vw-inst-del-" + uuid.uuid4().hex


@event.listens_for(test_engine.sync_engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
    """SQLite does not enforce foreign keys by default; enable per-connection
    so the ON DELETE SET NULL / CASCADE defined on the models actually fire."""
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


@pytest_asyncio.fixture
async def admin_user():
    async with TestSessionLocal() as session:
        user = User(
            username="instadmin",
            email="instadmin@example.com",
            password_hash=get_password_hash("instadminpass"),
            auth_backend="local",
            role="admin",
            is_active=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


@pytest_asyncio.fixture
async def instance(admin_user):
    async with TestSessionLocal() as session:
        item = Instance(
            name="delete-me-instance",
            hostname="del.example.local",
            api_endpoint="https://del.example.local/api/v1",
            api_key=TEST_INSTANCE_KEY,
            status="inactive",
            capabilities=["firewall"],
        )
        session.add(item)
        await session.flush()
        # Instance-scoped writes require the caller to hold the instance.
        admin = await session.scalar(select(User).where(User.id == admin_user.id))
        admin.instances = [item.id]
        await session.commit()
        await session.refresh(item)
        yield item


async def _login(client: AsyncClient) -> str:
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": "instadmin", "password": "instadminpass"},
    )
    assert response.status_code == 200
    return response.json()["access_token"]

async def _audit_rows(resource_type: str) -> list[AuditLog]:
    async with TestSessionLocal() as session:
        result = await session.execute(
            select(AuditLog)
            .where(AuditLog.resource_type == resource_type)
            .order_by(AuditLog.id)
        )
        return list(result.scalars().all())


async def _table_count(table_name: str) -> int:
    async with TestSessionLocal() as session:
        table = Base.metadata.tables[table_name]
        return await session.scalar(select(func.count()).select_from(table))


class TestInstanceDeleteHappyPath:
    async def test_delete_without_dependents_returns_204_and_audits(
        self, client: AsyncClient, instance, admin_user
    ):
        token = await _login(client)
        response = await client.delete(
            f"/api/v1/instances/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 204

        async with TestSessionLocal() as session:
            assert await session.get(Instance, instance.id) is None

        rows = await _audit_rows("instance")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "delete"
        assert row.resource_id == str(instance.id)
        assert row.instance_id is None
        assert row.user_id == admin_user.id
        assert row.old_value["name"] == "delete-me-instance"
        assert row.old_value["hostname"] == "del.example.local"
        assert "api_key" not in row.old_value

    async def test_delete_with_earlier_audit_rows_keeps_them_with_null_instance_id(
        self, client: AsyncClient, admin_user
    ):
        # Create through the API so the create_audit row carries instance_id.
        token = await _login(client)
        headers = {"Authorization": f"Bearer {token}"}
        created = await client.post(
            "/api/v1/instances",
            json={
                "name": "audited-instance",
                "hostname": "audit.example.local",
                "capabilities": ["firewall"],
            },
            headers=headers,
        )
        assert created.status_code == 201
        created_id = created.json()["id"]

        # Instance-scoped writes require the caller to hold the instance.
        async with TestSessionLocal() as session:
            admin = (
                await session.execute(select(User).where(User.id == admin_user.id))
            ).scalar_one()
            admin.instances = list(admin.instances or []) + [created_id]
            await session.commit()

        rows = await _audit_rows("instance")
        assert len(rows) == 1
        assert rows[0].action == "create"
        assert rows[0].instance_id == created_id

        response = await client.delete(
            f"/api/v1/instances/{created_id}", headers=headers
        )
        assert response.status_code == 204

        rows = await _audit_rows("instance")
        assert len(rows) == 2
        actions = {row.action: row for row in rows}
        assert set(actions) == {"create", "delete"}
        for row in rows:
            assert row.instance_id is None
        assert actions["delete"].old_value["name"] == "audited-instance"

    async def test_delete_cascades_metric_snapshots(
        self, client: AsyncClient, instance, admin_user
    ):
        async with TestSessionLocal() as session:
            session.add(MetricSnapshot(instance_id=instance.id, cpu_percent=42.5))
            await session.commit()

        token = await _login(client)
        response = await client.delete(
            f"/api/v1/instances/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 204
        assert await _table_count("metric_snapshots") == 0


class TestInstanceDeleteBlocked:
    async def test_delete_with_firewall_rule_returns_409_with_dependents(
        self, client: AsyncClient, instance, admin_user
    ):
        async with TestSessionLocal() as session:
            session.add(FirewallRule(instance_id=instance.id, name="allow-web"))
            await session.commit()

        token = await _login(client)
        response = await client.delete(
            f"/api/v1/instances/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 409
        body = response.json()["detail"]
        assert body["message"] == (
            "Instance still has dependent objects. Delete or move them first."
        )
        assert body["dependents"] == {"firewall_rules": 1}

        async with TestSessionLocal() as session:
            assert await session.get(Instance, instance.id) is not None
        assert await _table_count("firewall_rules") == 1

    async def test_delete_with_mail_domain_and_dns_server_lists_both(
        self, client: AsyncClient, instance, admin_user
    ):
        async with TestSessionLocal() as session:
            session.add(MailDomain(instance_id=instance.id, domain="example.test"))
            session.add(DNSServer(instance_id=instance.id, name="bind-primary"))
            await session.commit()

        token = await _login(client)
        response = await client.delete(
            f"/api/v1/instances/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 409
        assert response.json()["detail"]["dependents"] == {
            "dns_servers": 1,
            "mail_domains": 1,
        }

    async def test_delete_unknown_instance_returns_404(
        self, client: AsyncClient, admin_user
    ):
        token = await _login(client)
        response = await client.delete(
            "/api/v1/instances/999999",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 404
        assert await _audit_rows("instance") == []
