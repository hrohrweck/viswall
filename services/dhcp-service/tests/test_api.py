"""The FastAPI endpoints (health, apply, leases, release) via TestClient."""
from __future__ import annotations

import pytest

from fastapi.testclient import TestClient

import dhcp_agent

from conftest import v4_subnet, v6_subnet
from dhcp_agent import DHCPServerConfigPayload


@pytest.fixture
def client(agent, monkeypatch) -> TestClient:
    """TestClient against the app whose singleton agent uses the same tmp paths."""
    monkeypatch.setattr(dhcp_agent, "ALLOW_COMMANDS", False)
    for attr in ("dhcp4_conf", "dhcp6_conf", "leases4_path", "leases6_path"):
        monkeypatch.setattr(dhcp_agent.agent, attr, getattr(agent, attr))
    with TestClient(dhcp_agent.app) as test_client:
        yield test_client


def full_payload() -> dict:
    return DHCPServerConfigPayload(
        server_id=1,
        name="viswall-dhcp",
        dhcpv6_enabled=True,
        subnets=[v4_subnet(), v6_subnet()],
    ).model_dump()


def test_health_reports_paths_and_command_flag(client, agent):
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "healthy"
    assert body["service"] == "dhcp-agent"
    assert body["dhcp4_conf"] == str(agent.dhcp4_conf)
    assert body["commands_enabled"] is False


def test_api_apply_writes_files_and_returns_success(client, agent):
    response = client.post("/dhcp/apply", json=full_payload())

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["generated_files"] == [str(agent.dhcp4_conf), str(agent.dhcp6_conf)]
    assert agent.dhcp4_conf.exists()
    assert agent.dhcp6_conf.exists()


def test_api_apply_maps_command_failure_to_500(client, agent, monkeypatch):
    monkeypatch.setattr(dhcp_agent, "ALLOW_COMMANDS", True)

    def failing_run(self, args):
        return {
            "skipped": False,
            "command": args,
            "returncode": 1,
            "stdout": "",
            "stderr": "boom",
        }

    monkeypatch.setattr(dhcp_agent.DHCPAgent, "_run", failing_run)
    response = client.post("/dhcp/apply", json=full_payload())

    assert response.status_code == 500
    assert response.json()["detail"]["message"] == "Failed to apply DHCP configuration"


def test_api_leases_returns_parsed_entries(client, agent):
    text = (
        "address,hwaddr,client_id,valid_lifetime,expire,subnet_id,"
        "fqdn_fwd,fqdn_rev,hostname,state,user_context,pool_id\n"
        "192.168.20.50,aa:bb:cc:dd:ee:ff,aa:bb:cc:dd:ee:ff,3600,"
        "2026-12-19 12:00:00,1,false,false,printer,active,,3\n"
    )
    agent.leases4_path.parent.mkdir(parents=True, exist_ok=True)
    agent.leases4_path.write_text(text, encoding="utf-8")

    response = client.get("/dhcp/leases")

    assert response.status_code == 200
    leases = response.json()
    assert [l["ip_address"] for l in leases] == ["192.168.20.50"]
    assert leases[0]["hostname"] == "printer"


def test_api_release_returns_success_payload(client, agent):
    text = (
        "address,hwaddr,client_id,valid_lifetime,expire,subnet_id,"
        "fqdn_fwd,fqdn_rev,hostname,state,user_context,pool_id\n"
        "192.168.20.50,aa:bb:cc:dd:ee:ff,aa:bb:cc:dd:ee:ff,3600,"
        "2026-12-19 12:00:00,1,false,false,printer,active,,3\n"
    )
    agent.leases4_path.parent.mkdir(parents=True, exist_ok=True)
    agent.leases4_path.write_text(text, encoding="utf-8")

    response = client.post(
        "/dhcp/leases/release", json={"ip_address": "192.168.20.50", "type": "v4"}
    )

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert "printer" not in agent.leases4_path.read_text()


def test_api_release_unknown_lease_404(client, agent):
    response = client.post(
        "/dhcp/leases/release", json={"ip_address": "10.9.9.9", "type": "v4"}
    )

    assert response.status_code == 404


def test_api_rejects_invalid_lease_type(client):
    response = client.post(
        "/dhcp/leases/release", json={"ip_address": "192.168.20.50", "type": "v5"}
    )

    assert response.status_code == 422
