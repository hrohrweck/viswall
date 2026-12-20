"""Regression tests: /api/v1/instances 500 on non-enum heartbeat status.

The gateway owns the instance-status vocabulary (InstanceStatus enum in
shared/schemas.py: active, inactive, error, maintenance). Agents do NOT
share that vocabulary: the firewall and vpn agents POST heartbeats with
{"status": "ok"}, and the dns/node agents omit the key entirely. The
heartbeat handler (routers/instances.py) stores the raw value into
Instance.status (a free String(20) column), so every "ok" heartbeat
poisons the row and subsequent InstanceResponse serializations
(GET /api/v1/instances, GET /api/v1/instances/{id}, PATCH) raise a
pydantic ValidationError inside the route -> HTTP 500.

These tests pin the contract the fix must deliver:
- "ok" maps to active, unknown-but-present values map to error,
  an absent key maps to active,
- a poisoned row (status already "ok") is repaired by the next heartbeat,
- and the read/patch surfaces recover to 200.

Cases 1, 3 and 4 fail without the fix (they hit the HTTP 500s above);
case 2 pins the dns/node payload shape, and TestNormalizeAgentStatus
pins the heartbeat boundary normalizer itself.
"""

import logging
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from main import app
from shared.database import get_db
from shared.models import Base, Instance, User
from shared.schemas import InstanceStatus, normalize_agent_status
from shared.security import get_password_hash

pytestmark = pytest.mark.asyncio

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(
    test_engine, class_=AsyncSession, expire_on_commit=False
)

