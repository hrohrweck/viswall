# allow: SIZE_OK — one pinned contract suite over shared helpers (static
# scan, plan runner, junit fixture): every test pins the same runner from a
# different angle; splitting would duplicate the helpers.
"""Contract tests for the E2E runner harness.

Pinned contract, written red-first against run_e2e.sh, lib/env_gen.py and
lib/run_config.py:

1. Static scan: no executable file under tests/e2e/ and no root Makefile
   contains a compose ``up`` that does not name services explicitly.
   Only files that can execute a command are scanned (.sh/.py/Makefile);
   prose (.md) may describe the forbidden shape without matching it.
2. Dry run: ``run_e2e.sh --plan`` (and E2E_PLAN=1) resolves and prints the
   full config — per-run project name, unique subnets, explicit service
   list, the compose up command carrying the service names, and the pytest
   selection — and exits 0 without touching docker.
3. env_gen unit checks: a smoke-equivalent environment (every required
   compose variable, METRICS_INTERVAL=2, generated admin credentials) that
   is unique across two runs and rotates subnets when they are taken.
4. run_config unit checks: smoke selects the default container-tier stack
   and ``-m container``; capability lists select base services plus the
   manifest services; vm-tier capabilities boot the base platform only
   (their forbidden agent services never start) and add ``-m container``
   so only contract-tier tests run, with a note referencing the vm-tier
   plan; gap capabilities (dhcp) are refused with a named error.
5. E2E_TIER=vm selection: vm-tier capabilities boot the base platform and
   run ``--capabilities <caps> -m vm`` with a note naming the VM factory
   and the one-VM-at-a-time resource rule; no capabilities runs every
   vm-marked test; container-tier, docs and smoke selections are refused
   with named errors (they would collect nothing); gap and unknown
   capabilities and unknown tiers are refused the same way as at the
   container tier.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
E2E_ROOT = Path(__file__).resolve().parents[1]
RUNNER = E2E_ROOT / "run_e2e.sh"

DEFAULT_SMOKE_SERVICES = {
    "postgres",
    "redis",
    "api-gateway",
    "web-ui",
    "nginx",
    "fake-ollama",
}


# --------------------------------------------------------------------------
# 1. Static scan: every compose `up` names its services explicitly.
# --------------------------------------------------------------------------

_SKIP_PARTS = {".venv", "runs", "__pycache__", ".pytest_cache"}


def _scanned_files() -> list[Path]:
    files = [REPO_ROOT / "Makefile"]
    for pattern in ("*.sh", "*.py"):
        files.extend(sorted(E2E_ROOT.rglob(pattern)))
    return [
        f
        for f in files
        if f.is_file() and not (_SKIP_PARTS & set(f.parts))
    ]


def _logical_lines(text: str) -> list[str]:
    """Join backslash continuations so multi-line compose commands scan as one."""
    joined: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        joined.append(buffer + line)
        buffer = ""
    if buffer:
        joined.append(buffer)
    return joined


def _up_without_services(line: str) -> bool:
    # ${COMPOSE[@]} invocations count too: the runner's up lines go through
    # the compose array, not the literal "docker compose" text.
    if not (re.search(r"docker\s+compose\b", line) or "COMPOSE[@]" in line):
        return False
    tokens = line.split()
    if "up" not in tokens:
        return False
    rest = tokens[tokens.index("up") + 1 :]
    return not rest or all(token.startswith("-") for token in rest)


def test_runner_and_makefile_exist() -> None:
    assert RUNNER.is_file(), "tests/e2e/run_e2e.sh is missing"
    assert os.access(RUNNER, os.X_OK), "run_e2e.sh must be executable"


def test_makefile_has_e2e_target() -> None:
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert re.search(r"^e2e:", makefile, re.M), "no `e2e` target in root Makefile"
    assert re.search(r"^\.PHONY:.*\be2e\b", makefile, re.M), "e2e must be .PHONY"
    assert "tests/e2e/run_e2e.sh" in makefile, "e2e target must call the runner"


def test_no_bare_compose_up_anywhere() -> None:
    offenders = [
        f"{path}:{line}"
        for path in _scanned_files()
        for line in _logical_lines(path.read_text(encoding="utf-8"))
        if _up_without_services(line)
    ]
    assert not offenders, (
        "compose up without an explicit service list (bare up) found in: "
        + "; ".join(offenders)
    )


# --------------------------------------------------------------------------
# 2. Dry run: run_e2e.sh --plan
# --------------------------------------------------------------------------


def _run_plan(
    capabilities: str | None = None,
    plan_env: str = "0",
    tier: str | None = None,
) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", "/nonexistent"),
        "E2E_PLAN": plan_env,
    }
    if capabilities is not None:
        env["CAPABILITIES"] = capabilities
    if tier is not None:
        env["E2E_TIER"] = tier
    return subprocess.run(
        [str(RUNNER), "--plan"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _compose_up_line(stdout: str) -> str:
    for line in stdout.splitlines():
        if "docker compose" in line and re.search(r"\bup\s+-d\b", line):
            return line
    pytest.fail(f"no compose up command in --plan output:\n{stdout}")


def _services_after_up(up_line: str) -> list[str]:
    tail = up_line[up_line.index(" up ") :].split()
    return [token for token in tail[1:] if not token.startswith("-")]


def test_plan_resolves_smoke_defaults() -> None:
    proc = _run_plan()
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert re.search(r"COMPOSE_PROJECT_NAME=vw-e2e-[0-9a-z-]+", out), out
    assert re.search(r"VISWALL_V4_SUBNET=172\.\d+\.\d+\.0/24", out), out
    assert re.search(r"IPV6_SUBNET=fd00:[0-9a-f:]+/64", out), out
    # the explicit service list (own line and inside the compose up command)
    up = _compose_up_line(out)
    assert DEFAULT_SMOKE_SERVICES <= set(_services_after_up(up)), out
    # never a bare up: the up tail carries real service names, not just flags
    assert _services_after_up(up), up


def test_plan_env_variable_mode() -> None:
    proc = _run_plan(plan_env="1")
    assert proc.returncode == 0, proc.stderr
    assert "vw-e2e-" in proc.stdout


def test_plan_capability_selection() -> None:
    proc = _run_plan("auth,dns")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    up = _compose_up_line(out)
    assert set(_services_after_up(up)) == {
        "postgres",
        "redis",
        "api-gateway",
        "fake-ollama",
        "dns-service",
    }, out
    assert "--capabilities auth,dns" in out, out


def test_plan_vm_tier_capability_runs_contract_tier_only() -> None:
    proc = _run_plan("firewall")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    up = _compose_up_line(out)
    # base platform only: the forbidden firewall-service agent never boots
    assert set(_services_after_up(up)) == {
        "postgres",
        "redis",
        "api-gateway",
        "fake-ollama",
    }, out
    assert "--capabilities firewall -m container" in out, out
    # the vm-marker exclusion is called out, pointing at the vm-tier plan
    combined = proc.stderr + proc.stdout
    assert "vm marker" in combined.lower(), combined
    assert "vm-tier-feasibility" in combined, combined


def test_plan_refuses_vm_tier_gap_capability() -> None:
    proc = _run_plan("dhcp")
    assert proc.returncode != 0
    combined = (proc.stderr + proc.stdout).lower()
    assert "gap" in combined


# --------------------------------------------------------------------------
# 3. env_gen: unique, complete, shell-safe per-run environment.
# --------------------------------------------------------------------------


def test_env_gen_two_runs_are_unique() -> None:
    from lib.env_gen import generate_run_env, new_run_id

    first = generate_run_env(new_run_id())
    second = generate_run_env(new_run_id())
    for key in (
        "COMPOSE_PROJECT_NAME",
        "VISWALL_V4_SUBNET",
        "IPV6_SUBNET",
        "DB_PASSWORD",
        "JWT_SECRET_KEY",
        "ADMIN_PASSWORD",
        "DOMAIN",
        "MAIL_DATA_VOLUME",
    ):
        assert first[key] != second[key], key


def test_env_gen_smoke_equivalent_env() -> None:
    from lib.env_gen import generate_run_env, new_run_id

    env = generate_run_env(new_run_id())
    assert env["COMPOSE_PROJECT_NAME"].startswith("vw-e2e-")
    assert re.fullmatch(r"[a-z0-9][a-z0-9_-]*", env["COMPOSE_PROJECT_NAME"])
    assert env["METRICS_INTERVAL"] == "2"
    assert env["ADMIN_USERNAME"]
    assert len(env["ADMIN_PASSWORD"]) >= 12
    assert "@" in env["ADMIN_EMAIL"]
    for key in (
        "DB_PASSWORD",
        "JWT_SECRET_KEY",
        "CORS_ORIGINS",
        "DOMAIN",
        "LETSENCRYPT_EMAIL",
        "GRAFANA_PASSWORD",
        "LETSENCRYPT_LIVE",
        "INSTANCE_API_KEY",
        "MAIL_DATA_VOLUME",
        "DNS_PUBLISH_ADDR",
        "DNS_PUBLISH_PORT",
    ):
        assert env[key], f"missing {key}"
    assert env["CORS_ORIGINS"] == f"https://{env['DOMAIN']}"
    # never the shared defaults another stack on the host may already use
    assert env["VISWALL_V4_SUBNET"] != "172.30.99.0/24"
    assert env["IPV6_SUBNET"] != "fd00:42::/64"
    # every value is env-file and bash-source safe (no spaces/quotes/parens)
    for key, value in env.items():
        assert re.fullmatch(r"[A-Za-z0-9:/._@-]+", value), f"unsafe value for {key}: {value!r}"


def test_env_gen_avoid_rotates_subnets() -> None:
    from lib.env_gen import generate_run_env, new_run_id

    run_id = new_run_id()
    first = generate_run_env(run_id)
    second = generate_run_env(
        run_id,
        avoid_subnets=(first["VISWALL_V4_SUBNET"], first["IPV6_SUBNET"]),
    )
    assert second["VISWALL_V4_SUBNET"] != first["VISWALL_V4_SUBNET"]
    assert second["IPV6_SUBNET"] != first["IPV6_SUBNET"]
    assert second["COMPOSE_PROJECT_NAME"] == first["COMPOSE_PROJECT_NAME"]


# --------------------------------------------------------------------------
# 5. junit_summary: junit.xml → pytest counts + surfaces-exercised report.
# --------------------------------------------------------------------------

_JUNIT_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?><testsuites>
<testsuite name="pytest" errors="0" failures="1" skipped="0" tests="3" time="0.1">
<testcase classname="test_auth_bootstrap" name="test_admin_login_returns_workable_token" time="0.01"/>
<testcase classname="test_web_playwright" name="test_real_stack_web_lane" time="0.02">
<failure message="assert 502 == 200">boom</failure></testcase>
<testcase classname="lib.test_manifest" name="test_service_names" time="0.03"/>
</testsuite></testsuites>"""


