import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from './msw/node'
import { toast } from 'sonner'
import { useAuthStore } from '../stores/auth'
import { users, auditLogs } from './msw/fixtures'
import { Users } from '../pages/Users'
import { AuditLogs } from '../pages/AuditLogs'
import { format } from 'date-fns'
import { parseUtc } from '../lib/date'
import type { AuditLog } from '../types'

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
    warning: vi.fn(),
    loading: vi.fn(),
    dismiss: vi.fn(),
    message: vi.fn(),
    promise: vi.fn(),
    custom: vi.fn(),
  },
  Toaster: () => null,
}))

beforeEach(() => {
  vi.mocked(toast.success).mockClear()
  vi.mocked(toast.error).mockClear()
})

/* -------------------------------------------------------------------------- */
/*  Helpers                                                                    */
/* -------------------------------------------------------------------------- */

function createWrapper() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <QueryClientProvider client={qc}>
        <MemoryRouter>{children}</MemoryRouter>
      </QueryClientProvider>
    )
  }
}

/* -------------------------------------------------------------------------- */
/*  Users page                                                                 */
/* -------------------------------------------------------------------------- */

describe('Users', () => {
  it('toggle active opens ConfirmDialog before firing mutation', async () => {
    let patchBody: Record<string, unknown> | null = null
    server.use(
      http.patch('/api/v1/users/:id', async ({ request }) => {
        patchBody = await request.json() as Record<string, unknown>
        return HttpResponse.json({ ...users[0], is_active: false })
      }),
    )

    const Wrapper = createWrapper()
    render(<Users />, { wrapper: Wrapper })

    await screen.findByText('admin')

    // Click the Switch to toggle active
    const toggle = screen.getByRole('switch', { name: /toggle active for admin/i })
    fireEvent.click(toggle)

    // ConfirmDialog should appear with warning variant
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/deactivate user/i)).toBeInTheDocument()
    expect(within(dialog).getByText(/changes whether admin can sign in/i)).toBeInTheDocument()

    // Click Deactivate
    await userEvent.click(within(dialog).getByRole('button', { name: /deactivate/i }))

    await waitFor(() => {
      expect(patchBody).not.toBeNull()
      expect(patchBody).toMatchObject({ is_active: false })
    })
  })

  it('delete opens danger ConfirmDialog and fires mutation on confirm', async () => {
    let deleteCalled = false
    server.use(
      http.delete('/api/v1/users/:id', () => {
        deleteCalled = true
        return new HttpResponse(null, { status: 204 })
      }),
    )

    const Wrapper = createWrapper()
    render(<Users />, { wrapper: Wrapper })

    await screen.findByText('admin')

    // Open kebab menu for first user
    const kebab = screen.getAllByRole('button', { name: /user actions/i })[0]
    await userEvent.click(kebab)

    // Click Delete
    await userEvent.click(screen.getByText('Delete'))

    // ConfirmDialog should appear
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/delete user/i)).toBeInTheDocument()
    expect(within(dialog).getByText(/permanently removes/i)).toBeInTheDocument()

    // Confirm
    await userEvent.click(within(dialog).getByRole('button', { name: /^delete$/i }))

    await waitFor(() => {
      expect(deleteCalled).toBe(true)
    })
  })

  it('creating a user with a 201 handler shows "User created" and closes the modal', async () => {
    useAuthStore.setState({ token: 'test', user: { id: 1, username: 'admin', email: 'a@b.c', role: 'admin' } })
    server.use(
      http.post('/api/v1/users', () =>
        HttpResponse.json(
          { ...users[0], id: 3, username: 'newuser', email: 'new@viswall.test', role: 'user' },
          { status: 201 },
        ),
      ),
    )

    const Wrapper = createWrapper()
    render(<Users />, { wrapper: Wrapper })

    await screen.findByText('admin')

    await userEvent.click(screen.getByRole('button', { name: /add user/i }))
    const dialog = await screen.findByRole('dialog')

    await userEvent.type(within(dialog).getByLabelText(/username/i), 'newuser')
    await userEvent.type(within(dialog).getByLabelText(/email/i), 'new@viswall.test')
    await userEvent.click(within(dialog).getByRole('button', { name: /^create user$/i }))

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith('User created')
    })
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
  })

  it('own row switch is disabled and another user switch is enabled', async () => {
    useAuthStore.setState({ token: 'test', user: { id: 1, username: 'admin', email: 'a@b.c', role: 'admin' } })

    const Wrapper = createWrapper()
    render(<Users />, { wrapper: Wrapper })

    await screen.findByText('admin')

    const ownSwitch = screen.getByRole('switch', { name: /toggle active for admin/i })
    expect(ownSwitch).toBeDisabled()
    expect(ownSwitch).toHaveAttribute('title', 'You cannot deactivate your own account')

    const otherSwitch = screen.getByRole('switch', { name: /toggle active for auditor/i })
    expect(otherSwitch).toBeEnabled()
  })

  it('create failure with 500 shows the server message and keeps the modal open', async () => {
    useAuthStore.setState({ token: 'test', user: { id: 1, username: 'admin', email: 'a@b.c', role: 'admin' } })
    server.use(
      http.post('/api/v1/users', () =>
        HttpResponse.json({ detail: 'Username already exists' }, { status: 500 }),
      ),
    )

    const Wrapper = createWrapper()
    render(<Users />, { wrapper: Wrapper })

    await screen.findByText('admin')

    await userEvent.click(screen.getByRole('button', { name: /add user/i }))
    const dialog = await screen.findByRole('dialog')

    await userEvent.type(within(dialog).getByLabelText(/username/i), 'newuser')
    await userEvent.type(within(dialog).getByLabelText(/email/i), 'new@viswall.test')
    await userEvent.click(within(dialog).getByRole('button', { name: /^create user$/i }))

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Username already exists')
    })
    expect(toast.success).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('toggle failure with 400 shows the own-account message', async () => {
    useAuthStore.setState({ token: 'test', user: { id: 1, username: 'admin', email: 'a@b.c', role: 'admin' } })
    server.use(
      http.patch('/api/v1/users/:id', () =>
        HttpResponse.json(
          { detail: 'You cannot deactivate your own account' },
          { status: 400 },
        ),
      ),
    )

    const Wrapper = createWrapper()
    render(<Users />, { wrapper: Wrapper })

    await screen.findByText('admin')

    await userEvent.click(screen.getByRole('switch', { name: /toggle active for auditor/i }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('button', { name: /^deactivate$/i }))

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('You cannot deactivate your own account')
    })
  })
})

