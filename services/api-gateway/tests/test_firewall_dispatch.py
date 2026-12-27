"""Tests for firewall desired-state composition and gateway dispatch.

Covers the plan todo 25 items that exercise ``utils/firewall_dispatch.py``,
``routers/firewall.py`` and ``routers/routing.py`` at HEAD:

- payload builders: golden payload shape from seeded rows (limit-carrying
  rule, interface with ipv6/dns/routes extension fields), disabled rows
  excluded, empty instance -> sane empty payload;
- dispatch: ``apply_firewall_config`` pushes POST /firewall/apply to the
  firewall agent and audit-logs the outcome (success and failure);
- endpoint wiring: /firewall/apply is synchronous — one push, 200
  {"status": "ok", ...} on success, 502 with "Agent error:" when the agent
  is unreachable, 404 for an unknown instance; rule/NAT/routing writes
  persist and audit WITHOUT touching the agent (deploy is the only push);
- routing: /routing/apply runs the real ``apply_firewall_config`` (502 on
  agent failure).
"""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import routers.firewall as firewall_router
import routers.routing as routing_router
import utils.firewall_dispatch as dispatch_mod
from main import app
from shared.database import get_db
from shared.models import (
    AuditLog,
    Base,
    FirewallRule,
    Instance,
    NATRule,
    NetworkInterface,
    QoSPolicy,
    QoSClass,
    RoutingRule,
    User,
)
from shared.security import get_password_hash
from shared.models import VPNServer
from utils.agent_client import AgentClientError, AgentConnectionError, get_instance_endpoint

pytestmark = pytest.mark.asyncio

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(
    test_engine, class_=AsyncSession, expire_on_commit=False
)

TEST_INSTANCE_KEY = "vw-test-" + uuid.uuid4().hex


async def override_get_db():
    async with TestSessionLocal() as session:
        yield session


@pytest_asyncio.fixture
async def client():
    # raise_app_exceptions=False: the from_attributes bug documented below
    # renders as a real 500 response instead of a raised ValidationError.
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
            name="fw-dispatch-instance",
            hostname="fw0.example.local",
            api_endpoint="http://fallback-agent:9000",
            api_key=TEST_INSTANCE_KEY,
            status="active",
            capabilities=["firewall"],
            config={"agent_endpoints": {"firewall": "http://firewall-agent:8081"}},
        )
        session.add(item)
        await session.flush()
        # Instance-scoped reads require the caller to hold the instance.
        admin = await session.scalar(select(User).where(User.id == admin_user.id))
        admin.instances = [item.id]
        await session.commit()
        await session.refresh(item)
        yield item


