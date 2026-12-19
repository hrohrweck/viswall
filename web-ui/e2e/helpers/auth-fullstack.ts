import { request, type APIRequestContext, type Page } from '@playwright/test'

/**
 * Auth helpers for the REAL-stack fullstack web lane (compose nginx origin).
 *
 * `loginViaApi` POSTs /api/v1/auth/login with the runner-exported admin
 * credentials through the same nginx origin the browser uses, so the lane
 * exercises the production request path (TLS + /api/v1 rewrite) instead of
 * the direct gateway port. The response is persisted into the localStorage
 * shape src/stores/auth.ts reads — the same zustand-persist payload the
 * MSW harness's e2e/helpers/auth.ts seeds from fixtures, but with live
 * values. That file stays untouched; this one stands alone.
 */

export interface FullstackUser {
  id: number
  username: string
  email: string
  role: string
}

export interface FullstackSession {
  token: string
  user: FullstackUser
}

interface LoginResponse {
  access_token: string
  user: FullstackUser
}

function requiredEnv(name: string): string {
  const value = process.env[name]
  if (!value) {
    throw new Error(
      `fullstack web lane: ${name} is not set — the lane runs through ` +
        '`make e2e CAPABILITIES=web` (tests/e2e/run_e2e.sh exports the E2E_* contract)',
    )
  }
  return value
}

async function apiContext(): Promise<APIRequestContext> {
  return request.newContext({
    baseURL: requiredEnv('E2E_HTTPS_URL'),
    // Per-run self-signed cert on the compose nginx.
    ignoreHTTPSErrors: true,
  })
}

/** Log in the E2E admin against the real stack through the nginx origin. */
export async function loginViaApi(): Promise<FullstackSession> {
  const ctx = await apiContext()
  try {
    const response = await ctx.post('/api/v1/auth/login', {
      data: {
        username: requiredEnv('E2E_ADMIN_USERNAME'),
        password: requiredEnv('E2E_ADMIN_PASSWORD'),
      },
    })
    if (!response.ok()) {
      throw new Error(
        `fullstack web lane: POST /api/v1/auth/login via ` +
          `${requiredEnv('E2E_HTTPS_URL')} returned ${response.status()}: ` +
          (await response.text()).slice(0, 300),
      )
    }
    const payload = (await response.json()) as LoginResponse
    if (!payload.access_token || !payload.user?.username) {
      throw new Error(
        'fullstack web lane: login response missing access_token/user',
      )
    }
    return { token: payload.access_token, user: payload.user }
  } finally {
    await ctx.dispose()
  }
}

/**
 * One authenticated API call through the nginx origin — for seeding/
 * asserting real stack data (e.g. create a firewall rule, list instances).
 * Path is origin-relative: '/api/v1/...'.
 */
export async function apiRequest<T>(
  session: FullstackSession,
  method: 'GET' | 'POST',
  path: string,
  data?: Record<string, unknown>,
): Promise<T> {
  const ctx = await apiContext()
  try {
    const response = await ctx.fetch(path, {
      method,
      headers: { Authorization: `Bearer ${session.token}` },
      data,
    })
    if (!response.ok()) {
      throw new Error(
        `fullstack web lane: ${method} ${path} returned ` +
          `${response.status()}: ${(await response.text()).slice(0, 300)}`,
      )
    }
    return (await response.json()) as T
  } finally {
    await ctx.dispose()
  }
}

/**
 * Seed the persisted auth store (src/stores/auth.ts) before any app code
 * runs — localStorage key 'viswall-auth', shape
 * { state: { token, user }, version: 0 }.
 */
export async function seedAuthSession(
  page: Page,
  session: FullstackSession,
): Promise<void> {
  await page.addInitScript(
    (payload) => {
      window.localStorage.setItem(
        'viswall-auth',
        JSON.stringify({
          state: { token: payload.token, user: payload.user },
          version: 0,
        }),
      )
    },
    session,
  )
}

/**
 * Seed the persisted instance store (src/stores/instance.ts) so
 * instance-scoped pages (Firewall, ...) render their data instead of the
 * EmptyState + InstanceSelector fallback. Defaults to the bootstrap
 * handshake's instance 1.
 */
export async function seedInstanceState(
  page: Page,
  instanceId = 1,
): Promise<void> {
  await page.addInitScript(
    (id) => {
      window.localStorage.setItem(
        'viswall-instance',
        JSON.stringify({ state: { selectedInstanceId: id }, version: 0 }),
      )
    },
    instanceId,
  )
}
