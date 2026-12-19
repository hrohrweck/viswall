"""DNS API contract tests (capability dns, contract tier).

CONTRACT-TIER LABEL: gateway contract only - server/zone/record CRUD
persisted via GET (auto NS record, system-record protection, serial
bump) plus the deploy contract of ``POST /dns/servers/{id}/actions/apply``
as the code implements it:

- when the runner booted the dns-service (``make e2e CAPABILITIES=dns``;
  observable via the exported ``E2E_PORT_DNS_API`` runner variable) the
  apply is genuinely dispatched to the agent inside the compose network
  and must succeed (200, server status -> running);
- without the agent the gateway answers 502 and marks the server
  ``error`` (desired-state model).

On-the-wire resolution enforcement (queries against the published
:53/:5353 listener) is not asserted here - it needs a DNS client the
e2e venv deliberately does not carry, and the VALIDATION_MODE
render-only posture means BIND behavior stays a contract, not an
enforcement. DNS enforcement remains untested at every tier
(manifest.yaml: dns enforcement: false - a BIND9 VM image would be too
heavy for the vm tier as it stands).

When the agent is NOT booted, this module pins the instance's dns
endpoint at a dead loopback address for its whole duration: the gateway
schedules a background config push after every CRUD mutation, and on
this host an unbooted "dns-service" name resolves (search-domain
wildcard) to a public IP that drops SYNs - each push would then hang
30s holding a DB session (see lib/api_contract.py). The dead pin keeps
the no-agent contract fast and deterministic.
"""
from __future__ import annotations

import os

import pytest

from lib.api_contract import dead_agent_endpoints

pytestmark = [
    pytest.mark.dns,
    pytest.mark.container,
    pytest.mark.contract,
]

SERVER_NAME = "ns-e2e-contract"
ZONE_NAME = "e2e-contract.test"


@pytest.fixture(autouse=True, scope="module")
def dns_agent_mode(api_client):
    """Dead-pin the dns endpoint unless the runner booted dns-service."""
    if os.environ.get("E2E_PORT_DNS_API"):
        yield "live"
        return
    with dead_agent_endpoints(api_client, 1, ["dns"]):
        yield "dead"


@pytest.fixture()
def dns_server(api_client) -> dict:
    response = api_client.post(
        "/dns/servers/1",
        json={"name": SERVER_NAME, "is_recursive": False, "enabled": True},
    )
    assert response.status_code == 201, response.text
    created = response.json()
    yield created
    api_client.delete(f"/dns/servers/{created['id']}")


def _zone(api_client, server_id: int) -> dict:
    response = api_client.post(
        f"/dns/servers/{server_id}/zones",
        json={"name": ZONE_NAME, "zone_type": "master"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_server_crud_roundtrip_is_persisted_via_get(api_client, dns_server) -> None:
    # a fresh server starts stopped and counts no zones
    assert dns_server["status"] == "stopped"
    assert dns_server["zones_count"] == 0

    listed = api_client.get("/dns/servers/1").json()
    mine = next(s for s in listed if s["id"] == dns_server["id"])
    assert mine["name"] == SERVER_NAME
    assert mine["listening_addresses"] == ["0.0.0.0", "::"]

    patched = api_client.patch(
        f"/dns/servers/{dns_server['id']}", json={"description": "contract probe"}
    )
    assert patched.status_code == 200, patched.text
    detail = api_client.get(f"/dns/servers/detail/{dns_server['id']}")
    assert detail.status_code == 200
    assert detail.json()["description"] == "contract probe"


def test_zone_and_record_crud_roundtrip(api_client, dns_server) -> None:
    zone = _zone(api_client, dns_server["id"])
    # a master zone is born with its auto-generated NS system record
    assert zone["records_count"] == 1
    assert zone["zone_type"] == "master"
    serial_before = zone["serial"]

    record = api_client.post(
        f"/dns/zones/{zone['id']}/records",
        json={"name": "www", "record_type": "A", "content": "192.0.2.10"},
    )
    assert record.status_code == 201, record.text
    record_id = record.json()["id"]

    listed = api_client.get(f"/dns/zones/{zone['id']}/records").json()
    assert any(r["id"] == record_id and r["content"] == "192.0.2.10" for r in listed)

    patched = api_client.patch(
        f"/dns/records/{record_id}", json={"ttl": 120, "content": "192.0.2.11"}
    )
    assert patched.status_code == 200, patched.text
    zone_after = api_client.get(f"/dns/zones/detail/{zone['id']}").json()
    assert zone_after["records_count"] == 2
    assert zone_after["serial"] >= serial_before

    # the auto NS record is system-owned: mutations are refused
    system = next(
        r for r in listed if r.get("is_system") and r["record_type"] == "NS"
    )
    refused = api_client.patch(
        f"/dns/records/{system['id']}", json={"ttl": 60}
    )
    assert refused.status_code == 400, refused.text

    assert api_client.delete(f"/dns/records/{record_id}").status_code == 204
    # deleting the server cascades the zone and its records (ORM
    # delete-orphan), so no explicit zone delete is needed here.


def test_server_apply_deploy_contract(api_client, dns_server, dns_agent_mode) -> None:
    _zone(api_client, dns_server["id"])
    response = api_client.post(f"/dns/servers/{dns_server['id']}/actions/apply")

    if dns_agent_mode == "live":
        # runner booted dns-service: the apply reaches the real agent
        # (compose-internal endpoint) and must succeed.
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "success"
        assert body["action"] == "apply"
        assert body["agent_result"]["success"] is True
        detail = api_client.get(f"/dns/servers/detail/{dns_server['id']}").json()
        assert detail["status"] == "running"
    else:
        # dead endpoint: 502, and the row is flagged error (desired state).
        assert response.status_code == 502, response.text
        assert response.json()["detail"].startswith(
            "Failed to apply DNS config on agent:"
        )
        detail = api_client.get(f"/dns/servers/detail/{dns_server['id']}").json()
        assert detail["status"] == "error"


def test_server_delete_is_observed_via_get(api_client, dns_server) -> None:
    server_id = dns_server["id"]
    assert api_client.delete(f"/dns/servers/{server_id}").status_code == 204
    assert api_client.get(f"/dns/servers/detail/{server_id}").status_code == 404
    listed = api_client.get("/dns/servers/1").json()
    assert all(s["id"] != server_id for s in listed)
