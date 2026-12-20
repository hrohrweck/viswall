"""E2E auth bootstrap: first-admin login, instance-1 enrollment, heartbeat.

The handshake sequence, against routes verified in services/api-gateway:

1. ``POST /auth/login`` with the first-boot admin the api-gateway created
   from ADMIN_USERNAME/ADMIN_PASSWORD while the users table was empty
   (services/api-gateway/bootstrap.py) -> access_token.
2. ``GET /instances``; on a fresh stack it is empty, so ``POST /instances``
   creates EXACTLY ONE instance carrying the chosen api_key (it lands as
   id 1 - the compose agents hardcode INSTANCE_ID=1), and
   ``GET /instances/{id}/api-key`` proves the stored key matches.
3. ``PATCH /instances/{id}`` setting ``config.agent_endpoints``; verified
   by ``GET /instances/{id}``.
4. ``POST /instances/{id}/heartbeat`` with the api_key in the body (agent
   authentication, no JWT) flips status inactive -> active and advances
   last_seen; bounded polling until the flip is observed.

Fail-loud contract: missing or empty credentials, an unreachable API and
unexpected API responses raise BootstrapError. Nothing here skips, returns
None, or hides a missing stack - a run with broken credentials must go
red, never silently pass (the creds-absent skip in tests/post_deploy/
smoke.py is the anti-pattern this module exists to avoid).
"""
from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

REQUEST_TIMEOUT = 10.0
HEARTBEAT_DEADLINE = 15.0
HEARTBEAT_POLL_INTERVAL = 0.25

DEFAULT_INSTANCE_NAME = "e2e-primary"

# Service keys -> agent base URLs, the shape metrics_collector.py and
# utils/agent_client.py read from Instance.config["agent_endpoints"].
# Host-network agents (firewall 8081, vpn 8083, node 8085) are reached via
# host.docker.internal (api-gateway carries the host-gateway extra_host);
# the dns agent is a bridged compose service.
DEFAULT_AGENT_ENDPOINTS = {
    "firewall": "http://host.docker.internal:8081",
    "vpn": "http://host.docker.internal:8083",
    "node": "http://host.docker.internal:8085",
    "dns": "http://dns-service:8082",
}


class BootstrapError(Exception):
    """Missing credentials, unreachable API, or a broken API contract."""


@dataclass(frozen=True)
class BootstrapSession:
    """One completed handshake; what later capability tests build on."""

    api_url: str
    token: str
    instance: dict
    api_key: str


def _client(api_url: str) -> httpx.Client:
    return httpx.Client(base_url=api_url.rstrip("/") + "/", timeout=REQUEST_TIMEOUT)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _request(
    client: httpx.Client,
    method: str,
    path: str,
    *,
    expected: int,
    what: str,
    **kwargs: object,
) -> httpx.Response:
    try:
        response = client.request(method, path, **kwargs)
    except httpx.HTTPError as exc:
        raise BootstrapError(f"{what} failed: {exc}") from exc
    if response.status_code != expected:
        raise BootstrapError(
            f"{what} returned HTTP {response.status_code}: {response.text[:300]}"
        )
    return response


def bootstrap_admin(
    api_url: str,
    username: str | None,
    password: str | None,
    email: str | None = None,
) -> str:
    """Log in the first-boot admin; return the JWT access token.

    Raises BootstrapError on missing/empty credentials (naming the
    E2E_ADMIN_* variables the runner exports) or a rejected login.
    """
    missing = [
        name
        for name, value in (
            ("E2E_ADMIN_USERNAME", username),
            ("E2E_ADMIN_PASSWORD", password),
        )
        if value is None or not str(value).strip()
    ]
    if missing:
        raise BootstrapError(
            f"missing admin credentials: {', '.join(missing)} - the E2E "
            "runner exports these; without them the suite fails loud, "
            "never skips"
        )
    with _client(api_url) as client:
        response = _request(
            client,
            "POST",
            "/auth/login",
            expected=200,
            what="POST /auth/login",
            json={"username": username, "password": password},
        )
        payload = response.json()
    token = payload.get("access_token")
    if not token:
        raise BootstrapError("POST /auth/login returned 200 but no access_token")
    if email and (payload.get("user") or {}).get("email") != email:
        reported = (payload.get("user") or {}).get("email")
        raise BootstrapError(
            f"admin email mismatch: expected {email!r}, stack reports {reported!r}"
        )
    return token