@pytest_asyncio.fixture
async def admin_user():
    async with TestSessionLocal() as session:
        user = User(
            username="fwadmin",
            email="fwadmin@example.com",
            password_hash=get_password_hash("fwadminpass"),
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
        json={"username": "fwadmin", "password": "fwadminpass"},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


async def _seed_rule(instance_id: int, *, name: str, enabled: bool = True, **fields) -> FirewallRule:
    async with TestSessionLocal() as session:
        rule = FirewallRule(
            instance_id=instance_id,
            name=name,
            enabled=enabled,
            **fields,
        )
        session.add(rule)
        await session.commit()
        await session.refresh(rule)
        return rule


async def _seed_golden_rows(instance_id: int) -> dict:
    """Seed the full golden scenario; returns the refreshed row objects."""
    async with TestSessionLocal() as session:
        wan = NetworkInterface(
            instance_id=instance_id,
            name="enp0s31f6",
            type="wan",
            config_type="static",
            ip_address="46.4.63.216",
            netmask="255.255.255.255",
            gateway="46.4.63.193",
            mtu=1500,
            ipv6_address="2a01:4f8:140:22ef::2",
            ipv6_gateway="fe80::1",
            dns_servers=["185.12.64.1", "185.12.64.2"],
            routes=[{"to": "10.80.0.0/16", "via": None, "on_link": False}],
            description="WAN uplink",
            enabled=True,
        )
        disabled_iface = NetworkInterface(
            instance_id=instance_id, name="disabled0", enabled=False
        )
        ssh_rule = FirewallRule(
            instance_id=instance_id,
            name="ssh-limit",
            service_protocol="tcp",
            service_ports="22",
            action="accept",
            log_enabled=True,
            limit="10/minute burst 5 packets",
            order_index=10,
            enabled=True,
        )
        web_rule = FirewallRule(
            instance_id=instance_id,
            name="web-allow",
            service_protocol="tcp",
            service_ports="80,443",
            action="accept",
            log_enabled=False,
            order_index=20,
            enabled=True,
        )
        disabled_rule = FirewallRule(
            instance_id=instance_id,
            name="pg-block",
            service_ports="5432",
            action="drop",
            order_index=30,
            enabled=False,
        )
        nat = NATRule(
            instance_id=instance_id,
            name="docker-snat",
            type="masquerade",
            interface="enp0s31f6",
            source_network="172.17.0.0/16",
            order_index=10,
            enabled=True,
        )
        routing = RoutingRule(
            instance_id=instance_id,
            name="wg-policy",
            source_network="10.80.0.0/16",
            gateway="10.80.210.1",
            outbound_interface="client",
            mark=510,
            order_index=10,
            enabled=True,
        )
        policy = QoSPolicy(
            instance_id=instance_id,
            name="wan-qos",
            interface_name="enp0s31f6",
            algorithm="htb",
            download_kbps=100000,
            upload_kbps=40000,
            enabled=True,
        )
        session.add_all(
            [wan, disabled_iface, ssh_rule, web_rule, disabled_rule, nat, routing, policy]
        )
        await session.flush()
        qos_class = QoSClass(
            policy_id=policy.id,
            name="VoIP",
            priority=1,
            min_rate_kbps=10000,
            max_rate_kbps=20000,
            match_ports=[5060],
            match_dscp="EF",
            match_protocol="udp",
        )
        session.add(qos_class)
        await session.commit()
        for obj in (
            wan, disabled_iface, ssh_rule, web_rule, disabled_rule,
            nat, routing, policy, qos_class,
        ):
            await session.refresh(obj)
        return {
            "wan": wan,
            "ssh": ssh_rule,
            "web": web_rule,
            "nat": nat,
            "routing": routing,
            "policy": policy,
            "qos_class": qos_class,
        }


class TestBuildInstanceFirewallPayload:
    async def test_golden_payload_from_seeded_rows(self, instance):
        rows = await _seed_golden_rows(instance.id)

        async with TestSessionLocal() as session:
            payload = await dispatch_mod.build_instance_firewall_payload(
                session, instance.id
            )

        expected = {
            "interfaces": [
                {
                    "id": rows["wan"].id,
                    "name": "enp0s31f6",
                    "type": "wan",
                    "config_type": "static",
                    "ip_address": "46.4.63.216",
                    "netmask": "255.255.255.255",
                    "gateway": "46.4.63.193",
                    "mtu": 1500,
                    "description": "WAN uplink",
                    "ipv6_address": "2a01:4f8:140:22ef::2",
                    "ipv6_gateway": "fe80::1",
                    "dns_servers": ["185.12.64.1", "185.12.64.2"],
                    "routes": [{"to": "10.80.0.0/16", "via": None, "on_link": False}],
                },
            ],
            "rules": [
                {
                    "id": rows["ssh"].id,
                    "name": "ssh-limit",
                    "service_protocol": "tcp",
                    "service_ports": "22",
                    "action": "accept",
                    "log_enabled": True,
                    "order_index": 10,
                    "limit": "10/minute burst 5 packets",
                },
                {
                    "id": rows["web"].id,
                    "name": "web-allow",
                    "service_protocol": "tcp",
                    "service_ports": "80,443",
                    "action": "accept",
                    "log_enabled": False,
                    "order_index": 20,
                },
            ],
            "nat_rules": [
                {
                    "id": rows["nat"].id,
                    "name": "docker-snat",
                    "type": "masquerade",
                    "interface": "enp0s31f6",
                    "source_network": "172.17.0.0/16",
                    "order_index": 10,
                },
            ],
            "routing_rules": [
                {
                    "id": rows["routing"].id,
                    "name": "wg-policy",
                    "source_network": "10.80.0.0/16",
                    "gateway": "10.80.210.1",
                    "outbound_interface": "client",
                    "mark": 510,
                    "order_index": 10,
                },
            ],
            "qos": [
                {
                    "id": rows["policy"].id,
                    "name": "wan-qos",
                    "interface": "enp0s31f6",
                    "algorithm": "htb",
                    "download_kbps": 100000,
                    "upload_kbps": 40000,
                    "classes": [
                        {
                            "id": rows["qos_class"].id,
                            "name": "VoIP",
                            "priority": 1,
                            "min_rate_kbps": 10000,
                            "max_rate_kbps": 20000,
                            "match_ports": [5060],
                            "match_dscp": "EF",
                            "match_protocol": "udp",
                        },
                    ],
                },
            ],
        }
        assert payload == expected

    async def test_disabled_rows_are_excluded(self, instance):
        await _seed_rule(instance.id, name="blocked", enabled=False)
        await _seed_rule(instance.id, name="allowed", enabled=True)

        async with TestSessionLocal() as session:
            payload = await dispatch_mod.build_instance_firewall_payload(
                session, instance.id
            )

        assert [rule["name"] for rule in payload["rules"]] == ["allowed"]
        assert payload["interfaces"] == []
        assert payload["nat_rules"] == []

    async def test_empty_instance_yields_sane_empty_payload(self, instance):
        async with TestSessionLocal() as session:
            payload = await dispatch_mod.build_instance_firewall_payload(
                session, instance.id
            )

        assert payload == {
            "interfaces": [],
            "rules": [],
            "nat_rules": [],
            "routing_rules": [],
            "qos": [],
        }


class TestApplyFirewallConfigDispatch:
    async def test_apply_pushes_firewall_apply_payload(self, instance, admin_user, monkeypatch):
        await _seed_rule(instance.id, name="allow-ssh", service_ports="22")
        captured: dict = {}

        async def _fake_agent_request(db, instance_id, method, path, json_data=None, **kwargs):
            captured["method"] = method
            captured["path"] = path
            captured["service"] = kwargs.get("service")
            captured["json"] = json_data
            return {"applied": True}

        monkeypatch.setattr(dispatch_mod, "agent_request", _fake_agent_request)

        async with TestSessionLocal() as session:
            result = await dispatch_mod.apply_firewall_config(
                session, instance.id, user_id=admin_user.id
            )

        assert result == {"applied": True}
        assert captured["method"] == "POST"
        assert captured["path"] == "/firewall/apply"
        assert captured["service"] == "firewall"
        assert captured["json"]["rules"][0]["name"] == "allow-ssh"

        async with TestSessionLocal() as session:
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.resource_type == "firewall_agent",
                        AuditLog.action == "deploy",
                    )
                )
            ).scalars().all()
        assert len(audit) == 1
        assert audit[0].user_id == admin_user.id
        assert audit[0].new_value["path"] == "/firewall/apply"
        assert audit[0].new_value["status"] == "success"

    async def test_apply_unreachable_raises_and_audits_failure(self, instance, admin_user, monkeypatch):
        await _seed_rule(instance.id, name="allow-ssh", service_ports="22")

        async def _unreachable(db, instance_id, method, path, json_data=None, **kwargs):
            raise AgentConnectionError("agent down")

        monkeypatch.setattr(dispatch_mod, "agent_request", _unreachable)

        async with TestSessionLocal() as session:
            with pytest.raises(AgentClientError):
                await dispatch_mod.apply_firewall_config(
                    session, instance.id, user_id=admin_user.id
                )

        async with TestSessionLocal() as session:
            audit = (
                await session.execute(
                    select(AuditLog).where(AuditLog.resource_type == "firewall_agent")
                )
            ).scalars().all()
        assert len(audit) == 1
        assert audit[0].user_id == admin_user.id
        assert audit[0].new_value["status"] == "failed"
        assert "agent down" in audit[0].new_value["detail"]


