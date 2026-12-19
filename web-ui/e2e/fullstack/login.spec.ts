import { expect, test } from '@playwright/test'
import {
  apiRequest,
  loginViaApi,
  seedAuthSession,
} from '../helpers/auth-fullstack'

/**
 * Fullstack smoke: real login against the composed stack, then land on
 * the dashboard and see live data — the instance the pytest bootstrap
 * handshake created before this lane ran.
 *
 * Everything goes through the compose nginx origin (E2E_HTTPS_URL):
 * the login POST exercises the /api/v1 rewrite, the page load the TLS
 * endpoint and the SPA proxy, and the health table the app's own
 * authenticated API calls.
 */
test('login via the real API lands on the dashboard with live data', async ({
  page,
}) => {
  const session = await loginViaApi()
  const [instance] = await apiRequest<{ id: number; name: string }[]>(
    session,
    'GET',
    '/api/v1/instances',
  )

  await seedAuthSession(page, session)
  await page.goto('/')

  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()

  // Real stack data: the bootstrap instance renders in the health table.
  // Scope to the table like the MSW smoke spec — the same names can also
  // appear in the "Attention needed" card.
  const healthTable = page.getByRole('table')
  await expect(healthTable.getByText(instance.name)).toBeVisible({
    timeout: 15_000,
  })
})