def test_junit_summary_counts_and_surfaces(tmp_path: Path) -> None:
    from reporting.junit_summary import main, summarize

    junit = tmp_path / "junit.xml"
    junit.write_text(_JUNIT_TEMPLATE, encoding="utf-8")
    counts, surfaces = summarize(junit)
    assert "2 passed, 1 failed, 0 errors, 0 skipped" in counts
    assert surfaces == {
        "auth": {"container": 1},
        "web": {"container": 1},
    }
    rc = main(
        [
            "junit_summary.py",
            str(tmp_path),
            str(junit),
            "stack: vw-e2e-x @ abc1234 (image source: source)",
        ]
    )
    assert rc == 0
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "surfaces exercised: auth: container=1; web: container=1" in report
    assert "stack: vw-e2e-x @ abc1234" in report
    assert "1 failed" in report


def test_junit_summary_without_junit(tmp_path: Path) -> None:
    from reporting.junit_summary import summarize

    counts, surfaces = summarize(None)
    assert "0 passed, 0 failed" in counts
    assert surfaces == {}


# --------------------------------------------------------------------------
# run_config unit checks (see module docstring section 4)
# --------------------------------------------------------------------------


def test_run_config_smoke_selection() -> None:
    from lib.run_config import Selection, select

    result = select("smoke")
    assert isinstance(result, Selection)
    assert set(result.services) == DEFAULT_SMOKE_SERVICES
    assert result.pytest_args == ("-m", "container")


