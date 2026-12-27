"""Tests that mailbox and VPN client create/update writes emit audit rows.

Plan todo 36 (closes IS-5): every create/update of a mailbox or VPN client
must leave an audit row with safe fields only — never password hashes,
private/public keys or config files. Response shapes and status codes are
unchanged.
"""

import json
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

TEST_INSTANCE_KEY = "vw-audit-wr-" + uuid.uuid4().hex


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
            name="audit-write-instance",
            hostname="auditw0.example.local",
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
            select(AuditLog)
            .where(AuditLog.resource_type == resource_type)
            .order_by(AuditLog.id)
        )
        return list(result.scalars().all())


async def _make_server(instance_id: int, protocol: str = "openvpn") -> VPNServer:
    async with TestSessionLocal() as session:
        server = VPNServer(
            instance_id=instance_id, name="vpn-audit-0", protocol=protocol
        )
        session.add(server)
        await session.commit()
        await session.refresh(server)
        return server


async def _make_domain(instance_id: int) -> MailDomain:
    async with TestSessionLocal() as session:
        domain = MailDomain(instance_id=instance_id, domain="example.test")
        session.add(domain)
        await session.commit()
        await session.refresh(domain)
        return domain


class TestVPNClientWriteAudit:
    async def test_create_client_returns_admin_response_and_audits_without_keys(
        self, client: AsyncClient, instance, admin_user
    ):
        server = await _make_server(instance.id)
        token = await _login(client)
        response = await client.post(
            f"/api/v1/vpn/servers/{server.id}/clients",
            headers={"Authorization": f"Bearer {token}"},
            json={"name": "road-warrior-bob"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "road-warrior-bob"
        assert body["server_id"] == server.id

        rows = await _audit_rows("vpn_client")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "create"
        assert row.resource_id == str(body["id"])
        assert row.instance_id == instance.id
        assert row.user_id == admin_user.id
        assert row.new_value == {"name": "road-warrior-bob"}
        serialized = json.dumps({"old": row.old_value, "new": row.new_value})
        assert "private_key" not in serialized
        assert "public_key" not in serialized
        assert "config" not in serialized

    async def test_create_client_unknown_server_returns_404_without_audit(
        self, client: AsyncClient, instance, admin_user
    ):
        token = await _login(client)
        response = await client.post(
            "/api/v1/vpn/servers/999999/clients",
            headers={"Authorization": f"Bearer {token}"},
            json={"name": "nobody"},
        )

        assert response.status_code == 404
        assert await _audit_rows("vpn_client") == []

    async def test_bulk_create_clients_writes_one_audit_row_per_client(
        self, client: AsyncClient, instance, admin_user
    ):
        server = await _make_server(instance.id)
        token = await _login(client)
        response = await client.post(
            f"/api/v1/vpn/servers/{server.id}/clients/bulk",
            headers={"Authorization": f"Bearer {token}"},
            json={"server_id": server.id, "count": 2, "name_prefix": "office"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["generated"] == 2
        assert [c["name"] for c in body["clients"]] == ["office_1", "office_2"]

        rows = await _audit_rows("vpn_client")
        assert len(rows) == 2
        assert [r.action for r in rows] == ["create", "create"]
        assert [r.new_value for r in rows] == [
            {"name": "office_1"},
            {"name": "office_2"},
        ]
        assert {r.resource_id for r in rows} == {
            str(c["id"]) for c in body["clients"]
        }
        assert all(r.instance_id == instance.id for r in rows)
        assert all(r.user_id == admin_user.id for r in rows)
        for row in rows:
            serialized = json.dumps({"old": row.old_value, "new": row.new_value})
            assert "placeholder_" not in serialized
            assert "config" not in serialized

    async def test_bulk_create_clients_unknown_server_returns_404_without_audit(
        self, client: AsyncClient, instance, admin_user
    ):
        token = await _login(client)
        response = await client.post(
            "/api/v1/vpn/servers/999999/clients/bulk",
            headers={"Authorization": f"Bearer {token}"},
            json={"server_id": 999999, "count": 2, "name_prefix": "office"},
        )

        assert response.status_code == 404
        assert await _audit_rows("vpn_client") == []

    async def test_update_client_audits_safe_old_and_new(
        self, client: AsyncClient, instance, admin_user
    ):
        server = await _make_server(instance.id)
        async with TestSessionLocal() as session:
            vpn_client = VPNClient(
                server_id=server.id,
                name="before-name",
                description="before-desc",
                enabled=True,
                assigned_ip="10.200.0.10/24",
                allowed_ips=["10.80.0.0/16"],
                public_key="pub-before",
                config_file="secret-config-before",
            )
            session.add(vpn_client)
            await session.commit()
            await session.refresh(vpn_client)
            client_id = vpn_client.id

        token = await _login(client)
        response = await client.patch(
            f"/api/v1/vpn/clients/{client_id}",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "name": "after-name",
                "description": "after-desc",
                "enabled": False,
                "assigned_ip": "10.200.0.11/24",
                "allowed_ips": ["10.80.0.0/16", "10.90.0.0/16"],
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "after-name"
        assert body["enabled"] is False

        rows = await _audit_rows("vpn_client")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "update"
        assert row.resource_id == str(client_id)
        assert row.instance_id == instance.id
        assert row.user_id == admin_user.id
        assert row.old_value == {
            "name": "before-name",
            "description": "before-desc",
            "enabled": True,
            "assigned_ip": "10.200.0.10/24",
            "allowed_ips": ["10.80.0.0/16"],
        }
        assert row.new_value == {
            "name": "after-name",
            "description": "after-desc",
            "enabled": False,
            "assigned_ip": "10.200.0.11/24",
            "allowed_ips": ["10.80.0.0/16", "10.90.0.0/16"],
        }
        serialized = json.dumps({"old": row.old_value, "new": row.new_value})
        assert "pub-before" not in serialized
        assert "secret-config-before" not in serialized

    async def test_update_client_unknown_returns_404_without_audit(
        self, client: AsyncClient, instance, admin_user
    ):
        token = await _login(client)
        response = await client.patch(
            "/api/v1/vpn/clients/999999",
            headers={"Authorization": f"Bearer {token}"},
            json={"name": "nobody"},
        )

        assert response.status_code == 404
        assert await _audit_rows("vpn_client") == []

    async def test_regenerate_client_credentials_audits_without_key_material(
        self, client: AsyncClient, instance, admin_user
    ):
        server = await _make_server(instance.id)
        async with TestSessionLocal() as session:
            vpn_client = VPNClient(
                server_id=server.id,
                name="regen-client",
                public_key="pub-before",
                config_file="secret-config-before",
            )
            session.add(vpn_client)
            await session.commit()
            await session.refresh(vpn_client)
            client_id = vpn_client.id

        token = await _login(client)
        response = await client.post(
            f"/api/v1/vpn/clients/{client_id}/regenerate",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "success"
        assert body["message"] == "Client credentials regenerated"
        assert "public_key" in body

        rows = await _audit_rows("vpn_client")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "update"
        assert row.resource_id == str(client_id)
        assert row.instance_id == instance.id
        assert row.user_id == admin_user.id
        assert row.new_value == {"action": "regenerate_credentials"}
        serialized = json.dumps({"old": row.old_value, "new": row.new_value})
        assert body["public_key"] not in serialized
        assert "pub-before" not in serialized
        assert "secret-config-before" not in serialized

    async def test_regenerate_unknown_client_returns_404_without_audit(
        self, client: AsyncClient, instance, admin_user
    ):
        token = await _login(client)
        response = await client.post(
            "/api/v1/vpn/clients/999999/regenerate",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 404
        assert await _audit_rows("vpn_client") == []


class TestMailUserWriteAudit:
    async def test_create_mail_user_returns_201_and_audits_without_secret(
        self, client: AsyncClient, instance, admin_user
    ):
        domain = await _make_domain(instance.id)
        token = await _login(client)
        response = await client.post(
            f"/api/v1/mail/users/{domain.id}",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "username": "alice",
                "password": "S3cretPass!",
                "full_name": "Alice A",
                "quota_bytes": 2048,
                "enabled": True,
            },
        )

        assert response.status_code == 201
        body = response.json()
        assert body["username"] == "alice"
        assert body["domain_id"] == domain.id

        rows = await _audit_rows("mail_user")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "create"
        assert row.resource_id == str(body["id"])
        assert row.instance_id == instance.id
        assert row.user_id == admin_user.id
        assert row.new_value == {"username": "alice"}
        serialized = json.dumps({"old": row.old_value, "new": row.new_value})
        assert "S3cretPass!" not in serialized
        assert "password_hash" not in serialized
        assert "pbkdf2" not in serialized and "bcrypt" not in serialized

    async def test_create_mail_user_unknown_domain_returns_404_without_audit(
        self, client: AsyncClient, instance, admin_user
    ):
        token = await _login(client)
        response = await client.post(
            "/api/v1/mail/users/999999",
            headers={"Authorization": f"Bearer {token}"},
            json={"username": "nobody"},
        )

        assert response.status_code == 404
        assert await _audit_rows("mail_user") == []

    async def test_update_mail_user_audits_safe_old_and_new_without_hash(
        self, client: AsyncClient, instance, admin_user
    ):
        domain = await _make_domain(instance.id)
        async with TestSessionLocal() as session:
            mail_user = MailUser(
                domain_id=domain.id,
                username="alice",
                password_hash=get_password_hash("OldPassword!"),
                full_name="Alice A",
                quota_bytes=2048,
                enabled=True,
            )
            session.add(mail_user)
            await session.commit()
            await session.refresh(mail_user)
            mail_user_id = mail_user.id
            old_hash = mail_user.password_hash

        token = await _login(client)
        response = await client.patch(
            f"/api/v1/mail/users/{mail_user_id}",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "full_name": "Alice B",
                "quota_bytes": 4096,
                "enabled": False,
                "password": "NewPassword!",
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["full_name"] == "Alice B"
        assert body["quota_bytes"] == 4096
        assert body["enabled"] is False

        async with TestSessionLocal() as session:
            refreshed = await session.get(MailUser, mail_user_id)
            new_hash = refreshed.password_hash
        assert new_hash != old_hash

        rows = await _audit_rows("mail_user")
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "update"
        assert row.resource_id == str(mail_user_id)
        assert row.instance_id == instance.id
        assert row.user_id == admin_user.id
        assert row.old_value == {
            "username": "alice",
            "full_name": "Alice A",
            "quota_bytes": 2048,
            "enabled": True,
        }
        assert row.new_value == {
            "username": "alice",
            "full_name": "Alice B",
            "quota_bytes": 4096,
            "enabled": False,
            "password_changed": True,
        }
        serialized = json.dumps({"old": row.old_value, "new": row.new_value})
        assert "OldPassword!" not in serialized
        assert "NewPassword!" not in serialized
        assert old_hash not in serialized
        assert new_hash not in serialized
        assert "password_hash" not in serialized

    async def test_update_mail_user_unknown_returns_404_without_audit(
        self, client: AsyncClient, instance, admin_user
    ):
        token = await _login(client)
        response = await client.patch(
            "/api/v1/mail/users/999999",
            headers={"Authorization": f"Bearer {token}"},
            json={"enabled": False},
        )

        assert response.status_code == 404
        assert await _audit_rows("mail_user") == []
