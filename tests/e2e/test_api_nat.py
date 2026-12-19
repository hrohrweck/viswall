"""NAT API contract tests (capability nat, contract tier).

CONTRACT-TIER LABEL: gateway contract only - NAT rule CRUD persisted via
GET plus the schema-boundary injection guard on the nft-rendered
to_source/to_destination targets. The firewall-service agent (which owns
the NAT ruleset) is never booted here. Agent-side enforcement is
covered by the vm tier: vm/test_enforcement_nat.py asserts a real DNAT
translation on a disposable QEMU/KVM VM (manifest.yaml: nat
enforcement: true).

Note: the gateway exposes no NAT delete endpoint (desired-state model:
rows are only superseded), so the created row intentionally survives the
test.
"""
from __future__ import annotations

import pytest

from lib.api_contract import dead_agent_endpoints

pytestmark = [
    pytest.mark.nat,
    pytest.mark.container,
    pytest.mark.contract,
]

NAT_NAME = "e2e-nat-contract"


@pytest.fixture(autouse=True, scope="module")
def firewall_agent_unreachable(api_client):
    # NAT deploys ride the firewall agent: dead loopback for the whole
    # module (fast, deterministic, never a host agent).
    with dead_agent_endpoints(api_client, 1, ["firewall"]):
        yield


def test_nat_rule_create_is_persisted_via_get(api_client) -> None:
    response = api_client.post(
        "/firewall/nat/1",
        json={
            "name": NAT_NAME,
            "type": "snat",
            "interface": "eth0",
            "source_network": "10.0.0.0/24",
            "to_source": "203.0.113.10",
            "service_ports": "1024-65535",
        },
    )
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["type"] == "snat"
    assert created["to_source"] == "203.0.113.10"
    assert created["enabled"] is True

    listed = api_client.get("/firewall/nat/1").json()
    mine = next(r for r in listed if r["id"] == created["id"])
    assert mine["name"] == NAT_NAME
    assert mine["source_network"] == "10.0.0.0/24"


def test_nat_to_destination_rejects_newline_injection(api_client) -> None:
    # NAT targets are rendered verbatim into the agent's root-run nft -f;
    # a newline must die at the schema boundary (422), not travel.
    response = api_client.post(
        "/firewall/nat/1",
        json={
            "name": f"{NAT_NAME}-inject",
            "type": "dnat",
            "to_destination": "1.2.3.4\nflush chain input",
        },
    )
    assert response.status_code == 422, response.text


def test_apply_covers_nat_rules_and_fails_without_agent(api_client) -> None:
    # The deploy payload composes NAT rows with the firewall rules; with
    # the agent pinned unreachable the gateway must answer 502, and the
    # NAT row stays (desired-state model).
    created = api_client.post(
        "/firewall/nat/1",
        json={"name": f"{NAT_NAME}-apply", "type": "masquerade", "interface": "eth0"},
    ).json()
    response = api_client.post("/firewall/apply/1")
    assert response.status_code == 502, response.text
    assert response.json()["detail"].startswith("Agent error:")
    listed = api_client.get("/firewall/nat/1").json()
    assert any(r["id"] == created["id"] for r in listed)


def test_nat_create_requires_a_name(api_client) -> None:
    response = api_client.post("/firewall/nat/1", json={"type": "snat"})
    assert response.status_code == 422, response.text
