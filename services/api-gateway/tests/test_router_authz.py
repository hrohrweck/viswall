"""Tests for the shared ensure_instance_access helper (routers/access.py)."""

import base64
import inspect
import re
import uuid
from datetime import datetime

import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import routers.assistant as assistant_router
import routers.mail as mail_router
from main import app
from shared.database import get_db
from shared.models import (
    AuditLog,
    Base,
    DHCPLease,
    DHCPOption,
    DHCPPool,
    DHCPReservation,
    DHCPServer,
    DHCPSubnet,
    DNSRecord,
    DNSServer,
    DNSTSIGKey,
    DNSZone,
    FirewallRule,
    Instance,
    MailAlias,
    MailDomain,
    MailMessage,
    MailUser,
    NetworkInterface,
    QoSClass,
    QoSPolicy,
    RoutingRule,
    User,
    VPNClient,
    VPNConnection,
    VPNServer,
    VPNRoute,
)
from shared.schemas import MailDnsCheckResponse
from routers.access import ensure_instance_access
from shared.security import get_password_hash

pytestmark = pytest.mark.asyncio

# Use async SQLite for isolated tests (same pattern as test_auth.py)
TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

test_engine = create_async_engine(TEST_DATABASE_URL, future=True)
TestSessionLocal = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture(autouse=True)
async def setup_database():
    """Create all tables before each test and drop them after."""
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture
async def instance():
    async with TestSessionLocal() as session:
        inst = Instance(
            name="edge-1",
            hostname="edge1.example.com",
            api_endpoint="https://edge1.example.com",
            api_key="secret-key",
        )
        session.add(inst)
        await session.commit()
        await session.refresh(inst)
        yield inst


async def _make_user(username: str, email: str, instances: list) -> User:
    async with TestSessionLocal() as session:
        user = User(
            username=username,
            email=email,
            password_hash="not-used",
            auth_backend="local",
            role="user",
            is_active=True,
            instances=instances,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def test_unassigned_user_forbidden(instance):
    """A non-superadmin whose instances list lacks the instance gets 403."""
    user = await _make_user("outsider", "outsider@example.com", [])
    async with TestSessionLocal() as session:
        with pytest.raises(HTTPException) as exc:
            await ensure_instance_access(session, instance.id, user.id)
    assert exc.value.status_code == 403
    assert exc.value.detail == "Access denied to this instance"


async def test_assigned_user_gets_instance(instance):
    """A user with the instance assigned gets the Instance back."""
    user = await _make_user("member", "member@example.com", [instance.id])
    async with TestSessionLocal() as session:
        result = await ensure_instance_access(session, instance.id, user.id)
    assert result.id == instance.id


# ============================================================================
# Endpoint-level authorization tests (one representative read per router)
# ============================================================================

TEST_INSTANCE_KEY = "vw-authz-" + uuid.uuid4().hex


async def override_get_db():
    async with TestSessionLocal() as session:
        yield session


@pytest_asyncio.fixture
async def app_client():
    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    if previous_override is None:
        app.dependency_overrides.pop(get_db, None)
    else:
        app.dependency_overrides[get_db] = previous_override


@pytest_asyncio.fixture
async def users(instance):
    """One user per access tier, all with real password hashes for login."""
    specs = [
        ("outsider", "user", []),
        ("member", "user", [instance.id]),
        ("plainadmin", "admin", [instance.id]),
        ("rogueadmin", "admin", []),
        ("superroot", "superadmin", []),
    ]
    created = {}
    for username, role, insts in specs:
        async with TestSessionLocal() as session:
            user = User(
                username=username,
                email=f"{username}@example.com",
                password_hash=get_password_hash(f"{username}pass"),
                auth_backend="local",
                role=role,
                is_active=True,
                instances=insts,
            )
            session.add(user)
            await session.commit()
            await session.refresh(user)
            created[username] = user
    return created


async def _login_headers(app_client: AsyncClient, username: str) -> dict:
    response = await app_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": f"{username}pass"},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _make_instance(name: str) -> Instance:
    async with TestSessionLocal() as session:
        inst = Instance(
            name=name,
            hostname=f"{name}.example.local",
            api_endpoint=f"https://{name}.example.local",
            api_key=TEST_INSTANCE_KEY + name,
        )
        session.add(inst)
        await session.commit()
        await session.refresh(inst)
        return inst


READ_ENDPOINTS = [
    ("firewall", "/api/v1/firewall/rules/{iid}"),
    ("routing", "/api/v1/routing/rules/{iid}"),
    ("metrics", "/api/v1/metrics/latest/{iid}"),
    ("dns", "/api/v1/dns/servers/{iid}"),
    ("dhcp", "/api/v1/dhcp/servers/{iid}"),
    ("vpn", "/api/v1/vpn/servers/{iid}"),
    ("audit", "/api/v1/audit/instance/{iid}"),
    ("mail", "/api/v1/mail/queue/{iid}"),
]


@pytest.mark.parametrize(
    "router_name,path",
    READ_ENDPOINTS,
    ids=[name for name, _ in READ_ENDPOINTS],
)
async def test_read_endpoint_rejects_unassigned(
    app_client, instance, users, router_name, path
):
    headers = await _login_headers(app_client, "outsider")
    response = await app_client.get(path.format(iid=instance.id), headers=headers)
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"


@pytest.mark.parametrize(
    "router_name,path",
    READ_ENDPOINTS,
    ids=[name for name, _ in READ_ENDPOINTS],
)
async def test_read_endpoint_allows_assigned(
    app_client, instance, users, router_name, path
):
    headers = await _login_headers(app_client, "member")
    response = await app_client.get(path.format(iid=instance.id), headers=headers)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    "path", ["/api/v1/metrics/query", "/api/v1/metrics/summary"]
)
async def test_metrics_post_rejects_one_unassigned_id(
    app_client, instance, users, path
):
    other = await _make_instance("edge-2")
    headers = await _login_headers(app_client, "member")
    response = await app_client.post(
        path, json={"instance_ids": [instance.id, other.id]}, headers=headers
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"


@pytest.mark.parametrize(
    "path", ["/api/v1/metrics/query", "/api/v1/metrics/summary"]
)
async def test_metrics_post_allows_assigned_ids(app_client, instance, users, path):
    headers = await _login_headers(app_client, "member")
    response = await app_client.post(
        path, json={"instance_ids": [instance.id]}, headers=headers
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    "path", ["/api/v1/metrics/query", "/api/v1/metrics/summary"]
)
async def test_metrics_post_absent_ids_non_superuser_403(
    app_client, instance, users, path
):
    headers = await _login_headers(app_client, "outsider")
    response = await app_client.post(path, json={}, headers=headers)
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"


@pytest.mark.parametrize(
    "path", ["/api/v1/metrics/query", "/api/v1/metrics/summary"]
)
async def test_metrics_post_absent_ids_superuser_200(
    app_client, instance, users, path
):
    headers = await _login_headers(app_client, "superroot")
    response = await app_client.post(path, json={}, headers=headers)
    assert response.status_code == 200, response.text


async def test_overview_scopes_counts_to_assigned_instances(
    app_client, instance, users
):
    """Fleet counts on /metrics/overview follow the caller's instance list,
    mirroring list_instances: a member of one of two instances must not see
    the other instance's rule or the global fleet size."""
    other = await _make_instance("edge-2")
    await _seed_firewall_rule(instance.id)
    await _seed_firewall_rule(other.id)

    member_headers = await _login_headers(app_client, "member")
    response = await app_client.get("/api/v1/metrics/overview", headers=member_headers)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "instances": 1,
        "active_instances": 1,
        "firewall_rules": 1,
        "mail_domains": 0,
        "vpn_servers": 0,
    }

    super_headers = await _login_headers(app_client, "superroot")
    response = await app_client.get("/api/v1/metrics/overview", headers=super_headers)
    assert response.status_code == 200, response.text
    assert response.json()["instances"] == 2
    assert response.json()["active_instances"] == 2
    assert response.json()["firewall_rules"] == 2


