"""Firewall API contract tests (capability firewall, contract tier).

CONTRACT-TIER LABEL: these tests pin the gateway's REST contract only -
CRUD persisted via GET and the deploy/render response behavior the code
implements when NO agent is reachable (apply -> 502 "Agent error: ...",
status -> the unreachable sentinel, stats -> zeroed counters). The
firewall-service agent runs with VALIDATION_MODE=render-only in compose
and is never booted here. Agent-side enforcement (nftables on the host,
table inet viswall) is covered by the vm tier:
vm/test_enforcement_firewall.py asserts real accept/drop packet flows
through the real agent on a disposable QEMU/KVM VM (manifest.yaml:
firewall enforcement: true).

Agent dispatch tests pin the endpoints at a dead loopback address
(lib.api_contract.dead_agent_endpoints) so "agent unreachable" is a
property of the test, not of whatever happens to listen on the host's
agent ports.
"""
from __future__ import annotations

import pytest

from lib.api_contract import dead_agent_endpoints

pytestmark = [
    pytest.mark.firewall,
    pytest.mark.container,
    pytest.mark.contract,
]

RULE_NAME = "e2e-firewall-contract"


@pytest.fixture(autouse=True, scope="module")
def firewall_agent_unreachable(api_client):
    # every dispatch in this module (including the QoS/clear background
    # tasks the gateway schedules on delete) must fail fast and never
    # reach a host agent: dead loopback for the whole module.
    with dead_agent_endpoints(api_client, 1, ["firewall"]):
        yield


@pytest.fixture()
def rule(api_client) -> dict:
    """One created firewall rule, deleted again when the test ends."""
    response = api_client.post(
        f"/firewall/rules/1",
        json={
            "name": RULE_NAME,
            "description": "contract-tier CRUD probe",
            "action": "accept",
            "service_protocol": "tcp",
            "service_ports": "443",
        },
    )
    assert response.status_code == 201, response.text
    created = response.json()
    yield created
    api_client.delete(f"/firewall/rules/{created['id']}")


def test_rule_crud_roundtrip_is_persisted_via_get(api_client, rule) -> None:
    listed = api_client.get("/firewall/rules/1").json()
    mine = next(r for r in listed if r["id"] == rule["id"])
    assert mine["name"] == RULE_NAME
    assert mine["action"] == "accept"
    assert mine["service_ports"] == "443"
    assert mine["enabled"] is True
    # first rule on a fresh instance lands at order_index 10
    assert mine["order_index"] == 10

    detail = api_client.get(f"/firewall/rules/detail/{rule['id']}")
    assert detail.status_code == 200
    assert detail.json()["id"] == rule["id"]

    patched = api_client.patch(
        f"/firewall/rules/{rule['id']}", json={"enabled": False, "description": "off"}
    )
    assert patched.status_code == 200, patched.text
    after = api_client.get(f"/firewall/rules/detail/{rule['id']}").json()
    assert after["enabled"] is False
    assert after["description"] == "off"


def test_rule_delete_is_observed_via_get(api_client, rule) -> None:
    rule_id = rule["id"]
    api_client.delete(f"/firewall/rules/{rule_id}")
    assert api_client.get(f"/firewall/rules/detail/{rule_id}").status_code == 404
    listed = api_client.get("/firewall/rules/1").json()
    assert all(r["id"] != rule_id for r in listed)


def test_move_rejects_noop_directions(api_client, rule) -> None:
    response = api_client.post(
        f"/firewall/rules/{rule['id']}/move", params={"direction": "top"}
    )
    # "top"/"bottom" were accepted historically but silently did nothing;
    # the contract is an explicit 422 now.
    assert response.status_code == 422, response.text
    assert "direction" in response.json()["detail"]


def test_apply_returns_502_when_agent_unreachable(api_client) -> None:
    response = api_client.post("/firewall/apply/1")
    assert response.status_code == 502, response.text
    assert response.json()["detail"].startswith("Agent error:")


def test_agent_status_reports_unreachable_sentinel(api_client) -> None:
    response = api_client.get("/firewall/status/1")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "unreachable"}


def test_firewall_stats_zeroed_when_agent_unreachable(api_client) -> None:
    response = api_client.get("/firewall/stats/1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["instance_id"] == 1
    assert body["packets_accepted"] == 0
    assert body["blacklist_size"] == 0