def _reveal_api_key(
    client: httpx.Client, token: str, instance_id: int
) -> str:
    response = _request(
        client,
        "GET",
        f"/instances/{instance_id}/api-key",
        expected=200,
        what=f"GET /instances/{instance_id}/api-key",
        headers=_auth(token),
    )
    key = response.json().get("api_key")
    if not key:
        raise BootstrapError(
            f"GET /instances/{instance_id}/api-key returned no api_key"
        )
    return key


def ensure_instance(
    api_url: str,
    token: str,
    api_key: str,
    *,
    name: str = DEFAULT_INSTANCE_NAME,
    hostname: str = "e2e.invalid",
    capabilities: tuple[str, ...] = (),
) -> dict:
    """Return the stack's single instance, creating it with api_key if absent.

    Creation carries the chosen api_key so the instance lands as id 1 with
    a key the tests (and any booted compose agent) already know. Reuse
    requires exactly one instance, id 1, with the SAME api_key; anything
    else raises BootstrapError.
    """
    if not api_key or not api_key.strip():
        raise BootstrapError("ensure_instance needs a non-empty instance api_key")
    with _client(api_url) as client:
        listing = _request(
            client,
            "GET",
            "/instances",
            expected=200,
            what="GET /instances",
            headers=_auth(token),
        ).json()
        if len(listing) > 1:
            ids = [instance["id"] for instance in listing]
            raise BootstrapError(
                f"expected at most one instance on the E2E stack, found {len(listing)}: {ids}"
            )
        if listing:
            existing = listing[0]
            if existing["id"] != 1:
                raise BootstrapError(
                    f"pre-existing instance has id {existing['id']}, not 1 - "
                    "the compose agents hardcode INSTANCE_ID=1"
                )
            stored = _reveal_api_key(client, token, 1)
            if stored != api_key:
                raise BootstrapError(
                    f"instance 1 exists with a different api_key (stored "
                    f"{stored[:8]}..., expected {api_key[:8]}...)"
                )
            return existing
        created = _request(
            client,
            "POST",
            "/instances",
            expected=201,
            what="POST /instances",
            headers=_auth(token),
            json={
                "name": name,
                "hostname": hostname,
                "capabilities": list(capabilities),
                "api_key": api_key,
            },
        ).json()
        if created.get("id") != 1:
            raise BootstrapError(
                f"fresh stack created instance id {created.get('id')}, not 1 - "
                "a non-empty database is behind this stack"
            )
        stored = _reveal_api_key(client, token, 1)
        if stored != api_key:
            raise BootstrapError(
                "POST /instances ignored the provided api_key "
                "(create_instance must honor InstanceCreate.api_key)"
            )
        return created


def set_agent_endpoints(
    api_url: str, token: str, instance_id: int, endpoints: dict[str, str]
) -> dict:
    """PATCH config.agent_endpoints onto the instance; verify via GET.

    The PATCH replaces the whole config JSON, so the current config is
    read first and merged - other config keys survive.
    """
    with _client(api_url) as client:
        current = _request(
            client,
            "GET",
            f"/instances/{instance_id}",
            expected=200,
            what=f"GET /instances/{instance_id}",
            headers=_auth(token),
        ).json()
        config = dict(current.get("config") or {})
        config["agent_endpoints"] = dict(endpoints)
        _request(
            client,
            "PATCH",
            f"/instances/{instance_id}",
            expected=200,
            what=f"PATCH /instances/{instance_id}",
            headers=_auth(token),
            json={"config": config},
        )
        fetched = _request(
            client,
            "GET",
            f"/instances/{instance_id}",
            expected=200,
            what=f"GET /instances/{instance_id}",
            headers=_auth(token),
        ).json()
        stored = (fetched.get("config") or {}).get("agent_endpoints")
        if stored != dict(endpoints):
            raise BootstrapError(
                f"agent_endpoints not persisted: sent {dict(endpoints)}, "
                f"GET returned {stored}"
            )
        return fetched


def _last_seen(instance: dict) -> datetime | None:
    value = instance.get("last_seen")
    return datetime.fromisoformat(value) if isinstance(value, str) else None