async def _seed_audit_row(**fields) -> AuditLog:
    async with TestSessionLocal() as session:
        row = AuditLog(
            action="create",
            resource_type="firewall_rule",
            resource_id="42",
            **fields,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        return row


async def test_resource_logs_gate_on_row_instance(app_client, instance, users):
    await _seed_audit_row(instance_id=instance.id)

    outsider = await _login_headers(app_client, "outsider")
    response = await app_client.get(
        f"/api/v1/audit/resource/firewall_rule/42", headers=outsider
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    member = await _login_headers(app_client, "member")
    response = await app_client.get(
        f"/api/v1/audit/resource/firewall_rule/42", headers=member
    )
    assert response.status_code == 200
    assert len(response.json()) == 1


async def test_resource_logs_without_instance_admin_only(
    app_client, instance, users
):
    await _seed_audit_row(instance_id=None)

    member = await _login_headers(app_client, "member")
    response = await app_client.get(
        f"/api/v1/audit/resource/firewall_rule/42", headers=member
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied"

    admin = await _login_headers(app_client, "plainadmin")
    response = await app_client.get(
        f"/api/v1/audit/resource/firewall_rule/42", headers=admin
    )
    assert response.status_code == 200
    assert len(response.json()) == 1


async def test_assistant_chat_gates_before_llm(
    app_client, instance, users, monkeypatch
):
    calls = []

    class StubAssistant:
        def __init__(self, db=None):
            calls.append("init")

        async def process_request(self, message, context):
            calls.append("process")
            return {"type": "clarification_needed", "message": "stub", "questions": ["q1"]}

        async def suggest_tests_for_rule(self, rule):
            return []

    monkeypatch.setattr(assistant_router, "LLMConfigurationAssistant", StubAssistant)

    outsider = await _login_headers(app_client, "outsider")
    response = await app_client.post(
        "/api/v1/assistant/chat",
        json={"message": "help", "instance_id": instance.id},
        headers=outsider,
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"
    assert calls == []

    member = await _login_headers(app_client, "member")
    response = await app_client.post(
        "/api/v1/assistant/chat",
        json={"message": "help", "instance_id": instance.id},
        headers=member,
    )
    assert response.status_code == 200, response.text
    assert calls == ["init", "process"]


SIM_BODY = {
    "rules": [],
    "interfaces": {"eth0": "wan", "eth1": "lan"},
    "packet": {
        "src_ip": "10.0.0.1",
        "dst_ip": "192.168.1.1",
        "protocol": "tcp",
        "src_port": 12345,
        "dst_port": 443,
        "interface_in": "eth0",
        "interface_out": "eth1",
    },
}


async def test_simulation_single_gates_on_instance(app_client, instance, users):
    outsider = await _login_headers(app_client, "outsider")
    response = await app_client.post(
        "/api/v1/simulation/simulate/single",
        json={"instance_id": instance.id, **SIM_BODY},
        headers=outsider,
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    member = await _login_headers(app_client, "member")
    response = await app_client.post(
        "/api/v1/simulation/simulate/single",
        json={"instance_id": instance.id, **SIM_BODY},
        headers=member,
    )
    assert response.status_code == 200, response.text


async def test_metrics_query_bad_body_still_422_for_assigned(
    app_client, instance, users
):
    headers = await _login_headers(app_client, "plainadmin")
    response = await app_client.post(
        "/api/v1/metrics/query", json={"instance_ids": "bogus"}, headers=headers
    )
    assert response.status_code == 422


# ============================================================================
# Write-endpoint authorization (todo 4): one representative write per router
# ============================================================================

WRITE_ENDPOINTS = [
    ("firewall", "POST", "/api/v1/firewall/nat/{iid}", {"name": "nat-authz"}, 201),
    ("routing", "POST", "/api/v1/routing/rules/{iid}", {"name": "route-authz"}, 201),
    (
        "vpn",
        "POST",
        "/api/v1/vpn/servers/{iid}",
        {"name": "wg-authz", "protocol": "wireguard"},
        201,
    ),
    ("dns", "POST", "/api/v1/dns/servers/{iid}", {"name": "dns-authz"}, 201),
    ("dhcp", "POST", "/api/v1/dhcp/servers/{iid}", {"name": "dhcp-authz"}, 201),
    ("mail", "POST", "/api/v1/mail/queue/{iid}/flush", None, 200),
    ("instances", "PATCH", "/api/v1/instances/{iid}", {}, 200),
]


@pytest.mark.parametrize(
    "router_name,method,path,body,expected",
    WRITE_ENDPOINTS,
    ids=[name for name, *_ in WRITE_ENDPOINTS],
)
async def test_write_endpoint_rejects_unassigned_admin(
    app_client, instance, users, router_name, method, path, body, expected
):
    """D2: admin-role users are subject to the instances list on writes."""
    headers = await _login_headers(app_client, "rogueadmin")
    response = await app_client.request(
        method, path.format(iid=instance.id), json=body, headers=headers
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"


@pytest.mark.parametrize(
    "router_name,method,path,body,expected",
    WRITE_ENDPOINTS,
    ids=[name for name, *_ in WRITE_ENDPOINTS],
)
async def test_write_endpoint_allows_assigned_admin(
    app_client, instance, users, router_name, method, path, body, expected
):
    headers = await _login_headers(app_client, "plainadmin")
    response = await app_client.request(
        method, path.format(iid=instance.id), json=body, headers=headers
    )
    assert response.status_code == expected, response.text


@pytest.mark.parametrize(
    "router_name,method,path,body,expected",
    WRITE_ENDPOINTS,
    ids=[name for name, *_ in WRITE_ENDPOINTS],
)
async def test_write_endpoint_allows_superadmin(
    app_client, instance, users, router_name, method, path, body, expected
):
    headers = await _login_headers(app_client, "superroot")
    response = await app_client.request(
        method, path.format(iid=instance.id), json=body, headers=headers
    )
    assert response.status_code == expected, response.text


async def test_instance_delete_gates_unassigned_admin(
    app_client, instance, users
):
    headers = await _login_headers(app_client, "rogueadmin")
    response = await app_client.delete(
        f"/api/v1/instances/{instance.id}", headers=headers
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    headers = await _login_headers(app_client, "superroot")
    response = await app_client.delete(
        f"/api/v1/instances/{instance.id}", headers=headers
    )
    assert response.status_code == 204


async def test_missing_row_resolves_404_before_gate(app_client, instance, users):
    """By-row-id writes: a nonexistent row is 404, not 403 or 500."""
    for headers_name in ("plainadmin", "rogueadmin"):
        headers = await _login_headers(app_client, headers_name)
        response = await app_client.patch(
            "/api/v1/vpn/servers/999999", json={"name": "x"}, headers=headers
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "VPN server not found"

        response = await app_client.delete(
            "/api/v1/dns/servers/999999", headers=headers
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "DNS server not found"


async def test_audit_list_gates_only_with_instance_param(
    app_client, instance, users
):
    headers = await _login_headers(app_client, "rogueadmin")
    response = await app_client.get(
        f"/api/v1/audit?instance_id={instance.id}", headers=headers
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    response = await app_client.get("/api/v1/audit", headers=headers)
    assert response.status_code == 200
    assert response.json() == []


async def test_vpn_site_to_site_status_gates_instance(app_client, instance, users):
    headers = await _login_headers(app_client, "rogueadmin")
    response = await app_client.get(
        f"/api/v1/vpn/site-to-site/status?instance_id={instance.id}",
        headers=headers,
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    for username in ("member", "superroot"):
        headers = await _login_headers(app_client, username)
        response = await app_client.get(
            f"/api/v1/vpn/site-to-site/status?instance_id={instance.id}",
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert response.json() == []


async def test_firewall_rollback_403_blocks_agent_dispatch(
    app_client, instance, users, monkeypatch
):
    import routers.firewall as firewall_router

    calls = []

    async def _spy_agent_request(*args, **kwargs):
        calls.append((args, kwargs))
        return {}

    monkeypatch.setattr(firewall_router, "agent_request", _spy_agent_request)

    headers = await _login_headers(app_client, "rogueadmin")
    response = await app_client.post(
        f"/api/v1/firewall/rollback/{instance.id}", headers=headers
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"
    assert calls == []


async def test_write_endpoint_bad_body_still_422_for_assigned(
    app_client, instance, users
):
    headers = await _login_headers(app_client, "plainadmin")
    response = await app_client.post(
        f"/api/v1/vpn/servers/{instance.id}",
        json={"name": "bad", "protocol": "not-a-protocol"},
        headers=headers,
    )
    assert response.status_code == 422


# ============================================================================
# Mail write gates (todo 28) + vpn client-config gate (todo 29)
# ============================================================================


@pytest_asyncio.fixture(autouse=True)
async def no_mail_background_tasks(monkeypatch):
    """Mail write happy paths schedule reload_mail_config/create_maildir
    background tasks that dial the mail agent; neutralize them like
    test_mail.py does."""

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(mail_router, "reload_mail_config", _noop)
    monkeypatch.setattr(mail_router, "create_maildir", _noop)


async def _make_mail_domain(instance_id: int) -> int:
    async with TestSessionLocal() as session:
        domain = MailDomain(instance_id=instance_id, domain="authz.test", enabled=True)
        session.add(domain)
        await session.commit()
        await session.refresh(domain)
        return domain.id


async def _make_mail_user(domain_id: int) -> int:
    async with TestSessionLocal() as session:
        user = MailUser(domain_id=domain_id, username="authzuser", enabled=True)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user.id


async def _make_mail_alias(domain_id: int) -> int:
    async with TestSessionLocal() as session:
        alias = MailAlias(
            domain_id=domain_id, source="info", destination="alice@example.test"
        )
        session.add(alias)
        await session.commit()
        await session.refresh(alias)
        return alias.id


async def _make_vpn_client(instance_id: int) -> int:
    async with TestSessionLocal() as session:
        server = VPNServer(
            instance_id=instance_id,
            name="authz-wg",
            protocol="wireguard",
            listen_address="0.0.0.0",
            listen_port=51820,
            network_cidr="10.200.0.0/24",
        )
        session.add(server)
        await session.flush()
        config_text = "# VPN Client Configuration\nPrivateKey = authz-key-material\n"
        client = VPNClient(
            server_id=server.id,
            name="authz-client",
            config_file=base64.b64encode(config_text.encode()).decode(),
        )
        session.add(client)
        await session.commit()
        await session.refresh(client)
        return client.id


# (name, method, path template, body, expected status); one case per row-id
# chain type: domain_id direct, user_id -> domain, alias_id -> domain.
MAIL_WRITE_CASES = [
    ("update_domain", "PATCH", "/api/v1/mail/domains/{domain_id}", {"enabled": False}, 200),
    ("delete_domain", "DELETE", "/api/v1/mail/domains/{domain_id}", None, 204),
    ("create_mail_user", "POST", "/api/v1/mail/users/{domain_id}", {"username": "gateuser"}, 201),
    ("update_mail_user", "PATCH", "/api/v1/mail/users/{mail_user_id}", {"enabled": False}, 200),
    ("update_alias", "PATCH", "/api/v1/mail/aliases/{alias_id}", {"enabled": False}, 200),
]


@pytest.mark.parametrize(
    "name,method,path,body,expected",
    MAIL_WRITE_CASES,
    ids=[name for name, *_ in MAIL_WRITE_CASES],
)
async def test_mail_write_rejects_unassigned_admin(
    app_client, instance, users, name, method, path, body, expected
):
    domain_id = await _make_mail_domain(instance.id)
    mail_user_id = await _make_mail_user(domain_id)
    alias_id = await _make_mail_alias(domain_id)

    headers = await _login_headers(app_client, "rogueadmin")
    response = await app_client.request(
        method,
        path.format(domain_id=domain_id, mail_user_id=mail_user_id, alias_id=alias_id),
        json=body,
        headers=headers,
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"


@pytest.mark.parametrize(
    "name,method,path,body,expected",
    MAIL_WRITE_CASES,
    ids=[name for name, *_ in MAIL_WRITE_CASES],
)
async def test_mail_write_allows_assigned_admin(
    app_client, instance, users, name, method, path, body, expected
):
    domain_id = await _make_mail_domain(instance.id)
    mail_user_id = await _make_mail_user(domain_id)
    alias_id = await _make_mail_alias(domain_id)

    headers = await _login_headers(app_client, "plainadmin")
    response = await app_client.request(
        method,
        path.format(domain_id=domain_id, mail_user_id=mail_user_id, alias_id=alias_id),
        json=body,
        headers=headers,
    )
    assert response.status_code == expected, response.text


@pytest.mark.parametrize(
    "name,method,path,body,expected",
    MAIL_WRITE_CASES,
    ids=[name for name, *_ in MAIL_WRITE_CASES],
)
async def test_mail_write_allows_superadmin(
    app_client, instance, users, name, method, path, body, expected
):
    domain_id = await _make_mail_domain(instance.id)
    mail_user_id = await _make_mail_user(domain_id)
    alias_id = await _make_mail_alias(domain_id)

    headers = await _login_headers(app_client, "superroot")
    response = await app_client.request(
        method,
        path.format(domain_id=domain_id, mail_user_id=mail_user_id, alias_id=alias_id),
        json=body,
        headers=headers,
    )
    assert response.status_code == expected, response.text


async def test_vpn_client_config_rejects_unassigned_admin_before_config(
    app_client, instance, users
):
    client_id = await _make_vpn_client(instance.id)

    headers = await _login_headers(app_client, "rogueadmin")
    response = await app_client.get(
        f"/api/v1/vpn/clients/{client_id}/config", headers=headers
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"
    # The gate fires before any config content is produced.
    assert "PrivateKey" not in response.text
    assert "authz-key-material" not in response.text


async def test_vpn_client_config_allows_assigned_admin(app_client, instance, users):
    client_id = await _make_vpn_client(instance.id)

    headers = await _login_headers(app_client, "plainadmin")
    response = await app_client.get(
        f"/api/v1/vpn/clients/{client_id}/config", headers=headers
    )
    assert response.status_code == 200, response.text
    decoded = base64.b64decode(response.json()["config_data"]).decode()
    assert "authz-key-material" in decoded


async def test_vpn_client_config_allows_superadmin(app_client, instance, users):
    client_id = await _make_vpn_client(instance.id)

    headers = await _login_headers(app_client, "superroot")
    response = await app_client.get(
        f"/api/v1/vpn/clients/{client_id}/config", headers=headers
    )
    assert response.status_code == 200, response.text


async def test_vpn_client_config_unknown_client_404(app_client, instance, users):
    headers = await _login_headers(app_client, "plainadmin")
    response = await app_client.get(
        "/api/v1/vpn/clients/999999/config", headers=headers
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "VPN client not found"


# ============================================================================
# Catch-all gates (todo 30): row-id reads, groupware writes, mail residuals
# ============================================================================


async def _make_llm_mail_domain(instance_id: int) -> int:
    async with TestSessionLocal() as session:
        domain = MailDomain(
            instance_id=instance_id, domain="llm-authz.test", enabled=True, llm_enabled=True
        )
        session.add(domain)
        await session.commit()
        await session.refresh(domain)
        return domain.id


async def _make_mail_message(domain_id: int) -> int:
    async with TestSessionLocal() as session:
        message = MailMessage(
            domain_id=domain_id,
            message_id="authz-msg-1",
            sender="outside@example.org",
            recipients=["alice@authz.test"],
            subject="Invoice",
            status="pending",
        )
        session.add(message)
        await session.commit()
        await session.refresh(message)
        return message.id


async def _seed_vpn_server(instance_id: int) -> int:
    async with TestSessionLocal() as session:
        server = VPNServer(
            instance_id=instance_id,
            name="authz-detail",
            protocol="wireguard",
            listen_address="0.0.0.0",
            listen_port=51820,
            network_cidr="10.200.0.0/24",
        )
        session.add(server)
        await session.commit()
        await session.refresh(server)
        return server.id


async def _seed_dns_server(instance_id: int) -> int:
    async with TestSessionLocal() as session:
        server = DNSServer(instance_id=instance_id, name="authz-bind")
        session.add(server)
        await session.commit()
        await session.refresh(server)
        return server.id


async def _seed_dhcp_server(instance_id: int) -> int:
    async with TestSessionLocal() as session:
        server = DHCPServer(instance_id=instance_id, name="authz-kea")
        session.add(server)
        await session.commit()
        await session.refresh(server)
        return server.id


async def _seed_firewall_rule(instance_id: int) -> int:
    async with TestSessionLocal() as session:
        rule = FirewallRule(
            instance_id=instance_id,
            name="authz-fw",
            source_type="any",
            dest_type="any",
            service_protocol="tcp",
            action="accept",
        )
        session.add(rule)
        await session.commit()
        await session.refresh(rule)
        return rule.id


async def _seed_routing_rule(instance_id: int) -> int:
    async with TestSessionLocal() as session:
        rule = RoutingRule(instance_id=instance_id, name="authz-route")
        session.add(rule)
        await session.commit()
        await session.refresh(rule)
        return rule.id


ROW_DETAIL_READ_CASES = [
    ("vpn_server_detail", _seed_vpn_server, "/api/v1/vpn/servers/detail/{row_id}"),
    ("vpn_server_stats", _seed_vpn_server, "/api/v1/vpn/servers/{row_id}/stats"),
    ("dns_server_detail", _seed_dns_server, "/api/v1/dns/servers/detail/{row_id}"),
    ("dhcp_server_detail", _seed_dhcp_server, "/api/v1/dhcp/servers/detail/{row_id}"),
    ("firewall_rule_detail", _seed_firewall_rule, "/api/v1/firewall/rules/detail/{row_id}"),
    ("routing_rule_detail", _seed_routing_rule, "/api/v1/routing/rules/detail/{row_id}"),
]


@pytest.mark.parametrize(
    "name,seed,path",
    ROW_DETAIL_READ_CASES,
    ids=[name for name, *_ in ROW_DETAIL_READ_CASES],
)
async def test_row_detail_read_rejects_unassigned(
    app_client, instance, users, name, seed, path
):
    row_id = await seed(instance.id)
    headers = await _login_headers(app_client, "outsider")
    response = await app_client.get(path.format(row_id=row_id), headers=headers)
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"


@pytest.mark.parametrize(
    "name,seed,path",
    ROW_DETAIL_READ_CASES,
    ids=[name for name, *_ in ROW_DETAIL_READ_CASES],
)
async def test_row_detail_read_allows_assigned(
    app_client, instance, users, name, seed, path
):
    row_id = await seed(instance.id)
    headers = await _login_headers(app_client, "member")
    response = await app_client.get(path.format(row_id=row_id), headers=headers)
    assert response.status_code == 200, response.text


async def test_groupware_status_gates_on_domain_instance(app_client, instance, users):
    domain_id = await _make_mail_domain(instance.id)

    outsider = await _login_headers(app_client, "outsider")
    response = await app_client.get(
        f"/api/v1/groupware/status/{domain_id}", headers=outsider
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    member = await _login_headers(app_client, "member")
    response = await app_client.get(
        f"/api/v1/groupware/status/{domain_id}", headers=member
    )
    assert response.status_code == 200
    assert response.json()["groupware_enabled"] is False


async def test_groupware_enable_403_leaves_write_untouched(app_client, instance, users):
    domain_id = await _make_mail_domain(instance.id)

    rogue = await _login_headers(app_client, "rogueadmin")
    response = await app_client.post(
        f"/api/v1/groupware/enable/{domain_id}", headers=rogue
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    async with TestSessionLocal() as session:
        row = await session.scalar(select(MailDomain).where(MailDomain.id == domain_id))
        assert row.groupware_enabled is False

    plain = await _login_headers(app_client, "plainadmin")
    response = await app_client.post(
        f"/api/v1/groupware/enable/{domain_id}", headers=plain
    )
    assert response.status_code == 200
    assert response.json()["groupware_enabled"] is True


async def test_mail_dns_records_gates_on_domain_instance(app_client, instance, users):
    domain_id = await _make_mail_domain(instance.id)

    outsider = await _login_headers(app_client, "outsider")
    response = await app_client.get(
        f"/api/v1/mail/domains/{domain_id}/dns-records", headers=outsider
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    member = await _login_headers(app_client, "member")
    response = await app_client.get(
        f"/api/v1/mail/domains/{domain_id}/dns-records", headers=member
    )
    assert response.status_code == 200
    assert response.json()["domain"] == "authz.test"


async def test_mail_dns_check_gates_before_resolution(
    app_client, instance, users, monkeypatch
):
    calls = []

    async def _fake_run_dns_check(db, domain):
        calls.append(domain.id)
        return MailDnsCheckResponse(checked_at=datetime.utcnow(), results=[])

    monkeypatch.setattr(mail_router, "run_dns_check", _fake_run_dns_check)
    domain_id = await _make_mail_domain(instance.id)

    outsider = await _login_headers(app_client, "outsider")
    response = await app_client.post(
        f"/api/v1/mail/domains/{domain_id}/dns-check", headers=outsider
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"
    assert calls == []

    member = await _login_headers(app_client, "member")
    response = await app_client.post(
        f"/api/v1/mail/domains/{domain_id}/dns-check", headers=member
    )
    assert response.status_code == 200
    assert calls == [domain_id]


def _classify_stub(calls):
    async def _fake_classify_email(**kwargs):
        calls.append(kwargs)
        return {
            "category": "billing",
            "confidence": 0.9,
            "reason": "stubbed",
            "provider": "stub",
            "model": "stub",
            "default_action": "deliver",
        }

    return _fake_classify_email


async def test_mail_classify_gates_before_llm(app_client, instance, users, monkeypatch):
    calls = []
    monkeypatch.setattr(mail_router, "classify_email", _classify_stub(calls))
    domain_id = await _make_llm_mail_domain(instance.id)

    rogue = await _login_headers(app_client, "rogueadmin")
    response = await app_client.post(
        f"/api/v1/mail/domains/{domain_id}/classify",
        json={"subject": "hello", "sender": "a@b.c"},
        headers=rogue,
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"
    assert calls == []

    plain = await _login_headers(app_client, "plainadmin")
    response = await app_client.post(
        f"/api/v1/mail/domains/{domain_id}/classify",
        json={"subject": "hello", "sender": "a@b.c"},
        headers=plain,
    )
    assert response.status_code == 200
    assert response.json()["category"] == "billing"
    assert len(calls) == 1


async def test_mail_reclassify_gates_before_llm(
    app_client, instance, users, monkeypatch
):
    calls = []
    monkeypatch.setattr(mail_router, "classify_email", _classify_stub(calls))
    domain_id = await _make_llm_mail_domain(instance.id)
    message_id = await _make_mail_message(domain_id)

    rogue = await _login_headers(app_client, "rogueadmin")
    response = await app_client.post(
        f"/api/v1/mail/messages/{message_id}/reclassify", headers=rogue
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"
    assert calls == []

    plain = await _login_headers(app_client, "plainadmin")
    response = await app_client.post(
        f"/api/v1/mail/messages/{message_id}/reclassify", headers=plain
    )
    assert response.status_code == 200
    assert response.json()["llm_category"] == "billing"
    assert len(calls) == 1


async def test_mail_message_action_gates_before_write(app_client, instance, users):
    domain_id = await _make_mail_domain(instance.id)
    message_id = await _make_mail_message(domain_id)

    rogue = await _login_headers(app_client, "rogueadmin")
    response = await app_client.post(
        f"/api/v1/mail/messages/{message_id}/action",
        json={"action": "quarantine"},
        headers=rogue,
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    async with TestSessionLocal() as session:
        row = await session.scalar(select(MailMessage).where(MailMessage.id == message_id))
        assert row.status == "pending"
        assert row.action_taken == "pending"  # model default; the admin action never ran
        assert row.action_taken_by is None

    plain = await _login_headers(app_client, "plainadmin")
    response = await app_client.post(
        f"/api/v1/mail/messages/{message_id}/action",
        json={"action": "quarantine"},
        headers=plain,
    )
    assert response.status_code == 200
    assert response.json()["status"] == "quarantine"


def _message_payload(domain_id: int) -> dict:
    return {
        "message_id": "authz-inbound-1",
        "domain_id": domain_id,
        "sender": "outside@example.org",
        "recipients": ["alice@authz.test"],
        "subject": "Invoice",
        "size_bytes": 256,
        "body_preview": "Please pay this invoice",
    }


async def test_mail_classify_inbound_gates_before_store(app_client, instance, users):
    domain_id = await _make_mail_domain(instance.id)

    rogue = await _login_headers(app_client, "rogueadmin")
    response = await app_client.post(
        "/api/v1/mail/classify-inbound", json=_message_payload(domain_id), headers=rogue
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    async with TestSessionLocal() as session:
        count = len(
            (await session.execute(select(MailMessage).where(MailMessage.domain_id == domain_id)))
            .scalars()
            .all()
        )
        assert count == 0

    plain = await _login_headers(app_client, "plainadmin")
    response = await app_client.post(
        "/api/v1/mail/classify-inbound", json=_message_payload(domain_id), headers=plain
    )
    assert response.status_code == 200
    assert response.json() == {"classified": False, "reason": "LLM not enabled"}

    # A missing domain 404s at the gate instead of being stored as pending.
    response = await app_client.post(
        "/api/v1/mail/classify-inbound", json=_message_payload(999999), headers=plain
    )
    assert response.status_code == 404


async def _make_dhcp_lease(instance_id: int, ip_address: str) -> int:
    async with TestSessionLocal() as session:
        server = DHCPServer(instance_id=instance_id, name=f"kea-{instance_id}")
        session.add(server)
        await session.flush()
        subnet = DHCPSubnet(
            server_id=server.id, name="lease-net", subnet="10.60.0.0/24", type="v4"
        )
        session.add(subnet)
        await session.flush()
        lease = DHCPLease(
            subnet_id=subnet.id,
            ip_address=ip_address,
            hw_address="52:54:00:00:00:01",
            state="active",
        )
        session.add(lease)
        await session.commit()
        await session.refresh(lease)
        return lease.id


async def test_dhcp_leases_active_trio(app_client, instance, users):
    other = await _make_instance("edge-2")
    lease_a = await _make_dhcp_lease(instance.id, "10.60.0.10")
    lease_b = await _make_dhcp_lease(other.id, "10.60.1.10")

    outsider = await _login_headers(app_client, "outsider")
    response = await app_client.get("/api/v1/dhcp/leases/active", headers=outsider)
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied to this instance"

    # No param resolves every instance: a member holding only one of the two
    # gets 403 on the other (metrics-query precedent).
    member = await _login_headers(app_client, "member")
    response = await app_client.get("/api/v1/dhcp/leases/active", headers=member)
    assert response.status_code == 403

    response = await app_client.get(
        f"/api/v1/dhcp/leases/active?instance_id={other.id}", headers=member
    )
    assert response.status_code == 403

    response = await app_client.get(
        f"/api/v1/dhcp/leases/active?instance_id={instance.id}", headers=member
    )
    assert response.status_code == 200
    assert [row["id"] for row in response.json()] == [lease_a]

    superroot = await _login_headers(app_client, "superroot")
    response = await app_client.get("/api/v1/dhcp/leases/active", headers=superroot)
    assert response.status_code == 200
    assert {row["id"] for row in response.json()} == {lease_a, lease_b}


# ============================================================================
# Route-scan catch-all (todo 7): every instance-scoped route must reject a
# user with no instance assignments. Resolves the full surface through
# FastAPI 0.138+'s lazy router includes and pins the tolerated outcome sets
# exactly, so a new ungated endpoint or a lazy-resolution regression fails
# loudly instead of passing silently.
# ============================================================================


def _iter_resolved_routes():
    """Yield (APIRoute, concrete_path) for every route in the app.

    FastAPI 0.138+ stores include_router() as lazy _IncludedRouter
    placeholders; their effective_candidates() expose the real APIRoutes.
    """
    for route in app.routes:
        if hasattr(route, "effective_candidates"):
            for ctx in route.effective_candidates():
                yield ctx.original_route, ctx.path
        elif getattr(route, "endpoint", None) is not None:
            yield route, route.path


# Genuinely-global surfaces from the T30 exemption sweep (.omo/evidence/
# task-30-catch-all.log): no instance row chain, never instance-scoped.
SCAN_EXEMPT_PREFIXES = (
    "/api/v1/auth",  # global auth/ldap config
    "/api/v1/users",  # global user management
    "/api/v1/admin/llm",  # global llm admin
    "/api/v1/assistant/conversations",  # user-scoped stubs, not instance data
    "/api/v1/assistant/config",  # global assistant config
    "/api/v1/simulation/test-suites",  # static suites
    "/api/v1/simulation/simulate/multi-firewall",  # payload-compute
    "/api/v1/vpn/protocols",  # static protocol table
)

SCAN_EXEMPT_PATHS = {
    "/api/v1/audit",  # list route: gates only when the instance param is present
    "/api/v1/audit/summary",
    "/api/v1/metrics/overview",
    "/api/v1/instances",  # list filters by caller's instances (self-scoped), create is global
    "/api/v1/instances/{instance_id}/heartbeat",  # agent-facing, X-Instance-Key
    "/api/v1/assistant/capabilities",
    "/api/v1/assistant/explain-configuration",
    "/api/v1/assistant/security-audit",
}

# The only endpoint allowed to 500 is the pinned lazy-relationship defect in
# shared/llm_client.py — unreachability confirmed: require_admin answers 403
# before the handler runs, so the scan observes an empty set.
EXPECTED_SCAN_500 = set()

# Every instance-scoped route must be fired with a body/query that reaches its
# gate: these endpoints validate their request in or before the gate, so a 422
# would mean the route rejects its own well-formed request instead of passing
# it to the gate. Both sets stay pinned empty — any drift fails the asserts
# below loudly instead of passing silently.
EXPECTED_SCAN_422 = set()

_SCAN_PACKET = {
    "src_ip": "10.0.0.1",
    "dst_ip": "192.168.1.1",
    "protocol": "tcp",
    "src_port": 12345,
    "dst_port": 443,
    "interface_in": "eth0",
    "interface_out": "eth1",
}
_SCAN_TEST_SUITE_BODY = {
    "instance_id": 1,
    "rules": [],
    "interfaces": {"eth0": "wan", "eth1": "lan"},
    "tests": [{"name": "scan", "packet": _SCAN_PACKET, "expected_action": "accept"}],
}

# Bodies/queries carrying instance_id=1 so these endpoints reach their gate:
# the assistant and simulation handlers gate first (before any LLM call), and
# the troubleshoot gate only fires when instance_id is provided. troubleshoot
# takes bare scalars, which FastAPI binds as query params.
SCAN_BODY_OVERRIDES = {
    ("POST", "/api/v1/assistant/chat"): {"message": "scan", "instance_id": 1},
    ("POST", "/api/v1/assistant/suggest-firewall-rule"): {
        "description": "scan",
        "instance_id": 1,
    },
    ("POST", "/api/v1/assistant/generate-tests"): {
        "description": "scan",
        "instance_id": 1,
    },
    ("POST", "/api/v1/assistant/troubleshoot"): {},  # current_config body field
    ("POST", "/api/v1/simulation/simulate/single"): {"instance_id": 1, **SIM_BODY},
    ("POST", "/api/v1/simulation/simulate/test-suite"): _SCAN_TEST_SUITE_BODY,
    ("POST", "/api/v1/simulation/simulate/visual"): {"instance_id": 1, **SIM_BODY},
}
SCAN_QUERY_OVERRIDES = {
    ("GET", "/api/v1/vpn/site-to-site/status"): {"instance_id": 1},
    ("POST", "/api/v1/assistant/troubleshoot"): {
        "description": "scan",
        "instance_id": 1,
    },
}


async def _seed_scan_rows(instance_id: int) -> None:
    """Give every table reachable by a {.._id} path param its id=1 row, all
    owned by the scanned instance, so by-row-id endpoints reach the access
    gate instead of answering their own row-404."""
    async with TestSessionLocal() as session:
        vpn_server = VPNServer(
            instance_id=instance_id,
            name="scan-wg",
            protocol="wireguard",
            listen_address="0.0.0.0",
            listen_port=51820,
            network_cidr="10.200.0.0/24",
        )
        dns_server = DNSServer(instance_id=instance_id, name="scan-bind")
        dhcp_server = DHCPServer(instance_id=instance_id, name="scan-kea")
        domain = MailDomain(instance_id=instance_id, domain="scan.test", enabled=True)
        qos_policy = QoSPolicy(
            instance_id=instance_id,
            name="scan-qos",
            download_kbps=1000,
            upload_kbps=500,
            interface_name="eth0",
        )
        session.add_all([vpn_server, dns_server, dhcp_server, domain, qos_policy])
        await session.flush()

        zone = DNSZone(
            server_id=dns_server.id, name="scan.example", zone_type="master"
        )
        subnet = DHCPSubnet(
            server_id=dhcp_server.id, name="scan-net", subnet="10.60.0.0/24", type="v4"
        )
        session.add_all([zone, subnet])
        await session.flush()

        session.add_all(
            [
                VPNClient(
                    server_id=vpn_server.id,
                    name="scan-client",
                    config_file="I3NjYW4tY2xpZW50",
                ),
                VPNConnection(
                    server_id=vpn_server.id,
                    protocol="wireguard",
                    client_ip="10.0.0.2",
                    virtual_ip="10.200.0.2",
                ),
                VPNRoute(server_id=vpn_server.id, destination="10.99.0.0/24"),
                DNSRecord(
                    zone_id=zone.id, name="www", record_type="A", content="192.0.2.1"
                ),
                DNSTSIGKey(
                    server_id=dns_server.id, name="scan-tsig", secret="c2Nhbi1rZXk="
                ),
                DHCPPool(
                    subnet_id=subnet.id,
                    start_address="10.60.0.100",
                    end_address="10.60.0.200",
                    type="v4",
                ),
                DHCPReservation(
                    subnet_id=subnet.id,
                    ip_address="10.60.0.50",
                    hw_address="52:54:00:00:00:02",
                    type="v4",
                ),
                DHCPOption(
                    subnet_id=subnet.id,
                    option_code=6,
                    option_name="dns",
                    option_value="10.60.0.1",
                    type="v4",
                ),
                DHCPLease(
                    subnet_id=subnet.id,
                    ip_address="10.60.0.10",
                    hw_address="52:54:00:00:00:01",
                    state="active",
                ),
                FirewallRule(
                    instance_id=instance_id,
                    name="scan-fw",
                    source_type="any",
                    dest_type="any",
                    service_protocol="tcp",
                    action="accept",
                ),
                RoutingRule(instance_id=instance_id, name="scan-route"),
                NetworkInterface(instance_id=instance_id, name="eth0", type="wan"),
                MailUser(domain_id=domain.id, username="scanuser", enabled=True),
                MailAlias(
                    domain_id=domain.id,
                    source="info",
                    destination="alice@example.test",
                ),
                MailMessage(
                    domain_id=domain.id,
                    message_id="scan-msg",
                    sender="outside@example.org",
                    recipients=["alice@scan.test"],
                    subject="Invoice",
                    status="pending",
                ),
                QoSClass(
                    policy_id=qos_policy.id,
                    name="scan-class",
                    min_rate_kbps=100,
                    max_rate_kbps=1000,
                ),
                AuditLog(
                    action="create",
                    resource_type="1",
                    resource_id="1",
                    instance_id=instance_id,
                ),
            ]
        )
        await session.commit()


async def test_route_scan_instance_scoped_routes_reject_unassigned_user(
    app_client, instance, users
):
    assert instance.id == 1  # URL substitution below pins every {.._id} to 1
    await _seed_scan_rows(instance.id)
    headers = await _login_headers(app_client, "outsider")

    resolved = list(_iter_resolved_routes())
    assert len(resolved) >= 200, (
        f"lazy-router resolution regressed: only {len(resolved)} routes visible"
    )

    failures, tolerated_422, tolerated_500, gated = [], [], [], []
    for route, template in resolved:
        if not template.startswith("/api/v1"):
            continue
        if template in SCAN_EXEMPT_PATHS or template.startswith(SCAN_EXEMPT_PREFIXES):
            continue
        try:
            source = inspect.getsource(route.endpoint)
        except TypeError:
            source = ""
        if (
            "{instance_id}" not in template
            and "ensure_instance_access" not in source
            and "user.instances" not in source
        ):
            continue

        method = sorted(route.methods - {"HEAD", "OPTIONS"})[0]
        key = (method, template)
        url = re.sub(r"\{[^}]+\}", "1", template)
        kwargs = {"headers": headers}
        if key in SCAN_QUERY_OVERRIDES:
            kwargs["params"] = SCAN_QUERY_OVERRIDES[key]
        if method in {"POST", "PUT", "PATCH"} and route.dependant.body_params:
            kwargs["json"] = SCAN_BODY_OVERRIDES.get(key, {})
        response = await app_client.request(method, url, **kwargs)
        try:
            detail = str(response.json().get("detail", ""))
        except Exception:
            detail = ""

        if response.status_code == 403:
            gated.append(key)
        elif (
            response.status_code == 404
            and detail in ("Instance not found", "Access denied")
        ):
            gated.append(key)
        elif response.status_code == 422:
            tolerated_422.append(key)
        elif response.status_code == 500 and key in EXPECTED_SCAN_500:
            tolerated_500.append(key)
        else:
            failures.append(f"{method} {template} -> {response.status_code} {detail}")

    assert len(gated) >= 150, (
        f"scan classified only {len(gated)} routes as instance-scoped and gated"
    )
    assert failures == [], (
        "instance-scoped routes reachable by an unassigned user:\n"
        + "\n".join(failures)
    )
    assert set(tolerated_500) == EXPECTED_SCAN_500, (
        f"tolerated-500 set drifted: observed={sorted(tolerated_500)}"
    )
    assert set(tolerated_422) == EXPECTED_SCAN_422, (
        "tolerated-422 set drifted — update EXPECTED_SCAN_422 deliberately:\n"
        f"observed={sorted(tolerated_422)}\nexpected={sorted(EXPECTED_SCAN_422)}"
    )