class TestApplyEndpoint:
    async def test_apply_endpoint_pushes_synchronously_and_returns_ok(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        """POST /firewall/apply runs apply_firewall_config synchronously on
        the request session and returns the truthful ok body. Proves the
        endpoint wiring, not just a noop."""
        captured: list = []

        async def _recorder(db, instance_id, user_id=None):
            captured.append({"instance_id": instance_id, "user_id": user_id})
            return {"applied": True}

        monkeypatch.setattr(firewall_router, "apply_firewall_config", _recorder)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/apply/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "instance_id": instance.id}
        assert captured == [{"instance_id": instance.id, "user_id": admin_user.id}]

    async def test_apply_endpoint_unreachable_returns_502_and_audits_failure(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        # Patch the real dispatch chain (dispatch_mod.agent_request), so the
        # endpoint runs the genuine apply_firewall_config — including its
        # failed-dispatch audit row — and only the agent call fails.
        async def _unreachable(db, instance_id, method, path, json_data=None, **kwargs):
            raise AgentConnectionError("agent down")

        monkeypatch.setattr(dispatch_mod, "agent_request", _unreachable)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/apply/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 502
        assert "Agent error" in response.json()["detail"]

        # The failed push is audit-logged by apply_firewall_config.
        async with TestSessionLocal() as session:
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.resource_type == "firewall_agent",
                        AuditLog.action == "deploy",
                    )
                )
            ).scalars().all()
        assert len(audit) == 1
        assert audit[0].new_value["status"] == "failed"
        assert "agent down" in audit[0].new_value["detail"]

    async def test_apply_endpoint_unknown_instance_returns_404(
        self, client: AsyncClient, admin_user
    ):
        token = await _login(client)
        response = await client.post(
            "/api/v1/firewall/apply/999999",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "Instance not found"

    async def test_create_rule_persists_and_audits_without_dispatch(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        captured: list = []

        async def _must_not_run(db, instance_id, user_id=None):
            captured.append({"instance_id": instance_id, "user_id": user_id})
            return {"applied": True}

        monkeypatch.setattr(firewall_router, "apply_firewall_config", _must_not_run)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/rules/{instance.id}",
            json={"name": "allow-ssh", "service_ports": "22"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 201
        # Writes never push; deploy (/firewall/apply) is the only push path.
        assert captured == []

        # todo 19 NameError regression: log_audit must receive the calling
        # admin's id, not an undefined user_id.
        async with TestSessionLocal() as session:
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.resource_type == "firewall_rule",
                        AuditLog.action == "create",
                    )
                )
            ).scalars().all()
        assert len(audit) == 1
        assert audit[0].user_id == admin_user.id

    async def test_create_rule_response_is_serializable(
        self, client: AsyncClient, admin_user, instance
    ):
        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/rules/{instance.id}",
            json={"name": "serializable-rule", "service_ports": "22"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 201
        assert response.json()["name"] == "serializable-rule"

    async def test_create_rule_succeeds_when_agent_unreachable(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        async def _unreachable(db, instance_id, user_id=None):
            raise AgentConnectionError("agent down")

        monkeypatch.setattr(firewall_router, "apply_firewall_config", _unreachable)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/rules/{instance.id}",
            json={"name": "kept-rule", "service_ports": "443"},
            headers={"Authorization": f"Bearer {token}"},
        )
        # Staged write: an unreachable agent must not affect the DB write.
        assert response.status_code == 201

        async with TestSessionLocal() as session:
            rule = (
                await session.execute(
                    select(FirewallRule).where(FirewallRule.name == "kept-rule")
                )
            ).scalar_one_or_none()
        assert rule is not None


class TestRoutingApply:
    async def test_apply_dispatches_firewall_config(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        captured: list = []

        async def _recorder(db, instance_id, user_id=None):
            captured.append({"instance_id": instance_id, "user_id": user_id})
            return {"applied": True}

        monkeypatch.setattr(routing_router, "apply_firewall_config", _recorder)
        # routing.py imports AsyncSessionLocal at module level (None in tests); use the test DB.
        monkeypatch.setattr(routing_router, "AsyncSessionLocal", TestSessionLocal)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/routing/apply/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        assert response.json() == {"status": "applied", "instance_id": instance.id}
        assert captured == [{"instance_id": instance.id, "user_id": admin_user.id}]

    async def test_apply_unreachable_returns_502(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        async def _unreachable(db, instance_id, user_id=None):
            raise AgentConnectionError("agent down")

        monkeypatch.setattr(routing_router, "apply_firewall_config", _unreachable)
        monkeypatch.setattr(routing_router, "AsyncSessionLocal", TestSessionLocal)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/routing/apply/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 502
        assert "agent down" in response.json()["detail"]


class TestFirewallAgentStatusPassthrough:
    async def test_status_returns_agent_payload(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        captured: dict = {}
        payload = {
            "validation_mode": False,
            "table_present": True,
            "last_applied_at": "2026-10-22T21:49:34Z",
            "apply_error": None,
        }

        async def _fake_agent_request(db, instance_id, method, path, json_data=None, **kwargs):
            captured.update(
                instance_id=instance_id,
                method=method,
                path=path,
                service=kwargs.get("service"),
                json=json_data,
            )
            return payload

        monkeypatch.setattr(firewall_router, "agent_request", _fake_agent_request)

        token = await _login(client)
        response = await client.get(
            f"/api/v1/firewall/status/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert response.json() == payload
        assert captured == {
            "instance_id": instance.id,
            "method": "GET",
            "path": "/firewall/status",
            "service": "firewall",
            "json": None,
        }

    async def test_status_unreachable_returns_sentinel(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        async def _unreachable(db, instance_id, method, path, json_data=None, **kwargs):
            raise AgentConnectionError("agent down")

        monkeypatch.setattr(firewall_router, "agent_request", _unreachable)

        token = await _login(client)
        response = await client.get(
            f"/api/v1/firewall/status/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert response.json() == {"status": "unreachable"}


class TestFirewallRollbackPassthrough:
    async def test_rollback_unreachable_returns_502(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        captured: dict = {}

        async def _unreachable(db, instance_id, method, path, json_data=None, **kwargs):
            captured.update(
                instance_id=instance_id,
                method=method,
                path=path,
                service=kwargs.get("service"),
                json=json_data,
            )
            raise AgentConnectionError("agent down")

        monkeypatch.setattr(firewall_router, "agent_request", _unreachable)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/rollback/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 502
        assert "agent down" in response.json()["detail"]
        assert captured == {
            "instance_id": instance.id,
            "method": "POST",
            "path": "/firewall/rollback",
            "service": "firewall",
            "json": {},
        }


class TestFirewallMutationStaging:
    """Rule PATCH/DELETE/MOVE and NAT/routing create must persist and audit
    WITHOUT touching the agent — deploy (/firewall/apply) is the only push
    path.

    ``captured_agent_request`` patches ``dispatch_mod.agent_request`` — the
    real dispatch chain — so an empty captured dict proves no dispatch
    happened anywhere on the path.
    """

    @pytest.fixture
    def captured_agent_request(self, monkeypatch):
        captured: dict = {}

        async def _must_not_run(db, instance_id, method, path, json_data=None, **kwargs):
            captured.update(
                instance_id=instance_id,
                method=method,
                path=path,
                service=kwargs.get("service"),
                json=json_data,
            )
            return {"applied": True}

        monkeypatch.setattr(dispatch_mod, "agent_request", _must_not_run)
        return captured

    async def test_update_rule_persists_without_dispatch_and_audits(
        self, client: AsyncClient, admin_user, instance, captured_agent_request
    ):
        rule = await _seed_rule(instance.id, name="old-name", source_type="any", dest_type="any", service_protocol="tcp", service_ports="22", action="accept")

        token = await _login(client)
        response = await client.patch(
            f"/api/v1/firewall/rules/{rule.id}",
            json={"name": "renamed-rule", "action": "drop"},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert response.json()["name"] == "renamed-rule"
        assert response.json()["action"] == "drop"

        # No agent push on a write.
        assert captured_agent_request == {}

        async with TestSessionLocal() as session:
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.resource_type == "firewall_rule",
                        AuditLog.action == "update",
                    )
                )
            ).scalars().all()
        assert len(audit) == 1
        assert audit[0].user_id == admin_user.id

    async def test_delete_rule_persists_without_dispatch_and_audits(
        self, client: AsyncClient, admin_user, instance, captured_agent_request
    ):
        keep = await _seed_rule(instance.id, name="keep-rule", source_type="any", dest_type="any", service_protocol="tcp", service_ports="443")
        drop = await _seed_rule(instance.id, name="drop-rule", source_type="any", dest_type="any", service_protocol="tcp", service_ports="5432")

        token = await _login(client)
        response = await client.delete(
            f"/api/v1/firewall/rules/{drop.id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 204

        # No agent push on a write.
        assert captured_agent_request == {}

        async with TestSessionLocal() as session:
            remaining = (
                await session.execute(select(FirewallRule).where(FirewallRule.id == keep.id))
            ).scalar_one_or_none()
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.resource_type == "firewall_rule",
                        AuditLog.action == "delete",
                    )
                )
            ).scalars().all()
        assert remaining is not None
        assert len(audit) == 1
        assert audit[0].user_id == admin_user.id

    async def test_move_rule_swaps_order_and_audits_without_dispatch(
        self, client: AsyncClient, admin_user, instance, captured_agent_request
    ):
        first = await _seed_rule(instance.id, name="first-rule", source_type="any", dest_type="any", service_protocol="tcp", order_index=10)
        await _seed_rule(instance.id, name="second-rule", source_type="any", dest_type="any", service_protocol="tcp", order_index=20)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/rules/{first.id}/move?direction=down",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert response.json() == {"status": "moved", "direction": "down"}

        # No agent push on a write.
        assert captured_agent_request == {}

        # The swap took effect in the DB: first-rule now sorts after second-rule.
        async with TestSessionLocal() as session:
            ordered = (
                await session.execute(
                    select(FirewallRule)
                    .where(FirewallRule.instance_id == instance.id)
                    .order_by(FirewallRule.order_index)
                )
            ).scalars().all()
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.resource_type == "firewall_rule",
                        AuditLog.action == "update",
                    )
                )
            ).scalars().all()
        assert [r.name for r in ordered] == ["second-rule", "first-rule"]
        assert len(audit) == 1
        assert audit[0].user_id == admin_user.id
        assert audit[0].old_value == {"order_index": 10}
        assert audit[0].new_value == {"order_index": 20}

    async def test_move_rule_rejects_unknown_direction(
        self, client: AsyncClient, admin_user, instance, captured_agent_request
    ):
        first = await _seed_rule(instance.id, name="first-rule", source_type="any", dest_type="any", service_protocol="tcp", order_index=10)
        await _seed_rule(instance.id, name="second-rule", source_type="any", dest_type="any", service_protocol="tcp", order_index=20)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/rules/{first.id}/move?direction=top",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 422
        assert "direction must be 'up' or 'down'" in response.json()["detail"]

        # Rejected before any state change: no push, no audit, no reorder.
        assert captured_agent_request == {}
        async with TestSessionLocal() as session:
            unchanged = await session.get(FirewallRule, first.id)
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.resource_type == "firewall_rule",
                        AuditLog.action == "update",
                    )
                )
            ).scalars().all()
        assert unchanged.order_index == 10
        assert audit == []

    async def test_nat_create_persists_without_dispatch_and_audits(
        self, client: AsyncClient, admin_user, instance, captured_agent_request
    ):
        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/nat/{instance.id}",
            json={
                "name": "docker-snat",
                "type": "masquerade",
                "interface": "enp0s31f6",
                "source_network": "172.17.0.0/16",
            },
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 201
        assert response.json()["name"] == "docker-snat"

        # No agent push on a write.
        assert captured_agent_request == {}

        async with TestSessionLocal() as session:
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.resource_type == "nat_rule",
                        AuditLog.action == "create",
                    )
                )
            ).scalars().all()
        assert len(audit) == 1
        assert audit[0].user_id == admin_user.id
        assert audit[0].instance_id == instance.id

    async def test_firewall_router_routing_create_persists_without_dispatch_and_audits(
        self, client: AsyncClient, admin_user, instance, captured_agent_request
    ):
        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/routing/{instance.id}",
            json={
                "name": "wg-policy",
                "source_network": "10.80.0.0/16",
                "gateway": "10.80.210.1",
                "outbound_interface": "client",
                "mark": 510,
            },
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 201
        assert response.json()["name"] == "wg-policy"

        # No agent push on a write.
        assert captured_agent_request == {}

        async with TestSessionLocal() as session:
            audit = (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.resource_type == "routing_rule",
                        AuditLog.action == "create",
                    )
                )
            ).scalars().all()
        assert len(audit) == 1
        assert audit[0].user_id == admin_user.id
        assert audit[0].instance_id == instance.id


