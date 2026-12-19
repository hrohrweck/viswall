import { expect, test } from '@playwright/test'
import {
  apiRequest,
  loginViaApi,
  seedAuthSession,
  seedInstanceState,
} from '../helpers/auth-fullstack'

/**
 * Fullstack smoke: a firewall rule created through the real API (admin
 * JWT, POST /api/v1/firewall/rules/{instance}) shows up on the Firewall
 * page. The page reads the persisted instance selection, so instance 1
 * (created by the pytest bootstrap handshake before this lane ran) is
 * seeded into the instance store like the UI's own selector does.
 */
test('firewall page shows a rule created via the API', async ({ page }) => {
  const session = await loginViaApi()
  const rule = await apiRequest<{ id: number; name: string; instance_id: number }>(
    session,
    'POST',
    '/api/v1/firewall/rules/1',
    {
      name: 'e2e fullstack allow https',
      description: 'created by the fullstack web lane',
      action: 'accept',
      service_protocol: 'tcp',
      service_ports: '443',
    },
  )

  await seedAuthSession(page, session)
  await seedInstanceState(page, rule.instance_id)
  await page.goto('/firewall')

  await expect(page.getByRole('heading', { name: 'Firewall Rules' })).toBeVisible()
  await expect(page.getByRole('table').getByText(rule.name)).toBeVisible({
    timeout: 15_000,
  })
})