TEST_INSTANCE_KEY = "vw-inst-hb-" + uuid.uuid4().hex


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
    # superadmin (not plain admin): list_instances/get_instance filter
    # non-superadmin users to User.instances, and these tests assert on
    # what the read surfaces actually serialize.
    async with TestSessionLocal() as session:
        user = User(
            username="instadmin",
            email="instadmin@example.com",
            password_hash=get_password_hash("instadminpass"),
            auth_backend="local",
            role="superadmin",
            is_active=True,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        yield user


@pytest_asyncio.fixture
async def instance():
    async with TestSessionLocal() as session:
        item = Instance(
            name="heartbeat-instance",
            hostname="hb.example.local",
            api_endpoint="https://hb.example.local/api/v1",
            api_key=TEST_INSTANCE_KEY,
            status="inactive",
            capabilities=["firewall"],
        )
        session.add(item)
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


async def _heartbeat(client: AsyncClient, instance_id: int, payload: dict):
    return await client.post(
        f"/api/v1/instances/{instance_id}/heartbeat", json=payload
    )


class TestHeartbeatStatusVocabulary:
    async def test_heartbeat_ok_status_maps_to_active_and_list_recovers(
        self, client: AsyncClient, instance, admin_user
    ):
        """Agents post "ok" (firewall/vpn); the row must read back "active"."""
        response = await _heartbeat(
            client,
            instance.id,
            {"api_key": TEST_INSTANCE_KEY, "status": "ok"},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

        token = await _login(client)
        listed = await client.get(
            "/api/v1/instances", headers={"Authorization": f"Bearer {token}"}
        )
        assert listed.status_code == 200
        row = next(
            (i for i in listed.json() if i["id"] == instance.id), None
        )
        assert row is not None
        assert row["status"] == "active"

    async def test_heartbeat_without_status_key_defaults_to_active(
        self, client: AsyncClient, instance, admin_user
    ):
        """dns/node agents omit the key; the default must stay enum-valid."""
        response = await _heartbeat(client, instance.id, {"api_key": TEST_INSTANCE_KEY})
        assert response.status_code == 200

        token = await _login(client)
        listed = await client.get(
            "/api/v1/instances", headers={"Authorization": f"Bearer {token}"}
        )
        assert listed.status_code == 200
        row = next(
            (i for i in listed.json() if i["id"] == instance.id), None
        )
        assert row is not None
        assert row["status"] == "active"

    async def test_heartbeat_unknown_status_maps_to_error(
        self, client: AsyncClient, instance, admin_user
    ):
        """An unknown-but-present value must land on a valid enum member."""
        response = await _heartbeat(
            client,
            instance.id,
            {"api_key": TEST_INSTANCE_KEY, "status": "bogus"},
        )
        assert response.status_code == 200

        token = await _login(client)
        listed = await client.get(
            "/api/v1/instances", headers={"Authorization": f"Bearer {token}"}
        )
        assert listed.status_code == 200
        row = next(
            (i for i in listed.json() if i["id"] == instance.id), None
        )
        assert row is not None
        assert row["status"] == "error"

    async def test_poisoned_row_is_repaired_by_next_heartbeat(
        self, client: AsyncClient, admin_user
    ):
        """A row already poisoned with "ok" (pre-fix data) must heal:
        heartbeat -> 200, list -> 200, get -> 200, patch -> 200 with the
        name applied and status still active."""
        poisoned_key = "vw-inst-hb-poisoned-" + uuid.uuid4().hex
        async with TestSessionLocal() as session:
            poisoned = Instance(
                name="poisoned-instance",
                hostname="poisoned.example.local",
                api_endpoint="https://poisoned.example.local/api/v1",
                api_key=poisoned_key,
                status="ok",
                capabilities=["dns"],
            )
            session.add(poisoned)
            await session.commit()
            await session.refresh(poisoned)
            poisoned_id = poisoned.id

        response = await _heartbeat(
            client, poisoned_id, {"api_key": poisoned_key, "status": "ok"}
        )
        assert response.status_code == 200

        token = await _login(client)
        headers = {"Authorization": f"Bearer {token}"}

        listed = await client.get("/api/v1/instances", headers=headers)
        assert listed.status_code == 200
        row = next(
            (i for i in listed.json() if i["id"] == poisoned_id), None
        )
        assert row is not None
        assert row["status"] == "active"

        detail = await client.get(
            f"/api/v1/instances/{poisoned_id}", headers=headers
        )
        assert detail.status_code == 200
        assert detail.json()["status"] == "active"

        patched = await client.patch(
            f"/api/v1/instances/{poisoned_id}",
            json={"name": "renamed"},
            headers=headers,
        )
        assert patched.status_code == 200
        body = patched.json()
        assert body["name"] == "renamed"
        assert body["status"] == "active"

        async with TestSessionLocal() as session:
            stored = await session.scalar(
                select(Instance).where(Instance.id == poisoned_id)
            )
            assert stored.name == "renamed"
            assert stored.status == "active"


class TestNormalizeAgentStatus:
    """Unit tests for the heartbeat boundary normalizer in shared.schemas."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (None, InstanceStatus.ACTIVE),
            ("", InstanceStatus.ACTIVE),
            ("ok", InstanceStatus.ACTIVE),
            ("active", InstanceStatus.ACTIVE),
            ("inactive", InstanceStatus.INACTIVE),
            ("error", InstanceStatus.ERROR),
            ("maintenance", InstanceStatus.MAINTENANCE),
            ("degraded", InstanceStatus.ERROR),
            # "OK" is deliberately case-sensitive: the vocabulary is lowercase.
            ("OK", InstanceStatus.ERROR),
            (5, InstanceStatus.ERROR),
            # Unhashable JSON payloads must map to error without raising.
            ({"x": 1}, InstanceStatus.ERROR),
        ],
    )
    async def test_maps_raw_status_onto_enum(self, raw, expected):
        assert normalize_agent_status(raw) is expected

    async def test_unknown_value_warns_once_per_value(self, caplog):
        # The warned-set is module state persisting across tests, so each
        # invocation uses a value no earlier test could have registered.
        unique = "never-seen-" + uuid.uuid4().hex
        with caplog.at_level(logging.WARNING, logger="shared.schemas"):
            assert normalize_agent_status(unique) is InstanceStatus.ERROR
            assert normalize_agent_status(unique) is InstanceStatus.ERROR
        warnings = [
            r
            for r in caplog.records
            if r.levelno == logging.WARNING and unique in r.getMessage()
        ]
        assert len(warnings) == 1
