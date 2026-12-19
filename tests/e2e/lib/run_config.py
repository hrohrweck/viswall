"""Capability selection for the E2E runner (run_e2e.sh).

Single owner of the answer to "which compose services must boot, and which
pytest arguments run, for a CAPABILITIES value (at an E2E_TIER)". run_e2e.sh
shells out to ``run_config.py select --capabilities … --tier …`` instead of
re-deriving it in bash.

Rules:
- ``smoke`` (and the empty default) boots the default container-tier stack
  (base platform + web-ui + nginx) and runs the container-tier tests with
  ``-m container``.
- A capability list boots the base platform plus the union of the manifest
  services of those capabilities, and runs ``--capabilities <list>``.
- The base platform (postgres, redis, api-gateway, fake-ollama) backs every
  non-docs run: the gateway needs the database, redis and the deterministic
  OLLAMA stub.
- E2E_TIER (default ``container``): vm-tier capabilities (privileged
  host-network agents: firewall, nat, vpn, qos, dhcp) boot the container
  tier only: their manifest agent services are never started
  (FORBIDDEN_SERVICES) and their selection adds ``-m container`` so ONLY
  their container-tier contract tests run — the enforcement tests
  (``vm`` marker) are excluded from the container tier (see
  docs/vm-tier-feasibility.md). A vm-tier capability that is a scope gap
  with no runtime (dhcp) is still refused: there is nothing to boot and no
  container-tier test to run.
- E2E_TIER=vm selects the VM enforcement tier instead: vm-tier
  capabilities boot the base platform only (the agents under test live in
  disposable QEMU/KVM VMs booted per test by tests/e2e/vm/vm_factory.py,
  never in compose) and run ``--capabilities <caps> -m vm``. With no
  CAPABILITIES, every vm-marked test runs (``-m vm``). Container-tier and
  docs capabilities are refused with a named error: they have no vm-tier
  tests, so selecting them at this tier would collect nothing.
- A docs-only run needs no stack at all.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

E2E_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = E2E_ROOT.parent.parent
# Script mode (`python tests/e2e/lib/run_config.py`) starts with lib/ on
# sys.path; tests/e2e must come first for the `lib` package to resolve.
sys.path.insert(0, str(E2E_ROOT))

from lib.manifest import (  # noqa: E402  (sys.path set up above)
    KNOWN_CAPABILITIES,
    load_manifest,
    validate_manifest,
)

BASE_SERVICES: tuple[str, ...] = (
    "postgres",
    "redis",
    "api-gateway",
    "fake-ollama",
)
DEFAULT_SMOKE_SERVICES: tuple[str, ...] = BASE_SERVICES + ("web-ui", "nginx")
SMOKE = "smoke"
# Never booted by this runner, whatever the manifest says.
FORBIDDEN_SERVICES: frozenset[str] = frozenset(
    {"firewall-service", "vpn-service", "node-agent"}
)


class RunnerSelectionError(Exception):
    """Base class for selection failures."""


class RunnerCapabilityError(RunnerSelectionError):
    """A capability name outside the manifest's known set."""


class RunnerTierError(RunnerSelectionError):
    """A capability or tier combination this runner cannot select."""


#: The two stack tiers the runner understands. ``docs`` is a capability
#: tier, not a runner tier (a docs-only run boots no stack either way).
TIERS: tuple[str, ...] = ("container", "vm")

VM_TIER_NOTE = (
    "E2E_TIER=vm: vm-tier enforcement tests run against a disposable "
    "QEMU/KVM VM booted per pytest session by tests/e2e/vm/vm_factory.py "
    "(T15; one session, one VM, destroyed on teardown); services are the "
    "base platform only — the privileged agents never boot in compose. "
    "Resources: run one VM at a time (self-test: "
    "tests/e2e/vm/factory_selftest.py)."
)


@dataclass(frozen=True)
class Selection:
    capabilities: tuple[str, ...]  # () for the smoke default
    services: tuple[str, ...]
    pytest_args: tuple[str, ...]
    notes: tuple[str, ...] = ()  # runner-facing caveats, printed to stderr


def _manifest_capabilities() -> dict:
    capabilities = load_manifest(E2E_ROOT / "manifest.yaml")
    return validate_manifest(
        capabilities,
        E2E_ROOT,
        REPO_ROOT / "deployments" / "docker" / "docker-compose.yml",
    )


