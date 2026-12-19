#!/usr/bin/env bash
# Jenkins e2e stage entry point (called by ci/jenkins/Jenkinsfile stage 'e2e').
#
# Runs ON THE HOST as the agent user: the 'build' agent is a JNLP process on
# the host, so this has docker CLI + /dev/kvm and manages the per-run compose
# stacks directly (tests/e2e/run_e2e.sh boots its own isolated project).
#
# Prepares, from persistent caches OUTSIDE the job workspace (checkout uses
# WipeWorkspace and the post build runs cleanWs):
#   - tests/e2e/.venv (python3.12 + pytest/pyyaml/httpx, tests/e2e/README.md)
#   - web-ui/node_modules (npm ci; skipped when the frontend stage ran first)
#   - Chromium for the Playwright lane ($PLAYWRIGHT_BROWSERS_PATH, default
#     $HOME/.cache/ms-playwright) — download only when the binary is missing.
# Then runs the suite via the same runner `make e2e` uses; its exit code
# propagates (the Jenkinsfile wraps this stage in catchError, advisory).
#
# Environment: E2E_CAPABILITIES (default smoke; passthrough to CAPABILITIES),
# PIP_CACHE_DIR / NPM_CACHE_DIR / PLAYWRIGHT_BROWSERS_PATH (defaults below).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$REPO_ROOT"

CAPABILITIES="${E2E_CAPABILITIES:-smoke}"
VENV="$REPO_ROOT/tests/e2e/.venv"
export PIP_CACHE_DIR="${PIP_CACHE_DIR:-$HOME/.cache/pip}"

# 1. Suite venv: exactly three deps (tests/e2e/README.md).
if [ ! -x "$VENV/bin/python" ]; then
  echo "[e2e-ci] creating $VENV"
  /usr/bin/python3.12 -m venv "$VENV"
fi
if ! "$VENV/bin/python" -c 'import pytest, yaml, httpx' >/dev/null 2>&1; then
  echo "[e2e-ci] installing pytest pyyaml httpx"
  "$VENV/bin/pip" install -q pytest pyyaml httpx
fi

# 1b. CLI live lane: the viswall entry point (sdk/cli) must be importable in
#     the same venv — a fresh CI venv otherwise fails the cli capability
#     fail-loud (BootstrapError) instead of running it.
if [ ! -x "$VENV/bin/viswall" ]; then
  echo "[e2e-ci] installing viswall sdk+cli into venv"
  # setuptools egg_info fails ("Cannot update time stamp of directory") on
  # the NFS workspace with the bundled pip; a current pip builds editables
  # fine — verified on the same host (pip 24.0 -> current, NFS source+venv).
  "$VENV/bin/pip" install -q --upgrade pip
  "$VENV/bin/pip" install -q -e "$REPO_ROOT/sdk/python" -e "$REPO_ROOT/sdk/cli"
fi

# 2. Web lane: node_modules + Chromium. Playwright >=1.49 runs headless via
#    the chromium_headless_shell tree, so cache-check both binaries; a
#    convention drift degrades to `playwright install chromium`, which
#    no-ops for browsers already present.
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}"
if [ ! -d "$REPO_ROOT/web-ui/node_modules/@playwright" ]; then
  echo "[e2e-ci] npm ci (web-ui)"
  (cd "$REPO_ROOT/web-ui" && npm ci --no-audit --no-fund --cache "${NPM_CACHE_DIR:-$HOME/.npm-cache}")
fi
CHROMIUM="$(cd "$REPO_ROOT/web-ui" && node -p "require('@playwright/test').chromium.executablePath()")"
CHROMIUM_REV="${CHROMIUM##*/chromium-}"
HEADLESS_SHELL="$PLAYWRIGHT_BROWSERS_PATH/chromium_headless_shell-${CHROMIUM_REV%%/*}/chrome-headless-shell-linux64/chrome-headless-shell"
if [ -x "$CHROMIUM" ] && [ -x "$HEADLESS_SHELL" ]; then
  echo "[e2e-ci] chromium cache hit: $CHROMIUM"
else
  echo "[e2e-ci] chromium missing from $PLAYWRIGHT_BROWSERS_PATH — installing"
  (cd "$REPO_ROOT/web-ui" && npx playwright install chromium)
fi

# 3. Run the suite (same entry point as `make e2e`); exit code propagates.
CAPABILITIES="$CAPABILITIES" exec tests/e2e/run_e2e.sh
