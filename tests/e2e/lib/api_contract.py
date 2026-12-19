"""Shared helpers for the per-capability API contract tests (T8-T13).

Three primitives every capability suite builds on:

- ``dead_agent_endpoints(api_client, instance_id, services)``: a context
  manager that points an instance's ``config.agent_endpoints[service]``
  entries at a guaranteed-dead address (loopback port 9 inside the
  api-gateway container - nothing listens there) and restores the
  bootstrap endpoints afterwards. The vm-tier contract tests need this
  twice over:

  1. The default endpoints point at ``host.docker.internal:<agent port>``
     - a REAL agent on the host would turn an "agent unreachable"
     contract assertion into a live dispatch against a production system.
  2. On this workstation the resolver carries ``search webmasters.co.at``
     with a wildcard record, so an unbooted compose service name (or the
     instance api_endpoint fallback) resolves to a public IP that drops
     SYNs: agent dispatches then hang for the full 30s agent timeout
     while pinning DB sessions, which exhausts the gateway's session pool
     and 500s unrelated endpoints. The dead loopback address makes
     unreachability fast AND a property of the test, not of the host.
- ``poll_until``: deadline-bounded polling for an observable state
  change (mirrors lib/bootstrap.py's heartbeat loop; the wait lives here
  in lib/ so the test modules themselves carry no ``time.sleep``).
- ``redis_command``: a minimal RESP client over a raw socket against
  ``E2E_REDIS_URL`` (stdlib only - the e2e venv deliberately has no
  redis-py), used by the metrics suite to flush ``viswall:metrics:*``
  keys and observe the collector rewrite them. ``docker exec redis-cli``
  was the alternative; RESP keeps the tests independent of the docker
  CLI being available inside the pytest process.

Fail loud everywhere: a missing E2E_* variable or a failed PATCH raises,
never skips.
"""
from __future__ import annotations

import os
import socket
import time
from contextlib import contextmanager
from typing import Callable, Iterator, Sequence, TypeVar
from urllib.parse import urlparse

import httpx

# Loopback discard port inside the api-gateway container: connection
# refused, immediately, with no host dependency.
DEAD_AGENT_URL = "http://127.0.0.1:9"

POLL_INTERVAL = 0.5


class ContractTestError(Exception):
    """A broken runner contract or API response during a contract test."""


class PollTimeout(ContractTestError, AssertionError):
    """A deadline passed without the observable state change."""


T = TypeVar("T")


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ContractTestError(
            f"missing {name} - part of the E2E runner contract; stack-backed "
            "tests run through `make e2e` (tests/e2e/README.md)"
        )
    return value


def poll_until(
    probe: Callable[[], T],
    *,
    deadline_seconds: float,
    interval: float = POLL_INTERVAL,
    description: str,
) -> T:
    """Poll ``probe`` until it returns a truthy value; return that value.

    Raises ContractTestError naming ``description`` when the deadline
    passes without the observable state change. No fixed sleeps: the
    interval is the poll cadence, the deadline is the bound.
    """
    deadline = time.monotonic() + deadline_seconds
    last: object = None
    while True:
        last = probe()
        if last:
            return last
        if time.monotonic() >= deadline:
            raise PollTimeout(
                f"{description} not observed within {deadline_seconds}s "
                f"(last observation: {last!r})"
            )
        time.sleep(interval)


@contextmanager
def dead_agent_endpoints(
    api_client: httpx.Client, instance_id: int, services: Sequence[str]
) -> Iterator[dict[str, str]]:
    """Point the given agent endpoint keys at a dead address; restore after.

    PATCHes ``config.agent_endpoints`` so ``<service>`` resolves to
    DEAD_AGENT_URL for the duration of the block, then restores the exact
    endpoints the block started from (other config keys are carried
    through both PATCHes). Fails loud on any non-200 response.
    """
    endpoints = _get_endpoints(api_client, instance_id)
    patched = {**endpoints, **{service: DEAD_AGENT_URL for service in services}}
    _put_endpoints(api_client, instance_id, patched)
    try:
        yield patched
    finally:
        _put_endpoints(api_client, instance_id, endpoints)


def _get_endpoints(api_client: httpx.Client, instance_id: int) -> dict[str, str]:
    response = api_client.get(f"/instances/{instance_id}")
    if response.status_code != 200:
        raise ContractTestError(
            f"GET /instances/{instance_id} returned {response.status_code}: "
            f"{response.text[:200]}"
        )
    return dict((response.json().get("config") or {}).get("agent_endpoints") or {})


