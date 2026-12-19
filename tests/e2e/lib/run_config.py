"""Capability selection for the E2E runner (run_e2e.sh).

Single owner of the answer to "which compose services must boot, and which
pytest arguments run, for a CAPABILITIES value". run_e2e.sh shells out to
``run_config.py select`` instead of re-deriving it in bash.

Rules:
- ``smoke`` (and the empty default) boots the default container-tier stack
  (base platform + web-ui + nginx) and runs the container-tier tests with
  ``-m container``.
- A capability list boots the base platform plus the union of the manifest
  services of those capabilities, and runs ``--capabilities <list>``.
- The base platform (postgres, redis, api-gateway, fake-ollama) backs every
  non-docs run: the gateway needs the database, redis and the deterministic
  OLLAMA stub.
- vm-tier capabilities (privileged host-network agents: firewall, vpn, ...)
  boot the container tier only: their manifest agent services are never
  started (FORBIDDEN_SERVICES) and their selection adds ``-m container`` so
  ONLY their container-tier contract tests run - the enforcement tests
  (``vm`` marker) are excluded until the vm tier lands (see
  docs/vm-tier-feasibility.md). A vm-tier capability that is a scope gap
  with no runtime (dhcp) is still refused: there is nothing to boot and no
  container-tier test to run.
- A docs-only run needs no stack at all.
"""
from __future__ import annotations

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
    """A vm-tier capability that this container-tier runner cannot boot."""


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


def select(capabilities: str) -> Selection:
    """Resolve a CAPABILITIES value into services + pytest arguments."""
    wanted = [part.strip().lower() for part in capabilities.split(",") if part.strip()]
    if not wanted or wanted == [SMOKE]:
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
            "runtime and no container-tier tests exist for them "
            "(see tests/e2e/manifest.yaml)"
        )
    vm_caps = [name for name in wanted if records[name].tier == "vm"]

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
    if all(records[name].tier == "docs" for name in wanted):
        services = []

    pytest_args: tuple[str, ...] = ("--capabilities", ",".join(wanted))
    notes: tuple[str, ...] = ()
    if vm_caps:
        # vm-marker enforcement tests need the vm tier; -m container keeps
        # this run to the gateway contract tests.
        pytest_args = pytest_args + ("-m", "container")
        notes = (
            "vm-tier capabilities %s: enforcement tests (vm marker) are "
            "excluded - container-tier contract tests only; the vm tier "
            "plan lives in tests/e2e/docs/vm-tier-feasibility.md"
            % ",".join(vm_caps),
        )
    return Selection(
        tuple(wanted), tuple(services), pytest_args, notes
    )


def _emit(selection: Selection) -> None:
    print(f"SELECTED_CAPS={','.join(selection.capabilities)}")
    print(f"SERVICES={' '.join(selection.services)}")
    print(f"PYTEST_ARGS={' '.join(selection.pytest_args)}")
    for note in selection.notes:
        print(f"NOTE: {note}", file=sys.stderr)


def main(argv: list[str]) -> int:
    capabilities = ""
    if "--capabilities" in argv:
        capabilities = argv[argv.index("--capabilities") + 1]
    try:
        _emit(select(capabilities))
    except RunnerSelectionError as exc:
        print(f"run_e2e: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
