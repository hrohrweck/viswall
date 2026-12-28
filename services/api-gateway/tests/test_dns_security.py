import base64

import pytest
import pytest_asyncio
import uuid
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from main import app
from shared.database import get_db
from shared.models import Base, Instance, User
from shared.security import get_password_hash

# Generated per test run so no static credential-shaped literal lands in the repo.
TEST_INSTANCE_KEY = "vw-test-" + uuid.uuid4().hex


pytestmark = pytest.mark.asyncio

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


async def override_get_db():
    async with TestSessionLocal() as session:
        yield session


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
            username="dnssuper",
            email="dnssuper@example.com",
            password_hash=get_password_hash("dnssuperpass"),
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
            name="dns-sec-instance",
            hostname="dns-sec-1.example.local",
            api_endpoint="https://dns-sec-1.example.local",
            api_key=TEST_INSTANCE_KEY,
            status="active",
            capabilities=["dns"],
        )
        session.add(item)
        await session.flush()
        # Instance-scoped writes require the caller to hold the instance.
        admin = await session.scalar(select(User).where(User.id == admin_user.id))
        admin.instances = [item.id]
        await session.commit()
        await session.refresh(item)
        yield item


async def _login(client: AsyncClient, username: str, password: str) -> str:
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


class TestDNSSecurity:
    async def test_tsig_key_lifecycle(self, client: AsyncClient, admin_user, instance):
        token = await _login(client, "dnssuper", "dnssuperpass")
        headers = {"Authorization": f"Bearer {token}"}

        server_resp = await client.post(
            f"/api/v1/dns/servers/{instance.id}",
            json={"name": "dns-tsig"},
            headers=headers,
        )
        assert server_resp.status_code == 201
        server_id = server_resp.json()["id"]

        tsig_create = await client.post(
            f"/api/v1/dns/servers/{server_id}/tsig-keys",
            json={"name": "axfr-key-a", "algorithm": "hmac-sha256"},
            headers=headers,
        )
        assert tsig_create.status_code == 201
        key = tsig_create.json()
        assert key["secret"]
        key_id = key["id"]
        old_secret = key["secret"]

        tsig_rotate = await client.post(
            f"/api/v1/dns/tsig-keys/{key_id}/rotate",
            json={"algorithm": "hmac-sha512"},
            headers=headers,
        )
        assert tsig_rotate.status_code == 200
        rotated = tsig_rotate.json()
        assert rotated["algorithm"] == "hmac-sha512"
        assert rotated["secret"] != old_secret

        tsig_list = await client.get(
            f"/api/v1/dns/servers/{server_id}/tsig-keys",
            headers=headers,
        )
        assert tsig_list.status_code == 200
        assert len(tsig_list.json()) == 1

        tsig_delete = await client.delete(
            f"/api/v1/dns/tsig-keys/{key_id}",
            headers=headers,
        )
        assert tsig_delete.status_code == 204

        tsig_list_after = await client.get(
            f"/api/v1/dns/servers/{server_id}/tsig-keys",
            headers=headers,
        )
        assert tsig_list_after.status_code == 200
        assert tsig_list_after.json()[0]["is_active"] is False

    async def test_tsig_key_user_secret_must_be_base64(
        self, client: AsyncClient, admin_user, instance
    ):
        # The agent 422s on non-base64 secrets; storing one here would poison
        # every later deploy for that server.
        token = await _login(client, "dnssuper", "dnssuperpass")
        headers = {"Authorization": f"Bearer {token}"}

        server_resp = await client.post(
            f"/api/v1/dns/servers/{instance.id}",
            json={"name": "dns-tsig-b64"},
            headers=headers,
        )
        assert server_resp.status_code == 201
        server_id = server_resp.json()["id"]

        bad = await client.post(
            f"/api/v1/dns/servers/{server_id}/tsig-keys",
            json={"name": "axfr-key-b", "secret": "hunter2"},
            headers=headers,
        )
        assert bad.status_code == 422

        provided_secret = base64.b64encode(b"provided-secret").decode("ascii")
        good = await client.post(
            f"/api/v1/dns/servers/{server_id}/tsig-keys",
            json={"name": "axfr-key-b", "secret": provided_secret},
            headers=headers,
        )
        assert good.status_code == 201
        assert good.json()["secret"] == provided_secret

    @pytest.mark.parametrize(
        "name,expected_status",
        [
            ("axfr-key.example.com", 201),
            ("key.example.com.", 422),
            ("_tsig.example.com", 422),
            ("axfr key.example.com", 422),
        ],
    )
    async def test_tsig_key_name_must_be_agent_valid_domain(
        self, client: AsyncClient, admin_user, instance, name, expected_status
    ):
        # The agent's _require_domain_name 422s these names, so storing one
        # here would poison every later deploy for that server (no rename
        # endpoint — remediation is delete-and-recreate).
        token = await _login(client, "dnssuper", "dnssuperpass")
        headers = {"Authorization": f"Bearer {token}"}

        server_resp = await client.post(
            f"/api/v1/dns/servers/{instance.id}",
            json={"name": "dns-tsig-names"},
            headers=headers,
        )
        assert server_resp.status_code == 201
        server_id = server_resp.json()["id"]

        resp = await client.post(
            f"/api/v1/dns/servers/{server_id}/tsig-keys",
            json={"name": name, "algorithm": "hmac-sha256"},
            headers=headers,
        )
        assert resp.status_code == expected_status

    async def test_dnssec_sign_and_rollover(self, client: AsyncClient, admin_user, instance):
        token = await _login(client, "dnssuper", "dnssuperpass")
        headers = {"Authorization": f"Bearer {token}"}

        server_resp = await client.post(
            f"/api/v1/dns/servers/{instance.id}",
            json={"name": "dns-dnssec"},
            headers=headers,
        )
        assert server_resp.status_code == 201
        server_id = server_resp.json()["id"]

        zone_resp = await client.post(
            f"/api/v1/dns/servers/{server_id}/zones",
            json={"name": "secure.example", "zone_type": "master", "dnssec_enabled": False},
            headers=headers,
        )
        assert zone_resp.status_code == 201
        zone_id = zone_resp.json()["id"]

        # DNSSEC signing is not implemented: every enable path 400s.
        message = "DNSSEC signing is not implemented"

        sign_resp = await client.post(f"/api/v1/dns/zones/{zone_id}/sign", headers=headers)
        assert sign_resp.status_code == 400
        assert sign_resp.json()["detail"] == message

        rollover_resp = await client.post(
            f"/api/v1/dns/zones/{zone_id}/dnssec-rollover",
            json={"key_type": "ZSK", "algorithm": "ECDSAP256SHA256", "key_size": 256},
            headers=headers,
        )
        assert rollover_resp.status_code == 400
        assert rollover_resp.json()["detail"] == message

        create_zone_resp = await client.post(
            f"/api/v1/dns/servers/{server_id}/zones",
            json={"name": "secure2.example", "zone_type": "master", "dnssec_enabled": True},
            headers=headers,
        )
        assert create_zone_resp.status_code == 400
        assert create_zone_resp.json()["detail"] == message

        update_zone_resp = await client.patch(
            f"/api/v1/dns/zones/{zone_id}",
            json={"dnssec_enabled": True},
            headers=headers,
        )
        assert update_zone_resp.status_code == 400
        assert update_zone_resp.json()["detail"] == message

        create_server_resp = await client.post(
            f"/api/v1/dns/servers/{instance.id}",
            json={"name": "dns-dnssec-gated", "dnssec_enabled": True},
            headers=headers,
        )
        assert create_server_resp.status_code == 400
        assert create_server_resp.json()["detail"] == message

        # the disable direction stays open, and the zone flag stayed false
        unsign_resp = await client.post(f"/api/v1/dns/zones/{zone_id}/unsign", headers=headers)
        assert unsign_resp.status_code == 200
        assert unsign_resp.json()["dnssec_enabled"] is False

        zone_after = await client.get(f"/api/v1/dns/zones/detail/{zone_id}", headers=headers)
        assert zone_after.status_code == 200
        assert zone_after.json()["dnssec_enabled"] is False