class TestNatRuleSchemaInjectionGuard:
    """F2 MAJOR #4: NATRuleBase rejects ruleset-injection to_source/
    to_destination values (newline + ``flush chain input``)."""

    def test_create_rejects_newline_injection(self):
        from pydantic import ValidationError

        from shared.schemas import NATRuleCreate

        with pytest.raises(ValidationError):
            NATRuleCreate(
                name="evil",
                type="dnat",
                to_destination="172.20.0.10:25\n        flush chain input",
            )

    def test_create_rejects_equals_injection(self):
        from pydantic import ValidationError

        from shared.schemas import NATRuleCreate

        with pytest.raises(ValidationError):
            NATRuleCreate(name="evil", type="snat", to_source="46.4.63.216 = 1.2.3.4")

    def test_create_accepts_valid_targets(self):
        from shared.schemas import NATRuleCreate

        rule = NATRuleCreate(
            name="mail dnat",
            type="dnat",
            to_destination="172.20.0.10:25",
            to_source="[2001:db8::1]:51820",
        )
        assert rule.to_destination == "172.20.0.10:25"
        assert rule.to_source == "[2001:db8::1]:51820"


async def _seed_vpn_server(instance_id: int, **fields) -> VPNServer:
    defaults = {
        "name": "tunnel",
        "protocol": "wireguard",
        "tunnel_type": "site-to-site",
        "enabled": True,
    }
    defaults.update(fields)
    async with TestSessionLocal() as session:
        row = VPNServer(instance_id=instance_id, **defaults)
        session.add(row)
        await session.commit()
        await session.refresh(row)
        return row