/* -------------------------------------------------------------------------- */
/*  AuditLogs page                                                             */
/* -------------------------------------------------------------------------- */

describe('AuditLogs', () => {
  it('pagination footer renders with pageSize 25', async () => {
    // Ensure admin
    useAuthStore.setState({ token: 'test', user: { id: 1, username: 'admin', email: 'a@b.c', role: 'admin' } })

    const Wrapper = createWrapper()
    render(<AuditLogs />, { wrapper: Wrapper })

    await screen.findByText('vpn.server.update on vpn_server #1')

    // Pagination footer present
    expect(screen.getByText(/rows per page/i)).toBeInTheDocument()

    // pageSize 25 should be the active page-size select value
    const pageSizeSelect = screen.getAllByRole('combobox').find((el) =>
      Array.from((el as HTMLSelectElement).options).map((o) => o.value).includes('25'),
    ) as HTMLSelectElement
    expect(pageSizeSelect).toBeTruthy()
    expect(pageSizeSelect.value).toBe('25')
  })

  it('date filter narrows rows (server-side)', async () => {
    useAuthStore.setState({ token: 'test', user: { id: 1, username: 'admin', email: 'a@b.c', role: 'admin' } })

    const dateFixtures: AuditLog[] = [
      { id: 10, user_id: 1, instance_id: null, action: 'auth.login', resource_type: 'user', resource_id: '1', old_value: null, new_value: null, ip_address: '10.0.0.1', timestamp: '2026-01-10T09:00:00.000Z' },
      { id: 11, user_id: 1, instance_id: null, action: 'firewall.rule.create', resource_type: 'firewall_rule', resource_id: '5', old_value: null, new_value: { name: 'test' }, ip_address: '10.0.0.1', timestamp: '2026-01-15T14:30:00.000Z' },
      { id: 12, user_id: 1, instance_id: null, action: 'user.update', resource_type: 'user', resource_id: '2', old_value: { role: 'user' }, new_value: { role: 'admin' }, ip_address: '10.0.0.1', timestamp: '2026-01-20T18:00:00.000Z' },
    ]

    let capturedStart: string | null = null
    server.use(
      http.get('/api/v1/audit', ({ request }) => {
        const url = new URL(request.url)
        capturedStart = url.searchParams.get('start_time')
        const start = capturedStart ? new Date(capturedStart).getTime() : 0
        // Simulate the backend narrowing by start_time
        return HttpResponse.json(dateFixtures.filter((l) => new Date(l.timestamp).getTime() >= start))
      }),
    )

    const Wrapper = createWrapper()
    render(<AuditLogs />, { wrapper: Wrapper })

    await screen.findByText('auth.login on user #1')

    // All 3 rows visible initially
    expect(screen.getByText('firewall.rule.create on firewall_rule #5')).toBeInTheDocument()
    expect(screen.getByText('user.update on user #2')).toBeInTheDocument()

    // Set date from = 2026-01-12 → server narrows out the Jan 10 row
    const dateFrom = screen.getByLabelText(/date from/i)
    fireEvent.change(dateFrom, { target: { value: '2026-01-12' } })

    // The query must carry start_time for the backend to filter on
    // (date input → local midnight; compare instants, not string fragments)
    await waitFor(() => {
      expect(capturedStart).not.toBeNull()
      expect(new Date(capturedStart!).getTime()).toBe(
        new Date('2026-01-12T00:00:00').getTime(),
      )
    })

    // auth.login row should disappear (its date is Jan 10, before Jan 12)
    await waitFor(() => {
      expect(screen.queryByText('auth.login on user #1')).not.toBeInTheDocument()
    })

    // The other two should still be there
    expect(screen.getByText('firewall.rule.create on firewall_rule #5')).toBeInTheDocument()
    expect(screen.getByText('user.update on user #2')).toBeInTheDocument()
  })

  it('renders naive API timestamps as UTC', async () => {
    useAuthStore.setState({ token: 'test', user: { id: 1, username: 'admin', email: 'a@b.c', role: 'admin' } })

    const naiveLogs: AuditLog[] = [
      { id: 30, user_id: 1, instance_id: null, action: 'auth.login', resource_type: 'user', resource_id: '1', old_value: null, new_value: null, ip_address: '10.0.0.1', timestamp: '2026-01-12T00:00:00' },
    ]

    server.use(http.get('/api/v1/audit', () => HttpResponse.json(naiveLogs)))

    const Wrapper = createWrapper()
    render(<AuditLogs />, { wrapper: Wrapper })

    await screen.findByText('auth.login on user #1')
    expect(
      screen.getByText(format(parseUtc('2026-01-12T00:00:00'), 'yyyy-MM-dd HH:mm:ss')),
    ).toBeInTheDocument()
  })

  it('resolves user names and shows fallback for deleted user', async () => {
    useAuthStore.setState({ token: 'test', user: { id: 1, username: 'admin', email: 'a@b.c', role: 'admin' } })

    const fixturesWithDeleted: AuditLog[] = [
      { id: 20, user_id: 1, instance_id: 1, action: 'auth.login', resource_type: 'user', resource_id: '1', old_value: null, new_value: null, ip_address: '10.0.0.1', timestamp: '2026-01-05T10:00:00.000Z' },
      { id: 21, user_id: 99, instance_id: null, action: 'user.delete', resource_type: 'user', resource_id: '99', old_value: { username: 'ghost' }, new_value: null, ip_address: '10.0.0.1', timestamp: '2026-01-05T10:05:00.000Z' },
    ]

    server.use(
      http.get('/api/v1/audit', () => HttpResponse.json(fixturesWithDeleted)),
    )

    const Wrapper = createWrapper()
    render(<AuditLogs />, { wrapper: Wrapper })

    // Known user_id=1 resolves to "admin" from the users hook
    await screen.findByText('admin')
    // The cell "admin" from the user column should be visible (distinct from PageHeader text)

    // Deleted user_id=99 shows fallback format
    expect(screen.getByText('User #99 (unknown)')).toBeInTheDocument()
  })

  it('non-admin shows Access Denied EmptyState', async () => {
    useAuthStore.setState({ token: 'test', user: { id: 2, username: 'viewer', email: 'v@b.c', role: 'readonly' } })

    const Wrapper = createWrapper()
    render(<AuditLogs />, { wrapper: Wrapper })

    expect(await screen.findByText('Access Denied')).toBeInTheDocument()
    expect(screen.getByText(/admin privileges/i)).toBeInTheDocument()
  })

  it('search filters rows', async () => {
    useAuthStore.setState({ token: 'test', user: { id: 1, username: 'admin', email: 'a@b.c', role: 'admin' } })

    const Wrapper = createWrapper()
    render(<AuditLogs />, { wrapper: Wrapper })

    await screen.findByText('vpn.server.update on vpn_server #1')

    // Type in DataTable search
    const searchInput = screen.getByRole('textbox', { name: /search/i })
    await userEvent.type(searchInput, 'firewall')

    // Only the firewall rule row should remain (search matches the action string)
    await waitFor(() => {
      expect(screen.queryByText('vpn.server.update on vpn_server #1')).not.toBeInTheDocument()
    })
    expect(screen.getByText('firewall.rule.create on firewall_rule #3')).toBeInTheDocument()
  })
})