def test_run_config_capability_selection() -> None:
    from lib.run_config import select

    result = select("auth,dns")
    assert set(result.services) == {
        "postgres",
        "redis",
        "api-gateway",
        "fake-ollama",
        "dns-service",
    }
    assert result.pytest_args == ("--capabilities", "auth,dns")


def test_run_config_docs_only_needs_no_stack() -> None:
    from lib.run_config import select

    assert select("docs").services == ()


def test_run_config_vm_tier_selects_contract_tier() -> None:
    from lib.run_config import select

    result = select("auth,firewall")
    # forbidden agent services of vm-tier capabilities never boot
    assert set(result.services) == {
        "postgres",
        "redis",
        "api-gateway",
        "fake-ollama",
    }
    assert result.pytest_args == ("--capabilities", "auth,firewall", "-m", "container")
    assert result.notes and "vm marker" in " ".join(result.notes).lower()
    assert "vm-tier-feasibility" in " ".join(result.notes)


def test_run_config_vm_tier_capability_without_agents() -> None:
    from lib.run_config import select

    # qos lists only the forbidden firewall-service: base platform remains
    for cap in ("qos", "vpn", "nat"):
        assert set(select(cap).services) == {
            "postgres",
            "redis",
            "api-gateway",
            "fake-ollama",
        }, cap


