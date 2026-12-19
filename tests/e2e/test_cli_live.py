"""Live CLI lane (capability cli): the viswall CLI driven exactly as a user
would, via subprocess against the composed stack.

About four invocations, deliberately not per-command E2E:

1. ``viswall login`` with the runner's admin credentials.
2. ``viswall instances list`` - the E2E instance 1 comes back.
3. ``viswall firewall create`` on the low-risk desired-state surface,
   verified through the authenticated API client.
4. A deliberate auth failure (``login`` with a wrong password) asserting a
   NON-ZERO exit code and meaningful error output; the captured output is
   written into E2E_RUN_DIR artifacts when this test fails.

Isolation: every invocation runs with HOME pointed at a throwaway dir, so
the CLI's token config (``~/.config/viswall/config.yaml`` via Path.home())
is written and read inside the test only - never the developer's real
config - and VISWALL_URL/VISWALL_TOKEN are stripped so config precedence
(flags > env > file) cannot leak ambient shell values into the run.

Fail loud: missing E2E_* contract variables raise BootstrapError at fixture
or test setup - never a skip.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lib.bootstrap import BootstrapError

CLI_TIMEOUT = 60.0
AUTH_FAILURE_PASSWORD = "definitely-wrong-password-e2e"
FIREWALL_RULE_NAME = "e2e-cli-live-lane"


def _require(name: str) -> str:
    """Read a runner-contract variable; missing means a broken runner env."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise BootstrapError(
            f"missing {name} - the E2E runner exports it; a run without it "
            "must fail, not skip"
        )
    return value


def _cli_entry() -> list[str]:
    """The `viswall` console script next to the venv python running pytest."""
    # No .resolve(): the venv python symlinks to /usr/bin/python3.12, so
    # resolving would point the CLI lookup at /usr/bin.
    entry = Path(sys.executable).parent / "viswall"
    if not entry.is_file():
        raise BootstrapError(
            f"viswall CLI entry point not found at {entry} - install the CLI "
            "into tests/e2e/.venv (`pip install -e sdk/python -e sdk/cli`)"
        )
    return [str(entry)]


def _cli_env(home: Path) -> dict[str, str]:
    """Subprocess env: throwaway HOME, no ambient VISWALL_* config."""
    env = dict(os.environ)
    env["HOME"] = str(home)
    env.pop("VISWALL_URL", None)
    env.pop("VISWALL_TOKEN", None)
    return env


def _run_cli(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        _cli_entry() + args,
        env=env,
        capture_output=True,
        text=True,
        timeout=CLI_TIMEOUT,
    )


def _dump_artifacts(label: str, proc: subprocess.CompletedProcess[str]) -> None:
    """Persist the captured output of one invocation into the run dir."""
    run_dir = os.environ.get("E2E_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_dir = Path(run_dir) / "cli_live"
    out_dir.mkdir(parents=True, exist_ok=True)
    for stream, text in (("stdout", proc.stdout), ("stderr", proc.stderr)):
        (out_dir / f"{label}.{stream}.txt").write_text(text or "", encoding="utf-8")


@pytest.fixture(scope="module")
def cli_login(tmp_path_factory) -> Path:
    """One throwaway HOME holding a completed `viswall login`.

    Module scope: the config file written there (with the JWT the login
    stored) is exactly what the later list/create invocations read, which
    is the real user flow - login once, then run commands.
    """
    home = tmp_path_factory.mktemp("cli-home")
    proc = _run_cli(
        [
            "login",
            "--url", _require("E2E_BASE_URL"),
            "--username", _require("E2E_ADMIN_USERNAME"),
            "--password", _require("E2E_ADMIN_PASSWORD"),
        ],
        _cli_env(home),
    )
    if proc.returncode != 0:
        _dump_artifacts("login", proc)
        raise BootstrapError(
            f"`viswall login` exited {proc.returncode}: "
            f"{(proc.stdout or '') + (proc.stderr or '')}"
        )
    config = home / ".config" / "viswall" / "config.yaml"
    if not config.is_file():
        raise BootstrapError(
            "viswall login exited 0 but stored no config file at "
            f"{config} - the later commands would have no credentials"
        )
    return home


@pytest.mark.cli
@pytest.mark.container
def test_cli_login_with_admin_credentials_succeeds(tmp_path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    proc = _run_cli(
        [
            "login",
            "--url", _require("E2E_BASE_URL"),
            "--username", _require("E2E_ADMIN_USERNAME"),
            "--password", _require("E2E_ADMIN_PASSWORD"),
        ],
        _cli_env(home),
    )
    assert proc.returncode == 0, f"login failed: {proc.stdout}{proc.stderr}"
    assert "Logged in" in (proc.stdout or ""), proc.stdout
    assert (home / ".config" / "viswall" / "config.yaml").is_file(), (
        "login must store the credentials for later invocations"
    )


@pytest.mark.cli
@pytest.mark.container
def test_cli_instances_list_returns_instance_1(cli_login, bootstrap) -> None:
    proc = _run_cli(["instances", "list", "--format", "json"], _cli_env(cli_login))
    assert proc.returncode == 0, f"list failed: {proc.stdout}{proc.stderr}"
    instances = json.loads(proc.stdout)
    assert isinstance(instances, list) and instances, proc.stdout
    assert any(
        entry["id"] == bootstrap.instance["id"] for entry in instances
    ), f"instance {bootstrap.instance['id']} not in CLI listing: {proc.stdout}"


@pytest.mark.cli
@pytest.mark.container
def test_cli_firewall_create_reaches_desired_state(
    cli_login, bootstrap, api_client
) -> None:
    instance_id = bootstrap.instance["id"]
    proc = _run_cli(
        [
            "firewall", "create",
            "--instance-id", str(instance_id),
            "--name", FIREWALL_RULE_NAME,
            "--action", "accept",
            "--dst-port", "443",
            "--format", "json",
        ],
        _cli_env(cli_login),
    )
    assert proc.returncode == 0, f"create failed: {proc.stdout}{proc.stderr}"
    assert "created" in (proc.stdout or ""), proc.stdout
    listing = api_client.get(f"/firewall/rules/{instance_id}")
    assert listing.status_code == 200, listing.text
    assert any(
        rule["name"] == FIREWALL_RULE_NAME for rule in listing.json()
    ), f"rule not in desired state after CLI create: {listing.text}"


@pytest.mark.cli
@pytest.mark.container
def test_cli_login_with_wrong_password_exits_nonzero(tmp_path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    proc = _run_cli(
        [
            "login",
            "--url", _require("E2E_BASE_URL"),
            "--username", _require("E2E_ADMIN_USERNAME"),
            "--password", AUTH_FAILURE_PASSWORD,
        ],
        _cli_env(home),
    )
    if proc.returncode == 0:
        _dump_artifacts("auth-failure-unexpected-success", proc)
    assert proc.returncode != 0, (
        f"login with a wrong password must exit non-zero; got stdout: {proc.stdout}"
    )
    # The CLI reports through rich Console (stdout); assert on the combined
    # capture so the error is required to exist, not pinned to one stream.
    message = (proc.stdout or "") + (proc.stderr or "")
    assert message.strip(), "auth failure must produce an error message"
    assert "Authentication failed" in message, message
