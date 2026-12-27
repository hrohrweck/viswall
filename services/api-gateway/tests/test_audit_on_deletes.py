"""Tests that VPN client and mail user deletes write audit rows.

Plan todo 6: both delete endpoints previously dropped their object without
any audit trail. The audit row is written in the same transaction as the
delete (``log_audit`` commits), so it can neither block the delete nor go
missing.

Foreign-key ON DELETE behaviour is deliberately NOT asserted here: SQLite
in this harness does not enforce FKs, and the constraint actions are proven
on a real Postgres scratch database (plan todo 5).
"""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from main import app
from shared.database import get_db
from shared.models import (
    AuditLog,
    Base,
    Instance,
    MailDomain,
    MailUser,
    User,
    VPNClient,
    VPNServer,
)
from shared.security import get_password_hash

pytestmark = pytest.mark.asyncio

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(
    test_engine, class_=AsyncSession, expire_on_commit=False
)

TEST_INSTANCE_KEY = "vw-audit-del-" + uuid.uuid4().hex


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
async def instance(admin_user):
    async with TestSessionLocal() as session:
        item = Instance(
            name="audit-delete-instance",
            hostname="audit0.example.local",
            api_endpoint="http://fallback-agent:9000",
            api_key=TEST_INSTANCE_KEY,
            status="active",
            capabilities=["vpn", "mail"],
        )
        session.add(item)
        await session.flush()
        # Instance-scoped writes require the caller to hold the instance.
        admin = await session.scalar(select(User).where(User.id == admin_user.id))
        admin.instances = [item.id]
        await session.commit()
        await session.refresh(item)
        yield item


@pytest_asyncio.fixture
async def admin_user():
    async with TestSessionLocal() as session:
        user = User(
            username="auditadmin",
            email="auditadmin@example.com",
            password_hash=get_password_hash("auditadminpass"),
            auth_backend="local",
            role="admin",
            is_active=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


async def _login(client: AsyncClient) -> str:
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": "auditadmin", "password": "auditadminpass"},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


async def _audit_rows(resource_type: str) -> list[AuditLog]:
    async with TestSessionLocal() as session:
        result = await session.execute(
            select(AuditLog).where(AuditLog.resource_type == resource_type)
        )
        return list(result.scalars().all())


class TestVPNClientDeleteAudit:
    async def test_delete_client_returns_204_and_audits(
        self, client: AsyncClient, instance, admin_user
    ):
        async with TestSessionLocal() as session:
            server = VPNServer(
                instance_id=instance.id, name="wg0", protocol="wireguard"
            )
            session.add(server)
            await session.commit()
            await session.refresh(server)
            vpn_client = VPNClient(server_id=server.id, name="road-warrior-alice")
            session.add(vpn_client)
            await session.commit()
            await session.refresh(vpn_client)
            client_id = vpn_client.id

        token = await _login(client)
        response = await client.delete(
            f"/api/v1/vpn/clients/{client_id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 204

        rows = await _audit_rows("vpn_client")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "delete"
        assert row.resource_id == str(client_id)
        assert row.instance_id == instance.id
        assert row.user_id == admin_user.id
        assert row.old_value == {"name": "road-warrior-alice"}

    async def test_delete_unknown_client_returns_404_without_audit(
        self, client: AsyncClient, instance, admin_user
    ):
        token = await _login(client)
        response = await client.delete(
            "/api/v1/vpn/clients/999999",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 404
        assert await _audit_rows("vpn_client") == []


class TestMailUserDeleteAudit:
    async def test_delete_mail_user_returns_204_and_audits(
        self, client: AsyncClient, instance, admin_user
    ):
        async with TestSessionLocal() as session:
            domain = MailDomain(instance_id=instance.id, domain="example.test")
            session.add(domain)
            await session.commit()
            await session.refresh(domain)
            mail_user = MailUser(domain_id=domain.id, username="alice")
            session.add(mail_user)
            await session.commit()
            await session.refresh(mail_user)
            mail_user_id = mail_user.id

        token = await _login(client)
        response = await client.delete(
            f"/api/v1/mail/users/{mail_user_id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 204

        rows = await _audit_rows("mail_user")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "delete"
        assert row.resource_id == str(mail_user_id)
        assert row.instance_id == instance.id
        assert row.user_id == admin_user.id
        assert row.old_value == {"username": "alice"}

    async def test_delete_unknown_mail_user_returns_404_without_audit(
        self, client: AsyncClient, instance, admin_user
    ):
        token = await _login(client)
        response = await client.delete(
            "/api/v1/mail/users/999999",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 404
        assert await _audit_rows("mail_user") == []
