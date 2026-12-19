import { defineConfig, devices } from '@playwright/test'

/**
 * Playwright config for the REAL-stack web lane (OQ3).
 *
 * The browser drives the composed stack through the repo's compose nginx
 * HTTPS origin (E2E_HTTPS_URL, exported by tests/e2e/run_e2e.sh with the
 * per-run self-signed cert) — hence ignoreHTTPSErrors, scoped to this
 * project only. No MSW worker, no MSW dev-server flag, no vite webServer:
 * the stack is booted and torn down by the runner via
 * `make e2e CAPABILITIES=web`.
 *
 * Port policy for this lane: it spawns NO server of its own, so there is
 * no port to pin — the MSW harness's `--strictPort` +
 * `reuseExistingServer: false` webServer discipline has nothing to guard
 * here. The equivalent guard is the fail-loud E2E_HTTPS_URL check below
 * plus the runner's nginx health gate. Never point this lane at a
 * dev-machine vite port (the 5180 quirk is the MSW harness's, not ours).
 *
 * `--no-sandbox` is added ONLY when E2E_PW_NO_SANDBOX=1 explicitly asks
 * for it (e.g. a container runtime without user namespaces) — never baked
 * in unconditionally. PLAYWRIGHT_BROWSERS_PATH is respected when set; this
 * config never overrides it.
 */
const httpsUrl = process.env.E2E_HTTPS_URL
if (!httpsUrl) {
  throw new Error(
    'E2E_HTTPS_URL is not set — the fullstack web lane drives the browser ' +
      'through the compose nginx HTTPS endpoint. Run it via ' +
      '`make e2e CAPABILITIES=web` (tests/e2e/run_e2e.sh exports E2E_HTTPS_URL ' +
      'when nginx boots).',
  )
}

const runDir = process.env.E2E_RUN_DIR
const noSandbox = process.env.E2E_PW_NO_SANDBOX === '1'

export default defineConfig({
  testDir: 'fullstack',
  timeout: 30_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  // One real stack, one admin, one throwaway database: serialize the lane.
  workers: 1,
  retries: 0,
  reporter: [['list']],
  // Trace + failure screenshots land under the runner's run dir when the
  // lane runs through `make e2e`; standalone runs keep the default.
  outputDir: runDir ? `${runDir}/web-playwright` : undefined,
  use: {
    baseURL: httpsUrl,
    // Run-scoped self-signed cert: trust it for this project only.
    ignoreHTTPSErrors: true,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    launchOptions: noSandbox ? { args: ['--no-sandbox'] } : {},
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
