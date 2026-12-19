import { expect, test } from '@playwright/test'
import {
  apiRequest,
  loginViaApi,
  seedAuthSession,
} from '../helpers/auth-fullstack'

/**
 * Fullstack smoke: the Instances page renders real stack data — the
 * instance the pytest bootstrap handshake created (id 1, active), served
 * by the app's own authenticated API calls through the compose nginx.
 */
test('instances page lists the real stack instance', async ({ page }) => {
  const session = await loginViaApi()
  const [instance] = await apiRequest<{ id: number; name: string }[]>(
    session,
    'GET',
    '/api/v1/instances',
  )

  await seedAuthSession(page, session)
  await page.goto('/instances')

  await expect(page.getByRole('heading', { name: 'Instances' })).toBeVisible()
  await expect(page.getByRole('table').getByText(instance.name)).toBeVisible({
    timeout: 15_000,
  })
})
