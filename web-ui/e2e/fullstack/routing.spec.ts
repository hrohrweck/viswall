import { expect, test } from '@playwright/test'
import { loginViaApi, seedAuthSession } from '../helpers/auth-fullstack'

/**
 * Fullstack smoke for SPA routing through the compose nginx:
 *
 * - Deep link: /instances never exists as a file; the nginx location /
 *   proxies it to the web-ui container, whose try_files falls back to
 *   index.html and react-router renders the page.
 * - In-app navigation: the sidebar link transitions client-side (no full
 *   reload through the proxy) back to the dashboard.
 */
test('deep links and sidebar navigation work through the nginx proxy', async ({
  page,
}) => {
  const session = await loginViaApi()
  await seedAuthSession(page, session)

  await page.goto('/instances')
  await expect(page.getByRole('heading', { name: 'Instances' })).toBeVisible()

  await page.locator('aside nav').getByRole('link', { name: 'Dashboard' }).click()
  await expect(page).toHaveURL('/')
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()
})