def test_run_config_refuses_vm_tier_gap() -> None:
    from lib.run_config import RunnerTierError, select

    with pytest.raises(RunnerTierError, match="dhcp.*gap|gap.*dhcp"):
        select("dhcp")


def test_run_config_rejects_unknown_capability() -> None:
    from lib.run_config import RunnerCapabilityError, select

    with pytest.raises(RunnerCapabilityError, match="nope"):
        select("nope")


# --------------------------------------------------------------------------
# E2E_TIER=vm selection (see module docstring section 5)
# --------------------------------------------------------------------------

BASE_PLATFORM = {
    "postgres",
    "redis",
    "api-gateway",
    "fake-ollama",
}


def test_run_config_vm_tier_selection() -> None:
    from lib.run_config import select

    result = select("firewall", tier="vm")
    assert set(result.services) == BASE_PLATFORM
    assert result.pytest_args == ("--capabilities", "firewall", "-m", "vm")
    notes = " ".join(result.notes)
    assert "vm_factory" in notes, notes
    assert "one VM at a time" in notes, notes


def test_run_config_vm_tier_multiple_caps() -> None:
    from lib.run_config import select

    result = select("firewall,qos,vpn", tier="vm")
    # qos/vpn list only forbidden agent services: base platform remains
    assert set(result.services) == BASE_PLATFORM
    assert result.pytest_args == (
        "--capabilities", "firewall,qos,vpn", "-m", "vm",
    )


def test_run_config_vm_tier_all_vm_tests() -> None:
    from lib.run_config import select

    result = select("", tier="vm")
    assert set(result.services) == BASE_PLATFORM
    assert result.pytest_args == ("-m", "vm")
    assert result.notes


def test_run_config_vm_tier_rejects_container_capability() -> None:
    from lib.run_config import RunnerTierError, select

    with pytest.raises(RunnerTierError, match="auth.*not vm-tier"):
        select("auth", tier="vm")
    with pytest.raises(RunnerTierError, match="auth.*not vm-tier"):
        select("auth,firewall", tier="vm")


def test_run_config_vm_tier_rejects_docs() -> None:
    from lib.run_config import RunnerTierError, select

    with pytest.raises(RunnerTierError, match="docs.*not vm-tier"):
        select("docs", tier="vm")


def test_run_config_vm_tier_rejects_smoke() -> None:
    from lib.run_config import RunnerTierError, select

    with pytest.raises(RunnerTierError, match="smoke"):
        select("smoke", tier="vm")


def test_run_config_vm_tier_gap_still_refused() -> None:
    from lib.run_config import RunnerTierError, select

    with pytest.raises(RunnerTierError, match="dhcp.*gap|gap.*dhcp"):
        select("dhcp", tier="vm")


def test_run_config_rejects_unknown_tier() -> None:
    from lib.run_config import RunnerTierError, select

    with pytest.raises(RunnerTierError, match="unknown E2E_TIER"):
        select("firewall", tier="bogus")


def test_plan_vm_tier_selection() -> None:
    proc = _run_plan("firewall", tier="vm")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    up = _compose_up_line(out)
    # base platform only — the agent under test lives in a QEMU VM, not compose
    assert set(_services_after_up(up)) == BASE_PLATFORM, out
    assert "--capabilities firewall -m vm" in out, out
    combined = proc.stderr + proc.stdout
    assert "vm_factory" in combined, combined
    assert "one VM at a time" in combined, combined


def test_plan_vm_tier_no_capabilities() -> None:
    proc = _run_plan(tier="vm")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    up = _compose_up_line(out)
    assert set(_services_after_up(up)) == BASE_PLATFORM, out
    assert "-m vm" in out, out


def test_plan_vm_tier_refuses_container_capability() -> None:
    proc = _run_plan("auth", tier="vm")
    assert proc.returncode != 0
    combined = (proc.stderr + proc.stdout).lower()
    assert "not vm-tier" in combined, combined
