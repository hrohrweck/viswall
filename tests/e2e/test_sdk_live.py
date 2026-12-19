"""Live Python-SDK lane (capability cli): sdk/python/viswall driven
against the composed stack exactly as a user would.

The SDK's only runtime dependency is httpx, which the e2e venv already
carries (its pyproject also lists pydantic, present here as a pytest
dependency, but nothing in the package imports it at runtime), so the
package is used straight from the working tree via sys.path - nothing is
installed into the venv.

One resource create/list/delete cycle through the SDK's own client
(``ViswallClient(base_url=..., token=...)``), plus the typed error
mapping (404 -> NotFoundError). The cycle targets the firewall desired
state (the same low-risk surface the CLI lane uses) and cleans up after
itself so later suites still see their expected DB state.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from lib.bootstrap import BootstrapError

SDK_PATH = Path(__file__).resolve().parents[2] / "sdk" / "python"
RULE_NAME = "e2e-sdk-live-lane"

sys.path.insert(0, str(SDK_PATH))

from viswall import NotFoundError, ViswallClient  # noqa: E402

pytestmark = [
    pytest.mark.cli,
    pytest.mark.container,
]


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise BootstrapError(f"missing {name} - the E2E runner exports it")
    return value


@pytest.fixture(scope="module")
def sdk(bootstrap) -> ViswallClient:
    # ViswallClient prepends /api/v1 itself, so base_url is the gateway
    # root (E2E_BASE_URL), not the REST root.
    client = ViswallClient(
        base_url=_require("E2E_BASE_URL"), token=bootstrap.token, timeout=15.0
    )
    yield client
    client.close()


def test_sdk_lists_the_bootstrapped_instance(sdk) -> None:
    instances = sdk.instances.list()
    assert [instance["id"] for instance in instances] == [1]
    assert instances[0]["name"]
    me = sdk.auth.me()
    assert me["username"] == _require("E2E_ADMIN_USERNAME")


def test_sdk_create_list_delete_firewall_rule_cycle(sdk) -> None:
    # the SDK's dst_port parameter is silently dropped by the gateway
    # schema (extra fields ignored), so the schema field rides **kwargs.
    created = sdk.firewall.create_rule(
        instance_id=1, name=RULE_NAME, action="accept", service_ports="8443"
    )
    try:
        assert created["name"] == RULE_NAME
        assert created["action"] == "accept"

        listed = sdk.firewall.list_rules(instance_id=1)
        mine = next(rule for rule in listed if rule["id"] == created["id"])
        assert mine["service_ports"] == "8443"

        sdk.firewall.update_rule(created["id"], description="sdk live lane")
        assert sdk.firewall.get_rule(created["id"])["description"] == "sdk live lane"
    finally:
        sdk.firewall.delete_rule(created["id"])
    with pytest.raises(NotFoundError):
        sdk.firewall.get_rule(created["id"])


def test_sdk_maps_404_to_not_found_error(sdk) -> None:
    with pytest.raises(NotFoundError):
        sdk.instances.get(999_999)


def test_sdk_package_resolves_from_the_working_tree() -> None:
    import viswall

    # no installed viswall-sdk may shadow the working tree in this venv
    assert Path(viswall.__file__).resolve().is_relative_to(SDK_PATH)
