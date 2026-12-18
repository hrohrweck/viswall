"""E2E suite conftest: --capabilities collection filter.

--capabilities takes a comma-separated list of capability names (matching
manifest.yaml / lib/manifest.py) and keeps only tests carrying at least
one of those capability markers. Without the option everything is
collected.
"""
from __future__ import annotations

import pytest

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