def select(capabilities: str, tier: str = "container") -> Selection:
    """Resolve a CAPABILITIES value at an E2E_TIER into services + pytest args."""
    tier = (tier or "container").strip().lower()
    if tier not in TIERS:
        raise RunnerTierError(
            f"unknown E2E_TIER {tier!r}; known: {list(TIERS)}"
        )
    wanted = [part.strip().lower() for part in capabilities.split(",") if part.strip()]
    if not wanted or wanted == [SMOKE]:
        if tier == "vm":
            if wanted == [SMOKE]:
                raise RunnerTierError(
                    "E2E_TIER=vm has no 'smoke' selection; leave CAPABILITIES "
                    "unset to run every vm-marked test, or name vm-tier "
                    "capabilities (firewall, nat, vpn, qos)"
                )
            # every vm-marked test; the base platform backs the gateway
            return Selection((), BASE_SERVICES, ("-m", "vm"), (VM_TIER_NOTE,))
        return Selection((), DEFAULT_SMOKE_SERVICES, ("-m", "container"))

    unknown = sorted(set(wanted) - KNOWN_CAPABILITIES)
    if unknown:
        raise RunnerCapabilityError(
            f"unknown capabilities {unknown}; known: {sorted(KNOWN_CAPABILITIES)}"
        )

    records = _manifest_capabilities()
    gap_caps = [
        name for name in wanted if records[name].tier == "vm" and records[name].gap
    ]
    if gap_caps:
        raise RunnerTierError(
            f"vm-tier capabilities {gap_caps} are scope gaps: no backing "
            "runtime and no tests exist for them at any tier "
            "(see tests/e2e/manifest.yaml)"
        )

    if tier == "vm":
        return _select_vm_tier(wanted, records)
    return _select_container_tier(wanted, records)


def _base_plus_manifest_services(
    wanted: list, records: dict
) -> list:
    """Base platform + non-forbidden manifest services of ``wanted``."""
    services: list[str] = list(BASE_SERVICES)
    for name in wanted:
        for service in records[name].services:
            # vm-tier agent services are dropped by design; the same
            # service from a container-tier capability is still an error.
            if service in FORBIDDEN_SERVICES and records[name].tier == "vm":
                continue
            if service not in services:
                services.append(service)
    forbidden = sorted(set(services) & FORBIDDEN_SERVICES)
    if forbidden:
        raise RunnerSelectionError(
            f"refusing to boot privileged host-network services {forbidden}"
        )
    return services


def _select_container_tier(wanted: list, records: dict) -> Selection:
    services = _base_plus_manifest_services(wanted, records)
    if all(records[name].tier == "docs" for name in wanted):
        services = []

    pytest_args: tuple[str, ...] = ("--capabilities", ",".join(wanted))
    notes: tuple[str, ...] = ()
    vm_caps = [name for name in wanted if records[name].tier == "vm"]
    if vm_caps:
        # vm-marker enforcement tests need the vm tier; -m container keeps
        # this run to the gateway contract tests.
        pytest_args = pytest_args + ("-m", "container")
        notes = (
            "vm-tier capabilities %s: enforcement tests (vm marker) are "
            "excluded - container-tier contract tests only; run them with "
            "E2E_TIER=vm (vm tier plan: tests/e2e/docs/vm-tier-feasibility.md)"
            % ",".join(vm_caps),
        )
    return Selection(
        tuple(wanted), tuple(services), pytest_args, notes
    )


def _select_vm_tier(wanted: list, records: dict) -> Selection:
    """E2E_TIER=vm: VM enforcement tests (vm marker) on the base platform.

    The agents under test run inside disposable QEMU/KVM VMs booted by
    tests/e2e/vm/vm_factory.py — never as compose services. Only vm-tier
    capabilities are selectable at this tier: container-tier and docs
    capabilities have no vm-marked tests, so selecting them would collect
    nothing.
    """
    not_vm = [
        name for name in wanted
        if records[name].tier != "vm"
    ]
    if not_vm:
        raise RunnerTierError(
            f"E2E_TIER=vm selects vm-tier capabilities only; {not_vm} are "
            "not vm-tier (they have no vm-marked tests — collecting them "
            "at this tier would select nothing). Unset E2E_TIER for them."
        )
    services = _base_plus_manifest_services(wanted, records)
    return Selection(
        tuple(wanted),
        tuple(services),
        ("--capabilities", ",".join(wanted), "-m", "vm"),
        (VM_TIER_NOTE,),
    )


def _emit(selection: Selection) -> None:
    print(f"SELECTED_CAPS={','.join(selection.capabilities)}")
    print(f"SERVICES={' '.join(selection.services)}")
    print(f"PYTEST_ARGS={' '.join(selection.pytest_args)}")
    for note in selection.notes:
        print(f"NOTE: {note}", file=sys.stderr)


def main(argv: list[str]) -> int:
    capabilities = ""
    tier = os.environ.get("E2E_TIER", "container")
    if "--capabilities" in argv:
        capabilities = argv[argv.index("--capabilities") + 1]
    if "--tier" in argv:
        tier = argv[argv.index("--tier") + 1]
    try:
        _emit(select(capabilities, tier))
    except RunnerSelectionError as exc:
        print(f"run_e2e: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
