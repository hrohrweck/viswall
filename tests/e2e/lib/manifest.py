"""Capability manifest loader for the viswall E2E suite.

Single owner of the answer to "which capability exists, backed by which
compose services, carried by which test files". Consumers (conftest.py,
future T8/T9/T12/T13 suites) load from here instead of re-deriving it.

Validation failures are typed: ManifestCapabilityError for a capability
name outside the known set, ManifestServiceError for a service missing
from deployments/docker/docker-compose.yml, ManifestTestFileError for a
tests: entry that is not a file under tests/e2e/.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

MANIFEST_FILENAME = "manifest.yaml"
COMPOSE_RELATIVE = Path("deployments") / "docker" / "docker-compose.yml"

KNOWN_CAPABILITIES: frozenset[str] = frozenset(
    {
        "auth",
        "firewall",
        "nat",
        "dns",
        "dhcp",
        "mail",
        "vpn",
        "qos",
        "metrics",
        "web",
        "cli",
        "docs",
    }
)
KNOWN_TIERS: frozenset[str] = frozenset({"container", "vm", "docs"})
REQUIRED_ENTRY_KEYS: frozenset[str] = frozenset(
    {"services", "tests", "surfaces", "tier", "notes"}
)


class ManifestError(Exception):
    """Base class for every manifest validation failure."""


class ManifestCapabilityError(ManifestError):
    """A capability name outside the known capability set."""


class ManifestServiceError(ManifestError):
    """A services entry not defined in the compose file."""


class ManifestTestFileError(ManifestError):
    """A tests entry pointing to a nonexistent file."""


class ManifestStructureError(ManifestError):
    """A manifest whose shape does not match the schema."""


@dataclass(frozen=True)
class Capability:
    name: str
    services: tuple[str, ...]
    tests: tuple[str, ...]
    surfaces: tuple[str, ...]
    tier: str
    notes: str
    gap: bool
    #: packet-level enforcement is actually asserted somewhere in ``tests``
    #: (vm-tier tests on a real VM). False = "enforcement untested" — the
    #: contract-tier labels stay honest via this flag, not prose alone.
    enforcement: bool = False


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    """Parse the manifest YAML and return its ``capabilities`` mapping."""
    data = yaml.safe_load(manifest_path.read_text())
    if not isinstance(data, dict) or not isinstance(
        data.get("capabilities"), dict
    ):
        raise ManifestStructureError(
            f"{manifest_path}: expected a top-level 'capabilities' mapping"
        )
    capabilities: dict[str, Any] = data["capabilities"]
    if not capabilities:
        raise ManifestStructureError(
            f"{manifest_path}: 'capabilities' is empty"
        )
    return capabilities


def compose_service_names(compose_path: Path) -> set[str]:
    """Return the service names defined in a docker-compose file.

    Commented-out services (for example dhcp-service) do not appear here,
    which is what makes the validator catch references to them.
    """
    data = yaml.safe_load(compose_path.read_text())
    services = data.get("services", {}) if isinstance(data, dict) else {}
    if not isinstance(services, dict) or not services:
        raise ManifestStructureError(
            f"{compose_path}: no 'services' mapping found"
        )
    return set(services)


def _string_list(entry_name: str, key: str, value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) for item in value
    ):
        raise ManifestStructureError(
            f"capability {entry_name}: '{key}' must be a list of strings"
        )
    return tuple(value)


def validate_manifest(
    capabilities: dict[str, Any],
    e2e_root: Path,
    compose_path: Path,
) -> dict[str, Capability]:
    """Validate parsed manifest data and return typed Capability records.

    Raises a ManifestError subclass naming the first offending entry.
    """
    compose_services = compose_service_names(compose_path)
    validated: dict[str, Capability] = {}
    for name, entry in capabilities.items():
        if name not in KNOWN_CAPABILITIES:
            raise ManifestCapabilityError(
                f"unknown capability '{name}'; "
                f"known: {sorted(KNOWN_CAPABILITIES)}"
            )
        if not isinstance(entry, dict):
            raise ManifestStructureError(
                f"capability {name}: entry must be a mapping"
            )
        missing = REQUIRED_ENTRY_KEYS - set(entry)
        if missing:
            raise ManifestStructureError(
                f"capability {name}: missing keys {sorted(missing)}"
            )

        tier = entry["tier"]
        if tier not in KNOWN_TIERS:
            raise ManifestStructureError(
                f"capability {name}: tier '{tier}' "
                f"not one of {sorted(KNOWN_TIERS)}"
            )

        services = _string_list(name, "services", entry["services"])
        unknown_services = [
            service for service in services if service not in compose_services
        ]
        if unknown_services:
            raise ManifestServiceError(
                f"capability {name}: services not defined in "
                f"{compose_path}: {unknown_services}; "
                f"compose defines {sorted(compose_services)}"
            )

        tests = _string_list(name, "tests", entry["tests"])
        missing_tests = [
            test for test in tests if not (e2e_root / test).is_file()
        ]
        if missing_tests:
            raise ManifestTestFileError(
                f"capability {name}: test files not found under "
                f"{e2e_root}: {missing_tests}"
            )

        surfaces = _string_list(name, "surfaces", entry["surfaces"])
        notes = entry["notes"]
        if not isinstance(notes, str) or not notes.strip():
            raise ManifestStructureError(
                f"capability {name}: 'notes' must be a non-empty string"
            )
        gap = entry.get("gap", False)
        if not isinstance(gap, bool):
            raise ManifestStructureError(
                f"capability {name}: 'gap' must be a boolean"
            )
        enforcement = entry.get("enforcement", False)
        if not isinstance(enforcement, bool):
            raise ManifestStructureError(
                f"capability {name}: 'enforcement' must be a boolean"
            )

        validated[name] = Capability(
            name=name,
            services=services,
            tests=tests,
            surfaces=surfaces,
            tier=tier,
            notes=notes.strip(),
            gap=gap,
            enforcement=enforcement,
        )
    return validated
