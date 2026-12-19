"""Stack-backed auth bootstrap and agent key handshake tests (capability auth).

Run through the runner: `make e2e CAPABILITIES=auth`. The session-scoped
`bootstrap` fixture performs the whole handshake once (first-admin login,
instance-1 enrollment with a chosen api_key, agent_endpoints PATCH); the
tests here pin each observable of that sequence.

Fail-loud contract: with the E2E_* environment missing, the fixtures
raise BootstrapError and the run goes red - never a skip. Plain offline
runs deselect both stack tiers with `-m "not container and not vm"`
(see README).
"""
from __future__ import annotations

import os
from datetime import datetime

import httpx
import pytest

from lib.bootstrap import (
    DEFAULT_AGENT_ENDPOINTS,
    ensure_instance,
    set_agent_endpoints,
    wait_for_heartbeat,
)


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    assert value, f"{name} is part of the runner contract and must be exported"
    return value


def _last_seen(instance: dict) -> datetime | None:
    value = instance.get("last_seen")
    return datetime.fromisoformat(value) if isinstance(value, str) else None


@pytest.mark.auth
@pytest.mark.container
def test_admin_login_returns_workable_token(bootstrap, api_client) -> None:
    response = api_client.get("/auth/me")
    assert response.status_code == 200, response.text
    me = response.json()
    # The first-boot admin is the superadmin the api-gateway created from
    # ADMIN_USERNAME/ADMIN_PASSWORD while the users table was empty.
    assert me["username"] == _env("E2E_ADMIN_USERNAME")
    assert me["role"] == "superadmin"


@pytest.mark.auth
@pytest.mark.container
def test_instance_1_exists_with_the_chosen_api_key(bootstrap, api_client) -> None:
    assert bootstrap.instance["id"] == 1
    revealed = api_client.get("/instances/1/api-key")
    assert revealed.status_code == 200, revealed.text
    assert revealed.json()["api_key"] == bootstrap.api_key
    # Exactly one instance: the handshake created it and never duplicates.
    listing = api_client.get("/instances").json()
    assert [instance["id"] for instance in listing] == [1]


@pytest.mark.auth
@pytest.mark.container
def test_agent_endpoints_are_patched_and_visible(bootstrap, api_client) -> None:
    fetched = api_client.get("/instances/1")
    assert fetched.status_code == 200, fetched.text
    config = fetched.json()["config"]
    assert config["agent_endpoints"] == DEFAULT_AGENT_ENDPOINTS


@pytest.mark.auth
@pytest.mark.container
def test_heartbeat_flips_status_and_last_seen(bootstrap, api_client) -> None:
    before = api_client.get("/instances/1").json()
    assert before["status"] == "inactive", before

    after = wait_for_heartbeat(bootstrap.api_url, bootstrap.token, 1, bootstrap.api_key)

    assert after["status"] == "active", after
    seen_before = _last_seen(before)
    seen_after = _last_seen(after)
    assert seen_after is not None
    assert seen_before is None or seen_after > seen_before


@pytest.mark.auth
@pytest.mark.container
def test_ensure_instance_and_set_agent_endpoints_are_idempotent(
    bootstrap, api_client
) -> None:
    reused = ensure_instance(bootstrap.api_url, bootstrap.token, bootstrap.api_key)
    assert reused["id"] == bootstrap.instance["id"] == 1
    assert len(api_client.get("/instances").json()) == 1

    updated = set_agent_endpoints(
        bootstrap.api_url, bootstrap.token, 1, DEFAULT_AGENT_ENDPOINTS
    )
    assert updated["config"]["agent_endpoints"] == DEFAULT_AGENT_ENDPOINTS
    assert len(api_client.get("/instances").json()) == 1


@pytest.mark.auth
@pytest.mark.container
def test_heartbeat_with_wrong_api_key_is_rejected(bootstrap, api_client) -> None:
    before = api_client.get("/instances/1").json()
    # The heartbeat route authenticates by the instance api_key itself
    # (agent handshake, no JWT): a wrong key must be a 401 no-op.
    response = httpx.post(
        f"{bootstrap.api_url}/instances/1/heartbeat",
        json={"api_key": "vis_definitely_not_instance_1_key", "status": "active"},
        timeout=10.0,
    )
    assert response.status_code == 401, response.text
    after = api_client.get("/instances/1").json()
    assert after["status"] == before["status"]
    assert after["last_seen"] == before["last_seen"]
