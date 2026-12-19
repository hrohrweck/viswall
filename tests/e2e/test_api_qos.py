"""QoS API contract tests (capability qos, contract tier).

CONTRACT-TIER LABEL: gateway contract only - policy/class CRUD persisted
via GET, HTB default-class materialization, the duplicate-interface 409,
and the apply/stats response behavior the code implements when no agent
is reachable (apply -> queued, stats -> 200 with empty queues). The
firewall-service agent that owns `tc` on the host is never booted here.
Bandwidth enforcement is covered by the vm tier:
vm/test_enforcement_qos.py asserts a measured unshaped-vs-htb-capped
egress delta on a disposable QEMU/KVM VM (manifest.yaml: qos
enforcement: true).
"""
from __future__ import annotations

import pytest

from lib.api_contract import dead_agent_endpoints

pytestmark = [
    pytest.mark.qos,
    pytest.mark.container,
    pytest.mark.contract,
]

POLICY_NAME = "e2e-qos-contract"


@pytest.fixture(autouse=True, scope="module")
def firewall_agent_unreachable(api_client):
    # QoS apply/clear dispatch to the firewall agent (host `tc`): dead
    # loopback for the whole module, including the background tasks the
    # gateway schedules on create/update/delete.
    with dead_agent_endpoints(api_client, 1, ["firewall"]):
        yield


@pytest.fixture()
def policy(api_client) -> dict:
    response = api_client.post(
        "/firewall/qos/1",
        json={
            "name": POLICY_NAME,
            "interface_name": "eth0",
            "algorithm": "cake",
            "download_kbps": 10000,
            "upload_kbps": 5000,
            "enabled": False,
        },
    )
    assert response.status_code == 201, response.text
    created = response.json()
    yield created
    api_client.delete(f"/firewall/qos/1/{created['id']}")


def test_policy_crud_roundtrip_is_persisted_via_get(api_client, policy) -> None:
    assert policy["algorithm"] == "cake"
    assert policy["download_kbps"] == 10000
    assert policy["classes"] == []

    detail = api_client.get(f"/firewall/qos/1/{policy['id']}")
    assert detail.status_code == 200
    assert detail.json()["name"] == POLICY_NAME

    patched = api_client.patch(
        f"/firewall/qos/1/{policy['id']}", json={"upload_kbps": 9999}
    )
    assert patched.status_code == 200, patched.text
    after = api_client.get(f"/firewall/qos/1/{policy['id']}").json()
    assert after["upload_kbps"] == 9999


def test_duplicate_interface_is_rejected_with_409(api_client, policy) -> None:
    response = api_client.post(
        "/firewall/qos/1",
        json={
            "name": f"{POLICY_NAME}-dup",
            "interface_name": "eth0",
            "algorithm": "fq_codel",
            "download_kbps": 1000,
            "upload_kbps": 1000,
            "enabled": False,
        },
    )
    assert response.status_code == 409, response.text


def test_policy_delete_is_observed_via_get(api_client, policy) -> None:
    policy_id = policy["id"]
    assert api_client.delete(f"/firewall/qos/1/{policy_id}").status_code == 204
    assert api_client.get(f"/firewall/qos/1/{policy_id}").status_code == 404


def test_htb_policy_materializes_default_classes(api_client) -> None:
    created = api_client.post(
        "/firewall/qos/1",
        json={
            "name": f"{POLICY_NAME}-htb",
            "interface_name": "eth1",
            "algorithm": "htb",
            "download_kbps": 20000,
            "upload_kbps": 10000,
            "enabled": False,
        },
    )
    assert created.status_code == 201, created.text
    policy = created.json()
    try:
        priorities = sorted(c["priority"] for c in policy["classes"])
        assert priorities == [1, 2, 3]
        high = next(c for c in policy["classes"] if c["priority"] == 1)
        assert high["match_ports"] == [22, 53, 5060, 5061]

        cls = api_client.post(
            f"/firewall/qos/1/{policy['id']}/classes",
            json={
                "name": "e2e-class",
                "priority": 2,
                "min_rate_kbps": 100,
                "max_rate_kbps": 5000,
            },
        )
        assert cls.status_code == 201, cls.text
    finally:
        api_client.delete(f"/firewall/qos/1/{policy['id']}")


def test_classes_rejected_on_non_htb_policy(api_client, policy) -> None:
    response = api_client.post(
        f"/firewall/qos/1/{policy['id']}/classes",
        json={
            "name": "e2e-class",
            "priority": 1,
            "min_rate_kbps": 100,
            "max_rate_kbps": 1000,
        },
    )
    assert response.status_code == 400, response.text


def test_apply_is_queued_and_stats_empty_without_agent(api_client, policy) -> None:
    with dead_agent_endpoints(api_client, 1, ["firewall"]):
        queued = api_client.post(f"/firewall/qos/1/{policy['id']}/apply")
        assert queued.status_code == 200, queued.text
        assert queued.json() == {"status": "queued", "policy_id": policy["id"]}

        stats = api_client.get(f"/firewall/qos/1/{policy['id']}/stats")
        assert stats.status_code == 200, stats.text
        body = stats.json()
        assert body["policy_id"] == policy["id"]
        assert body["queues"] == []
        assert body["algorithm"] == "cake"