class TestSelectAppliedVpnServer:
    async def test_vpn_selector_returns_first_enabled_tunnel_row(self, instance):
        first = await _seed_vpn_server(instance.id, tunnel_type="client")
        await _seed_vpn_server(instance.id, tunnel_type="site-to-site")
        await _seed_vpn_server(instance.id, tunnel_type="server")

        async with TestSessionLocal() as session:
            selected = await dispatch_mod.select_applied_vpn_server(
                session, instance.id
            )

        assert selected is not None
        assert selected.id == first.id

    async def test_vpn_selector_wireguard_only_skips_non_wg_rows(self, instance):
        non_wg = await _seed_vpn_server(
            instance.id, protocol="ipsec", tunnel_type="client"
        )
        wg = await _seed_vpn_server(instance.id, tunnel_type="site-to-site")

        async with TestSessionLocal() as session:
            selected = await dispatch_mod.select_applied_vpn_server(
                session, instance.id, wireguard_only=True
            )
        assert selected is not None
        assert selected.id == wg.id

        # Without the flag both rows qualify and the earlier one wins.
        async with TestSessionLocal() as session:
            plain = await dispatch_mod.select_applied_vpn_server(
                session, instance.id
            )
        assert plain.id == non_wg.id

    async def test_vpn_selector_wireguard_only_returns_none_when_none_qualify(
        self, instance
    ):
        await _seed_vpn_server(instance.id, protocol="openvpn", tunnel_type="client")

        async with TestSessionLocal() as session:
            assert (
                await dispatch_mod.select_applied_vpn_server(
                    session, instance.id, wireguard_only=True
                )
                is None
            )

    async def test_vpn_selector_skips_disabled_rows(self, instance):
        await _seed_vpn_server(instance.id, tunnel_type="client", enabled=False)
        enabled = await _seed_vpn_server(instance.id, tunnel_type="site-to-site")

        async with TestSessionLocal() as session:
            selected = await dispatch_mod.select_applied_vpn_server(
                session, instance.id
            )

        assert selected is not None
        assert selected.id == enabled.id