def _put_endpoints(
    api_client: httpx.Client,
    instance_id: int,
    after: dict[str, str],
) -> None:
    # The PATCH replaces the whole config JSON, so read-modify-write.
    response = api_client.get(f"/instances/{instance_id}")
    if response.status_code != 200:
        raise ContractTestError(
            f"GET /instances/{instance_id} returned {response.status_code}"
        )
    config = dict(response.json().get("config") or {})
    expected = dict(config)
    expected["agent_endpoints"] = dict(after)
    patch = api_client.patch(
        f"/instances/{instance_id}", json={"config": expected}
    )
    if patch.status_code != 200:
        raise ContractTestError(
            f"PATCH /instances/{instance_id} returned {patch.status_code}: "
            f"{patch.text[:200]}"
        )
    stored = (api_client.get(f"/instances/{instance_id}").json().get("config") or {})
    if (stored.get("agent_endpoints") or {}) != dict(after):
        raise ContractTestError(
            f"agent_endpoints not persisted: expected {dict(after)}, "
            f"GET returned {stored.get('agent_endpoints')}"
        )


# ---------------------------------------------------------------------------
# Minimal RESP client (stdlib only) against E2E_REDIS_URL.
# ---------------------------------------------------------------------------

_REDIS_TIMEOUT = 5.0


def _resp_encode(args: Sequence[str]) -> bytes:
    parts = [f"*{len(args)}\r\n".encode()]
    for arg in args:
        blob = str(arg).encode()
        parts.append(f"${len(blob)}\r\n".encode())
        parts.append(blob)
        parts.append(b"\r\n")
    return b"".join(parts)


def _read_more(sock: socket.socket, buffer: bytearray) -> None:
    chunk = sock.recv(4096)
    if not chunk:
        raise ContractTestError("redis closed the connection mid-reply")
    buffer.extend(chunk)


def _read_line(sock: socket.socket, buffer: bytearray) -> bytes:
    while b"\r\n" not in buffer:
        _read_more(sock, buffer)
    line, _, rest = bytes(buffer).partition(b"\r\n")
    buffer[:] = rest
    return line


def _read_bulk(sock: socket.socket, buffer: bytearray, length: int) -> bytes:
    while len(buffer) < length + 2:
        _read_more(sock, buffer)
    blob = bytes(buffer[:length])
    if buffer[length : length + 2] != b"\r\n":
        raise ContractTestError("malformed RESP bulk terminator")
    del buffer[: length + 2]
    return blob


def _read_reply(sock: socket.socket, buffer: bytearray) -> object:
    line = _read_line(sock, buffer)
    kind, payload = line[:1], line[1:]
    if kind == b"+":
        return payload.decode()
    if kind == b"-":
        raise ContractTestError(f"redis error reply: {payload!r}")
    if kind == b":":
        return int(payload)
    if kind == b"$":
        length = int(payload)
        if length == -1:
            return None
        return _read_bulk(sock, buffer, length).decode()
    if kind == b"*":
        count = int(payload)
        if count == -1:
            return None
        return [_read_reply(sock, buffer) for _ in range(count)]
    raise ContractTestError(f"unknown RESP reply type {kind!r}")


def redis_command(*args: str) -> object:
    """Run one Redis command over RESP against E2E_REDIS_URL; return the reply.

    Example: ``redis_command("KEYS", "viswall:metrics:*")``. No redis-py
    dependency (see module docstring); the URL is part of the runner
    contract and a missing one fails loud.
    """
    url = _require_env("E2E_REDIS_URL")
    parsed = urlparse(url)
    host, port = parsed.hostname or "127.0.0.1", parsed.port or 6379
    with socket.create_connection((host, port), timeout=_REDIS_TIMEOUT) as sock:
        sock.settimeout(_REDIS_TIMEOUT)
        sock.sendall(_resp_encode(args))
        buffer: bytearray = bytearray()
        return _read_reply(sock, buffer)


def flush_metrics_keys() -> list[str]:
    """DEL every ``viswall:metrics:*`` key; return the deleted key names."""
    keys = redis_command("KEYS", "viswall:metrics:*")
    if not keys:
        return []
    deleted = redis_command("DEL", *keys)
    if deleted != len(keys):
        raise ContractTestError(
            f"redis DEL removed {deleted} keys, expected {len(keys)}"
        )
    return keys


def metrics_keys() -> list[str]:
    """The current ``viswall:metrics:*`` key names (KEYS)."""
    keys = redis_command("KEYS", "viswall:metrics:*")
    return list(keys) if keys else []
