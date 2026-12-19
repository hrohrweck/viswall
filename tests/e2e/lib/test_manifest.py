"""Manifest loader tests.

TDD: written before lib/manifest.py existed. Each test pins one validation
rule; the invalid manifests are built in tmp_path so nothing here touches
the repository tree.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from lib.manifest import (
    ManifestCapabilityError,
    ManifestServiceError,
    ManifestStructureError,
    ManifestTestFileError,
    load_manifest,
    validate_manifest,
)

E2E_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = E2E_ROOT.parents[1]
COMPOSE_PATH = REPO_ROOT / "deployments" / "docker" / "docker-compose.yml"

KNOWN_CAPABILITIES = (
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
)

COMPOSE = """\
services:
  api-gateway:
    image: example/api-gateway
  firewall-service:
    image: example/firewall-service
"""


def _write_compose(tmp_path: Path) -> Path:
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(COMPOSE)
    return compose


def _entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "services": ["api-gateway"],
        "tests": ["test_auth_placeholder.py"],
        "surfaces": ["api"],
        "tier": "container",
        "notes": "test entry",
    }
    entry.update(overrides)
    return entry


def _write_manifest(tmp_path: Path, capabilities: dict[str, object]) -> Path:
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(yaml.safe_dump({"capabilities": capabilities}))
    return manifest


def test_real_manifest_covers_all_capabilities_and_accepts_dhcp_gap() -> None:
    capabilities = validate_manifest(
        load_manifest(E2E_ROOT / "manifest.yaml"),
        e2e_root=E2E_ROOT,
        compose_path=COMPOSE_PATH,
    )
    assert set(capabilities) == set(KNOWN_CAPABILITIES)
    for name, capability in capabilities.items():
        assert capability.tier in ("container", "vm", "docs")
        assert capability.notes, f"capability {name} needs notes"
    dhcp = capabilities["dhcp"]
    assert dhcp.gap is True
    assert dhcp.services == ()


def test_real_manifest_enforcement_marks_exactly_the_vm_capabilities() -> None:
    capabilities = validate_manifest(
        load_manifest(E2E_ROOT / "manifest.yaml"),
        e2e_root=E2E_ROOT,
        compose_path=COMPOSE_PATH,
    )
    enforced = {name for name, cap in capabilities.items() if cap.enforcement}
    assert enforced == {"firewall", "nat", "qos", "vpn"}
    for name in enforced:
        assert any(
            test.startswith("vm/") for test in capabilities[name].tests
        ), f"{name}: enforcement: true needs a vm-tier test file"
    assert capabilities["dns"].enforcement is False


def test_enforcement_defaults_to_false_and_accepts_bool(tmp_path: Path) -> None:
    compose = _write_compose(tmp_path)
    (tmp_path / "test_auth_placeholder.py").write_text("")
    manifest = _write_manifest(
        tmp_path,
        {
            "auth": _entry(),
            "firewall": _entry(enforcement=True, tier="vm"),
        },
    )
    capabilities = validate_manifest(
        load_manifest(manifest),
        e2e_root=tmp_path,
        compose_path=compose,
    )
    assert capabilities["auth"].enforcement is False
    assert capabilities["firewall"].enforcement is True


def test_invalid_enforcement_rejected(tmp_path: Path) -> None:
    compose = _write_compose(tmp_path)
    (tmp_path / "test_auth_placeholder.py").write_text("")
    manifest = _write_manifest(
        tmp_path, {"auth": _entry(enforcement="yes")}
    )
    with pytest.raises(ManifestStructureError, match="enforcement"):
        validate_manifest(
            load_manifest(manifest),
            e2e_root=tmp_path,
            compose_path=compose,
        )


def test_unknown_capability_rejected(tmp_path: Path) -> None:
    compose = _write_compose(tmp_path)
    manifest = _write_manifest(tmp_path, {"gnome": _entry()})
    with pytest.raises(ManifestCapabilityError):
        validate_manifest(
            load_manifest(manifest),
            e2e_root=tmp_path,
            compose_path=compose,
        )


def test_missing_test_file_rejected(tmp_path: Path) -> None:
    compose = _write_compose(tmp_path)
    (tmp_path / "test_auth_placeholder.py").write_text("")  # sibling exists
    manifest = _write_manifest(
        tmp_path, {"auth": _entry(tests=["test_missing.py"])}
    )
    with pytest.raises(ManifestTestFileError):
        validate_manifest(
            load_manifest(manifest),
            e2e_root=tmp_path,
            compose_path=compose,
        )


def test_service_not_in_compose_rejected(tmp_path: Path) -> None:
    compose = _write_compose(tmp_path)
    manifest = _write_manifest(
        tmp_path, {"auth": _entry(services=["dhcp-service"])}
    )
    with pytest.raises(ManifestServiceError):
        validate_manifest(
            load_manifest(manifest),
            e2e_root=tmp_path,
            compose_path=compose,
        )
