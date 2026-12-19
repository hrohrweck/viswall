"""E2E suite conftest: --capabilities collection filter and the stack
session fixtures (bootstrap handshake + authenticated api client).

The fixtures fail loud: with the E2E_* runner environment missing,
bootstrap() raises BootstrapError at fixture setup and the run goes red
- never a skip. Plain offline runs deselect both stack tiers with
`-m "not container and not vm"` (see README).
"""
from __future__ import annotations

import httpx
import pytest

from lib import bootstrap as bootstrap_lib
from lib.manifest import KNOWN_CAPABILITIES


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--capabilities",
        action="store",
        default=None,
        metavar="CAPS",
        help=(
            "Comma-separated capability names to collect, e.g. "
            "'firewall,dns'. Names must exist in manifest.yaml."
        ),
    )


@pytest.fixture(scope="session")
def bootstrap() -> bootstrap_lib.BootstrapSession:
    """The full E2E handshake against the composed stack, done once:

    first-admin login (POST /auth/login), instance-1 enrollment with the
    run's api key (POST /instances + GET /instances/1/api-key check) and
    the agent_endpoints PATCH - see lib/bootstrap.py.
    """
    return bootstrap_lib.bootstrap()


@pytest.fixture(scope="session")
def api_client(bootstrap: bootstrap_lib.BootstrapSession):
    """httpx.Client on E2E_API_URL with the admin Bearer token attached;
    requests use gateway-relative paths, e.g. api_client.get("/instances")."""
    client = httpx.Client(
        base_url=bootstrap.api_url.rstrip("/") + "/",
        headers={"Authorization": f"Bearer {bootstrap.token}"},
        timeout=bootstrap_lib.REQUEST_TIMEOUT,
    )
    yield client
    client.close()


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    raw = config.getoption("--capabilities")
    if not raw:
        return
    wanted = {part.strip().lower() for part in raw.split(",") if part.strip()}
    unknown = sorted(wanted - KNOWN_CAPABILITIES)
    if unknown:
        raise pytest.UsageError(
            f"--capabilities: unknown capability names {unknown}; "
            f"known: {sorted(KNOWN_CAPABILITIES)}"
        )

    keep: list[pytest.Item] = []
    drop: list[pytest.Item] = []
    for item in items:
        markers = {marker.name for marker in item.iter_markers()}
        (keep if wanted & markers else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep
