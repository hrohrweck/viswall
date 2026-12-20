"""Offline unit tests and fail-loud contract checks for lib/bootstrap.py.

No stack required: credential validation fires before any network use,
the rejected-login case runs against an in-process HTTP server answering
in the gateway's real 401 shape, and the fail-loud subprocess check runs
pytest itself with the E2E_* environment stripped. The anti-pattern being
pinned out is smoke.py's creds-absent silent skip: a missing credential
must abort the run, never vanish it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lib.bootstrap import (
    BootstrapError,
    _resolve_instance_api_key,
    bootstrap,
    bootstrap_admin,
    wait_for_heartbeat,
)

E2E_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = E2E_ROOT.parent.parent

# Sources that must never gain a silent-skip pattern on missing
# credentials (the smoke.py anti-pattern). Static scan, same class as
# lib/test_runner_contract.py's no-bare-up check.
NO_SKIP_SOURCES = ("lib/bootstrap.py", "test_auth_bootstrap.py", "conftest.py")
NO_SKIP_PATTERNS = ("pytest.skip", "skipif", "pytest.mark.skip", "importorskip")

# The full runner contract, minus one variable per parametrized case.
FULL_ENV = {
    "E2E_API_URL": "http://127.0.0.1:9/api/v1",
    "E2E_ADMIN_USERNAME": "e2e-admin",
    "E2E_ADMIN_PASSWORD": "throwaway-password",
    "E2E_ADMIN_EMAIL": "e2e-admin@vw-e2e.invalid",
}


class _RejectedLoginHandler(BaseHTTPRequestHandler):
    """Answers POST /api/v1/auth/login exactly like routers/auth.py's 401:
    JSON {"detail": "Invalid username or password"}."""

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        body = json.dumps({"detail": "Invalid username or password"}).encode()
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:  # silence the test run
        return


@pytest.fixture()
def rejected_login_url() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RejectedLoginHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/api/v1"
    server.shutdown()
    server.server_close()


# --------------------------------------------------------------------------
# bootstrap_admin: missing credentials fail loud, before any request.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "username,password",
    [
        (None, "password"),
        ("", "password"),
        ("   ", "password"),
        ("e2e-admin", None),
        ("e2e-admin", ""),
        ("e2e-admin", "   "),
    ],
)
def test_bootstrap_admin_rejects_missing_credentials(
    username: str | None, password: str | None
) -> None:
    with pytest.raises(BootstrapError, match="E2E_ADMIN"):
        bootstrap_admin("http://127.0.0.1:9/api/v1", username, password)


def test_bootstrap_admin_raises_on_rejected_login(rejected_login_url: str) -> None:
    with pytest.raises(BootstrapError, match="401"):
        bootstrap_admin(rejected_login_url, "e2e-admin", "wrong-password")


# --------------------------------------------------------------------------
# wait_for_heartbeat: the POST body must be the agents' real dialect "ok".
# --------------------------------------------------------------------------


class _HeartbeatGatewayHandler(BaseHTTPRequestHandler):
    """Fake gateway for the heartbeat handshake.

    GET /instances/1 reports status "inactive" + last_seen null until the
    heartbeat POST arrives, then "active" + a fresh ISO last_seen (the
    gateway normalizes the agents' "ok" to its own "active"). The POST
    body is recorded on the server so the test can pin its exact shape;
    the POST is answered with the gateway's real ack
    {"status": "ok", "config_version": 1}.
    """

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        self.server.heartbeat_bodies.append(body)
        payload = json.dumps({"status": "ok", "config_version": 1}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        if self.server.heartbeat_bodies:
            payload = {
                "status": "active",
                "last_seen": datetime.now(timezone.utc).isoformat(),
            }
        else:
            payload = {"status": "inactive", "last_seen": None}
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:  # silence the test run
        return


@pytest.fixture()
def heartbeat_gateway() -> tuple[str, list[dict]]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HeartbeatGatewayHandler)
    server.heartbeat_bodies = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield (
        f"http://127.0.0.1:{server.server_address[1]}/api/v1",
        server.heartbeat_bodies,
    )
    server.shutdown()
    server.server_close()


def test_heartbeat_posts_the_agent_dialect_ok(
    heartbeat_gateway: tuple[str, list[dict]],
) -> None:
    """Pin the real agents' heartbeat dialect: the handshake must post
    {"api_key": ..., "status": "ok"} - what the firewall/vpn agents send -
    not the gateway's normalized "active"."""
    api_url, bodies = heartbeat_gateway
    key = "vis_e2e_pin_ok"
    instance = wait_for_heartbeat(api_url, "not-a-jwt", 1, key, timeout=5.0)
    assert instance["status"] == "active"
    assert instance["last_seen"] is not None
    assert bodies == [{"api_key": key, "status": "ok"}]


# --------------------------------------------------------------------------
# bootstrap(env): the E2E_* contract, named per missing variable.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "missing", ["E2E_API_URL", "E2E_ADMIN_USERNAME", "E2E_ADMIN_PASSWORD"]
)
def test_bootstrap_names_the_missing_environment_variable(missing: str) -> None:
    env = {key: value for key, value in FULL_ENV.items() if key != missing}
    with pytest.raises(BootstrapError, match=missing):
        bootstrap(env)


# --------------------------------------------------------------------------
# _resolve_instance_api_key: E2E_INSTANCE_API_KEY, run env file, generated.
# --------------------------------------------------------------------------


def test_instance_api_key_prefers_explicit_env() -> None:
    assert (
        _resolve_instance_api_key({"E2E_INSTANCE_API_KEY": "vis_explicit"})
        == "vis_explicit"
    )


def test_instance_api_key_reads_the_run_env_file(tmp_path: Path) -> None:
    (tmp_path / "env").write_text(
        "DB_PASSWORD=x\nINSTANCE_API_KEY=vis_from_run_env\n", encoding="utf-8"
    )
    assert _resolve_instance_api_key({"E2E_RUN_DIR": str(tmp_path)}) == (
        "vis_from_run_env"
    )


def test_instance_api_key_generates_when_nothing_is_known() -> None:
    key = _resolve_instance_api_key({})
    assert key.startswith("vis_")
    assert len(key) > 20


# --------------------------------------------------------------------------
# Fail-loud: a pytest invocation without the stack env fails, never skips.
# --------------------------------------------------------------------------


def test_missing_credentials_fail_loud_in_subprocess() -> None:
    """pytest on the stack-backed auth tests, E2E_* stripped: non-zero exit,
    BootstrapError in the output, and nothing skipped."""
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/e2e/test_auth_bootstrap.py",
            "-q",
            "--no-header",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", "/nonexistent"),
        },
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode != 0, combined
    assert "BootstrapError" in combined, combined
    assert "skipped" not in combined, combined


# --------------------------------------------------------------------------
# Static scan: no silent-skip patterns in the bootstrap sources.
# --------------------------------------------------------------------------


def test_no_skip_patterns_in_bootstrap_sources() -> None:
    for name in NO_SKIP_SOURCES:
        text = (E2E_ROOT / name).read_text(encoding="utf-8")
        for pattern in NO_SKIP_PATTERNS:
            assert pattern not in text, (
                f"{name} contains {pattern!r}: missing credentials must "
                "fail loud (BootstrapError), never skip"
            )
