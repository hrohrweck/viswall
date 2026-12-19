"""Web capability: the real-stack Playwright lane through the compose nginx.

This wrapper is how ``make e2e CAPABILITIES=web`` (and the smoke
``make e2e``) execute the browser lane: run_e2e.sh boots web-ui + nginx,
exports the E2E_* contract (E2E_HTTPS_URL points at the compose nginx
HTTPS origin with the per-run self-signed cert), and this test runs the
fullstack Playwright project as a subprocess, failing loud on a non-zero
exit. The captured Playwright output is printed and carried in the assert
message so run reports and junit show why a red lane went red.

The ``bootstrap`` session fixture runs first: the handshake creates
instance 1 (e2e-primary) and flips it active, so the specs can assert
real data instead of an empty dashboard.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from lib.bootstrap import BootstrapError, BootstrapSession

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_UI_DIR = REPO_ROOT / "web-ui"

PLAYWRIGHT_COMMAND = (
    "npx",
    "playwright",
    "test",
    "--config",
    "e2e/playwright.fullstack.config.ts",
)

pytestmark = [pytest.mark.web, pytest.mark.container]


def test_web_playwright_fullstack(bootstrap: BootstrapSession) -> None:
    """Run web-ui/e2e/fullstack against the composed stack; red = failure."""
    https_url = os.environ.get("E2E_HTTPS_URL", "").strip()
    if not https_url:
        raise BootstrapError(
            "missing E2E_HTTPS_URL - the web lane drives the browser through "
            "the compose nginx HTTPS endpoint; run `make e2e CAPABILITIES=web` "
            "(nginx must be in the booted service list)"
        )

    # The subprocess inherits this process's environment: the runner's
    # E2E_* contract (E2E_HTTPS_URL, E2E_API_URL, E2E_ADMIN_USERNAME,
    # E2E_ADMIN_PASSWORD, E2E_RUN_DIR for trace/screenshot output) and,
    # when set, PLAYWRIGHT_BROWSERS_PATH — never overridden.
    result = subprocess.run(
        PLAYWRIGHT_COMMAND,
        cwd=WEB_UI_DIR,
        capture_output=True,
        text=True,
    )
    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr)
    assert result.returncode == 0, (
        f"fullstack web lane exited {result.returncode}; "
        f"command: {' '.join(PLAYWRIGHT_COMMAND)} (cwd {WEB_UI_DIR}); "
        f"output tail:\n{(result.stdout + result.stderr)[-4000:]}"
    )