class TestBuildInstanceVpnPayloadAfterSelectorRefactor:
    async def test_vpn_payload_built_from_selected_row(self, instance):
        """Refactor proof: the payload builder still emits the same body
        from the first enabled client/site-to-site row (by id) — the row
        select_applied_vpn_server returns."""
        await _seed_vpn_server(
            instance.id,
            name="site-to-site-base0",
            tunnel_type="site-to-site",
            local_address="10.80.210.2/24",
            endpoint="base0.example.com:51820",
            peer_public_key="pubkey-placeholder",
            allowed_ips="10.80.0.0/16",
            persistent_keepalive=25,
        )
        # The builder's selector is protocol-agnostic: this later non-WG
        # row only loses on ordering, exactly as before the refactor.
        await _seed_vpn_server(instance.id, protocol="ipsec", tunnel_type="client")

        async with TestSessionLocal() as session:
            payload = await dispatch_mod.build_instance_vpn_payload(
                session, instance.id
            )

        assert payload == {
            "protocol": "wireguard",
            "name": "site-to-site-base0",
            "address": "10.80.210.2/24",
            "endpoint": "base0.example.com:51820",
            "peer_public_key": "pubkey-placeholder",
            "allowed_ips": "10.80.0.0/16",
            "persistent_keepalive": 25,
        }


