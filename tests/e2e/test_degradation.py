"""Cheap deterministic degradation-contract tests (container tier).

Three graceful-degradation contracts, each grounded in the gateway code:

1. Node agent unreachable: GET /api/v1/network/interfaces/{id}/live catches
   AgentConnectionError and answers 503 (routers/network.py live_interfaces).
2. Redis down: auth is Postgres + JWT only (routers/auth.py,
   shared/security.py) and never touches Redis, so gateway health, login and
   authenticated reads still work. Redis is restarted and polled back to
   PONG before the test returns.
3. Agent-down sentinel: GET /api/v1/firewall/status/{id} answers 200 with
   {"status": "unreachable"} instead of 502 when the firewall agent cannot be
   reached (routers/firewall.py get_firewall_agent_status).

Every endpoint mutation is restored in finally so later tests in the same
stack session see the original agent_endpoints; Redis is restarted in a
finally so a failed assertion cannot leave the ephemeral stack broken.
"""
from __future__ import annotations

import os
import subprocess
import time
from contextlib import contextmanager

import httpx
import pytest

from lib.bootstrap import (
    DEFAULT_AGENT_ENDPOINTS,
    REQUEST_TIMEOUT,
    BootstrapError,
    set_agent_endpoints,
)

# 127.0.0.1:9 (discard) inside the gateway container refuses the connection
# immediately - no timeout wait.
UNREACHABLE_ENDPOINT = "http://127.0.0.1:9"
RECOVERY_DEADLINE = 30.0
POLL_INTERVAL = 0.25


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise BootstrapError(f"missing {name} - the E2E runner exports it")
    return value


@contextmanager
def _override_agent_endpoint(bootstrap, api_client, service: str, endpoint: str):
    """Patch one agent endpoint and restore the original config in finally."""
    response = api_client.get("/instances/1")
    assert response.status_code == 200, response.text
    original = dict(
        (response.json().get("config") or {}).get("agent_endpoints")
        or DEFAULT_AGENT_ENDPOINTS
    )
    patched = dict(original)
    patched[service] = endpoint
    try:
        set_agent_endpoints(bootstrap.api_url, bootstrap.token, 1, patched)
        yield patched
    finally:
        set_agent_endpoints(bootstrap.api_url, bootstrap.token, 1, original)


def _docker(*args: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout
    )


def _redis_container(stack_id: str) -> str:
    result = _docker(
        "ps",
        "-q",
        "--filter",
        f"label=com.docker.compose.project={stack_id}",
        "--filter",
        "label=com.docker.compose.service=redis",
    )
    assert result.returncode == 0, f"docker ps failed: {result.stderr}"
    ids = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    assert len(ids) == 1, (
        f"expected exactly one redis container for compose project {stack_id}, "
        f"got {ids}"
    )
    return ids[0]


def _redis_ping_ok(container_id: str) -> bool:
    try:
        result = _docker("exec", container_id, "redis-cli", "ping", timeout=5.0)
    except (subprocess.SubprocessError, OSError):
        return False
    return result.returncode == 0 and result.stdout.strip() == "PONG"


def _wait_redis_recovered(container_id: str) -> None:
    deadline = time.monotonic() + RECOVERY_DEADLINE
    while time.monotonic() < deadline:
        if _redis_ping_ok(container_id):
            return
        time.sleep(POLL_INTERVAL)
    raise AssertionError(
        f"redis container {container_id} did not answer redis-cli ping PONG "
        f"within {RECOVERY_DEADLINE}s"
    )


@pytest.mark.container
def test_node_agent_unreachable_returns_503(api_client, bootstrap) -> None:
    with _override_agent_endpoint(
        bootstrap, api_client, "node", UNREACHABLE_ENDPOINT
    ):
        response = api_client.get("/network/interfaces/1/live")
    assert response.status_code == 503, response.text
    assert "Node agent unreachable" in response.json().get("detail", "")


@pytest.mark.container
def test_redis_down_gateway_auth_degrade_and_recover(bootstrap, api_client) -> None:
    stack_id = _env("E2E_STACK_ID")
    base_url = _env("E2E_BASE_URL").rstrip("/")
    api_url = _env("E2E_API_URL").rstrip("/")
    username = _env("E2E_ADMIN_USERNAME")
    password = _env("E2E_ADMIN_PASSWORD")
    redis_id = _redis_container(stack_id)

    stop_attempted = False
    try:
        stop_attempted = True
        stopped = _docker("stop", redis_id)
        assert stopped.returncode == 0, f"docker stop {redis_id} failed: {stopped.stderr}"

        health = httpx.get(f"{base_url}/health", timeout=REQUEST_TIMEOUT)
        assert health.status_code == 200, health.text
        assert health.json().get("status") == "healthy"

        login = httpx.post(
            f"{api_url}/auth/login",
            json={"username": username, "password": password},
            timeout=REQUEST_TIMEOUT,
        )
        assert login.status_code == 200, login.text
        token = login.json().get("access_token")
        assert token, login.text

        me = httpx.get(
            f"{api_url}/auth/me",
            headers={"Authorization": f"Bearer {token}"},
            timeout=REQUEST_TIMEOUT,
        )
        assert me.status_code == 200, me.text
        assert me.json().get("username") == username

        instances = httpx.get(
            f"{api_url}/instances",
            headers={"Authorization": f"Bearer {token}"},
            timeout=REQUEST_TIMEOUT,
        )
        assert instances.status_code == 200, instances.text
    finally:
        if stop_attempted:
            started = _docker("start", redis_id)
            assert started.returncode == 0, (
                f"docker start {redis_id} failed: {started.stderr}"
            )
            _wait_redis_recovered(redis_id)

            health = httpx.get(f"{base_url}/health", timeout=REQUEST_TIMEOUT)
            assert health.status_code == 200, health.text
            login = httpx.post(
                f"{api_url}/auth/login",
                json={"username": username, "password": password},
                timeout=REQUEST_TIMEOUT,
            )
            assert login.status_code == 200, login.text
            assert login.json().get("access_token"), login.text


@pytest.mark.container
def test_agent_down_firewall_status_returns_unreachable_sentinel(
    api_client, bootstrap
) -> None:
    with _override_agent_endpoint(
        bootstrap, api_client, "firewall", UNREACHABLE_ENDPOINT
    ):
        response = api_client.get("/firewall/status/1")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "unreachable"}