def wait_for_heartbeat(
    api_url: str,
    token: str,
    instance_id: int,
    api_key: str,
    *,
    timeout: float = HEARTBEAT_DEADLINE,
    poll_interval: float = HEARTBEAT_POLL_INTERVAL,
) -> dict:
    """Post an agent heartbeat and wait for the observable flip.

    POST /instances/{id}/heartbeat authenticates with the instance api_key
    in the body (agent handshake, no JWT) and posts status "ok" - the
    real agents' dialect (firewall/vpn) - which the gateway normalizes
    to the instance status "active". Success flips status to "active"
    and advances last_seen; polled with a deadline - no fixed sleeps.
    Returns the instance as observed after the flip.
    """
    deadline = time.monotonic() + timeout
    with _client(api_url) as client:
        before = _request(
            client,
            "GET",
            f"/instances/{instance_id}",
            expected=200,
            what=f"GET /instances/{instance_id}",
            headers=_auth(token),
        ).json()
        before_seen = _last_seen(before)
        ack = _request(
            client,
            "POST",
            f"/instances/{instance_id}/heartbeat",
            expected=200,
            what=f"POST /instances/{instance_id}/heartbeat",
            json={"api_key": api_key, "status": "ok"},
        )
        if ack.json().get("status") != "ok":
            raise BootstrapError(f"heartbeat ack was not ok: {ack.text[:200]}")
        while True:
            instance = _request(
                client,
                "GET",
                f"/instances/{instance_id}",
                expected=200,
                what=f"GET /instances/{instance_id}",
                headers=_auth(token),
            ).json()
            seen = _last_seen(instance)
            if instance.get("status") == "active" and seen is not None and (
                before_seen is None or seen > before_seen
            ):
                return instance
            if time.monotonic() >= deadline:
                raise BootstrapError(
                    f"instance {instance_id} did not flip to active / advance "
                    f"last_seen within {timeout}s (status="
                    f"{instance.get('status')!r})"
                )
            time.sleep(poll_interval)


def _resolve_instance_api_key(env: dict[str, str]) -> str:
    """Instance 1's api key: explicit env var, the run env file (the value
    the compose agents interpolate from INSTANCE_API_KEY), or generated."""
    explicit = env.get("E2E_INSTANCE_API_KEY", "").strip()
    if explicit:
        return explicit
    run_dir = env.get("E2E_RUN_DIR", "").strip()
    if run_dir:
        env_file = Path(run_dir) / "env"
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line.startswith("INSTANCE_API_KEY="):
                    value = line.split("=", 1)[1].strip()
                    if value:
                        return value
    return f"vis_e2e_{secrets.token_hex(16)}"


def bootstrap(env: dict[str, str] | None = None) -> BootstrapSession:
    """Run the full handshake from the E2E_* environment contract.

    Missing E2E_API_URL / E2E_ADMIN_USERNAME / E2E_ADMIN_PASSWORD raise
    BootstrapError (fail loud, never skip).
    """
    source = os.environ if env is None else env
    api_url = source.get("E2E_API_URL", "").strip()
    username = source.get("E2E_ADMIN_USERNAME", "").strip()
    password = source.get("E2E_ADMIN_PASSWORD", "").strip()
    if not api_url:
        raise BootstrapError(
            "missing E2E_API_URL - stack-backed tests run through `make e2e` "
            "(tests/e2e/README.md); plain offline runs use "
            "-m 'not container and not vm'"
        )
    if not username:
        raise BootstrapError(
            "missing E2E_ADMIN_USERNAME - the E2E runner exports it; a run "
            "without it must fail, not skip"
        )
    if not password:
        raise BootstrapError(
            "missing E2E_ADMIN_PASSWORD - the E2E runner exports it; a run "
            "without it must fail, not skip"
        )
    token = bootstrap_admin(
        api_url, username, password, email=source.get("E2E_ADMIN_EMAIL", "").strip() or None
    )
    api_key = _resolve_instance_api_key(source)
    hostname = source.get("E2E_DOMAIN", "").strip() or "e2e.invalid"
    instance = ensure_instance(api_url, token, api_key, hostname=hostname)
    instance = set_agent_endpoints(api_url, token, instance["id"], DEFAULT_AGENT_ENDPOINTS)
    return BootstrapSession(
        api_url=api_url, token=token, instance=instance, api_key=api_key
    )