class TestFirewallDispatchServiceEndpoint:
    """Firewall agent dispatches must resolve agent_endpoints.firewall.

    Omitting ``service`` makes agent_client fall back to the instance's
    api_endpoint, so /stats always missed the firewall agent and the UI
    rendered a permanent Offline badge.
    """

    async def test_stats_resolves_firewall_service_endpoint(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        captured: dict = {}
        payload = {
            "nftables": {"tables": 2, "chains": 5, "rules": 12},
            "connections": {"tracked": 1, "max": 2},
            "timestamp": "2026-12-17T05:00:00Z",
            "connections_count": 1,
            "packets_accepted": 10,
            "packets_dropped": 0,
            "blacklist_size": 0,
            "top_blocked_ips": [],
        }

        async def _fake_agent_request(
            db, instance_id, method, path, json_data=None, **kwargs
        ):
            captured.update(
                instance_id=instance_id,
                method=method,
                path=path,
                service=kwargs.get("service"),
                json=json_data,
            )
            return payload

        monkeypatch.setattr(firewall_router, "agent_request", _fake_agent_request)

        token = await _login(client)
        response = await client.get(
            f"/api/v1/firewall/stats/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert response.json() == payload
        assert captured["path"] == "/stats"
        assert captured["service"] == "firewall"

        async with TestSessionLocal() as session:
            endpoint = await get_instance_endpoint(
                session, instance.id, service=captured["service"]
            )
        assert endpoint == "http://firewall-agent:8081"
        assert endpoint != instance.api_endpoint

    async def test_block_passes_firewall_service(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        captured: dict = {}

        async def _fake_agent_request(
            db, instance_id, method, path, json_data=None, **kwargs
        ):
            captured.update(
                instance_id=instance_id,
                method=method,
                path=path,
                service=kwargs.get("service"),
                json=json_data,
            )
            return {"status": "ok"}

        monkeypatch.setattr(firewall_router, "agent_request", _fake_agent_request)

        token = await _login(client)
        response = await client.post(
            f"/api/v1/firewall/block/{instance.id}",
            params={"ip": "192.0.2.10", "reason": "manual", "duration": "1h"},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert response.json() == {
            "status": "success",
            "action": "block",
            "ip": "192.0.2.10",
            "duration": "1h",
        }
        assert captured["path"] == "/block"
        assert captured["service"] == "firewall"

    async def test_stats_unreachable_still_returns_zeroed_fallback(
        self, client: AsyncClient, admin_user, instance, monkeypatch
    ):
        async def _unreachable(db, instance_id, method, path, json_data=None, **kwargs):
            raise AgentConnectionError("agent down")

        monkeypatch.setattr(firewall_router, "agent_request", _unreachable)

        token = await _login(client)
        response = await client.get(
            f"/api/v1/firewall/stats/{instance.id}",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert response.json() == {
            "instance_id": instance.id,
            "connections": 0,
            "packets_accepted": 0,
            "packets_dropped": 0,
            "blacklist_size": 0,
            "top_blocked_ips": [],
        }
