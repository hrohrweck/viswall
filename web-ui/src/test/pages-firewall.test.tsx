import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from './msw/node'
import { useInstanceStore } from '../stores/instance'
import { toast } from 'sonner'
import { firewallRules, natRules } from './msw/fixtures'
import { FirewallRules } from '../pages/FirewallRules'
import { NatRules } from '../pages/NatRules'

/**
 * FirewallRules + NatRules page tests — Task 18, extended by Task 14.
 *
 * Covers: deploy path fix, deploy checkbox gating, Switch toggle confirm,
 * reorder aria-labels, table search filtering, instance-notice rendering,
 * and (Task 14) the real rule endpoints: PATCH/DELETE /firewall/rules/:ruleId,
 * POST /firewall/rules/:ruleId/move?direction=, save-versus-deploy toasts,
 * and deploy agent-error surfacing.
 */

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

beforeEach(() => {
  useInstanceStore.setState({ selectedInstanceId: 1 })
  vi.mocked(toast.success).mockClear()
  vi.mocked(toast.error).mockClear()
})

/** Open the kebab menu of the row containing `ruleName` (the pages-mail pattern). */
async function openRowActions(ruleName: string) {
  const row = (await screen.findByText(ruleName)).closest('tr') as HTMLTableRowElement
  await userEvent.click(within(row).getByLabelText('Actions'))
}

describe('FirewallRules', () => {
  it('deploy path uses /firewall/apply/ not /firewall/deploy/', async () => {
    let capturedUrl = ''
    server.use(
      http.post('/api/v1/firewall/apply/:instanceId', ({ request }) => {
        capturedUrl = new URL(request.url).pathname
        return HttpResponse.json({ status: 'ok' })
      }),
    )

    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    // Wait for rules to load
    await screen.findByText('Allow HTTPS inbound')

    // Open deploy dialog
    await userEvent.click(screen.getByRole('button', { name: /deploy/i }))

    // Check the review checkbox
    const checkbox = await screen.findByRole('checkbox')
    await userEvent.click(checkbox)

    // Click Deploy in the dialog
    const deployBtns = screen.getAllByRole('button', { name: /deploy/i })
    // The dialog deploy button is the last one
    await userEvent.click(deployBtns[deployBtns.length - 1])

    await waitFor(() => {
      expect(capturedUrl).toBe('/api/v1/firewall/apply/1')
    })
    // The dialog interaction chain is slow on loaded CI agents — allow more
    // than vitest's 5s default before the whole test times out.
  }, 20000)

  it('deploy with a 200 handler shows the deployed toast', async () => {
    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    await screen.findByText('Allow HTTPS inbound')

    await userEvent.click(screen.getByRole('button', { name: /deploy/i }))
    const checkbox = await screen.findByRole('checkbox')
    await userEvent.click(checkbox)
    const deployBtns = screen.getAllByRole('button', { name: /deploy/i })
    await userEvent.click(deployBtns[deployBtns.length - 1])

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith('Firewall rules deployed')
    })
  }, 20000)

  it('apply failure surfaces the agent error and never shows the deployed toast', async () => {
    server.use(
      http.post('/api/v1/firewall/apply/:instanceId', () =>
        HttpResponse.json({ detail: 'Agent error: x' }, { status: 502 }),
      ),
    )

    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    await screen.findByText('Allow HTTPS inbound')

    await userEvent.click(screen.getByRole('button', { name: /deploy/i }))
    const checkbox = await screen.findByRole('checkbox')
    await userEvent.click(checkbox)
    const deployBtns = screen.getAllByRole('button', { name: /deploy/i })
    await userEvent.click(deployBtns[deployBtns.length - 1])

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Agent error: x')
    })
    expect(toast.success).not.toHaveBeenCalledWith('Firewall rules deployed')
  }, 20000)

  it('deploy dialog: confirm button disabled until review checkbox checked', async () => {
    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    await screen.findByText('Allow HTTPS inbound')

    // Open deploy dialog
    await userEvent.click(screen.getByRole('button', { name: /deploy/i }))

    // The dialog Deploy button should be disabled
    const dialog = await screen.findByRole('dialog')
    const deployBtnInDialog = dialog.querySelectorAll('button')
    const confirmBtn = Array.from(deployBtnInDialog).find(
      (b) => b.textContent?.includes('Deploy') && !b.textContent?.includes('Cancel'),
    )
    expect(confirmBtn).toBeDisabled()

    // Check the review checkbox
    const checkbox = screen.getByRole('checkbox')
    await userEvent.click(checkbox)

    // Now the Deploy button should be enabled
    expect(confirmBtn).not.toBeDisabled()
  })

  it('Switch toggle opens a warning confirm dialog', async () => {
    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    await screen.findByText('Allow HTTPS inbound')

    // Find the switch for the first rule
    const switches = screen.getAllByRole('switch')
    expect(switches.length).toBeGreaterThan(0)

    // Click the first switch (Allow HTTPS inbound — currently enabled)
    await userEvent.click(switches[0])

    // Confirm dialog should appear with warning message
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent(/Disable rule/)
    expect(dialog).toHaveTextContent(/Traffic matching this rule may be blocked/)
  })

  it('reorder buttons have aria-labels', async () => {
    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    await screen.findByText('Allow HTTPS inbound')

    const moveUp = screen.getAllByRole('button', { name: 'Move rule up' })
    const moveDown = screen.getAllByRole('button', { name: 'Move rule down' })

    expect(moveUp.length).toBeGreaterThan(0)
    expect(moveDown.length).toBeGreaterThan(0)
    expect(moveUp[0]).toHaveAttribute('aria-label', 'Move rule up')
    expect(moveDown[0]).toHaveAttribute('aria-label', 'Move rule down')
  })

  it('table search filters rows', async () => {
    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    await screen.findByText('Allow HTTPS inbound')

    // All three rules should be visible
    expect(screen.getByText('Allow HTTPS inbound')).toBeInTheDocument()
    expect(screen.getByText('Allow DNS outbound')).toBeInTheDocument()
    expect(screen.getByText('Default drop')).toBeInTheDocument()

    // Type in search
    const searchInput = screen.getByRole('textbox', { name: /search/i })
    await userEvent.type(searchInput, 'DNS')

    // Only DNS rule should be visible
    await waitFor(() => {
      expect(screen.queryByText('Allow HTTPS inbound')).not.toBeInTheDocument()
    })
    expect(screen.getByText('Allow DNS outbound')).toBeInTheDocument()
  })

  it('instance-notice renders when no instance selected', () => {
    useInstanceStore.setState({ selectedInstanceId: null })

    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    expect(
      screen.getByText(/Select an instance from the top bar to manage its firewall/i),
    ).toBeInTheDocument()
  })

  it('labels raw-PREROUTING guard rows with a presentation badge', async () => {
    server.use(
      http.get('/api/v1/firewall/rules/:instanceId', () =>
        HttpResponse.json([
          firewallRules[0],
          { ...firewallRules[0], id: 101, name: 'anti-spoof 10.0.0.0/8', description: null },
          { ...firewallRules[0], id: 102, name: 'loopback-guard lo', description: null },
        ]),
      ),
    )

    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    const antiSpoofRow = (await screen.findByText('anti-spoof 10.0.0.0/8')).closest(
      'tr',
    ) as HTMLTableRowElement
    expect(within(antiSpoofRow).getByText('raw PREROUTING guard (anti-spoof)')).toBeInTheDocument()

    const loopbackRow = screen.getByText('loopback-guard lo').closest('tr') as HTMLTableRowElement
    expect(within(loopbackRow).getByText('raw PREROUTING guard (loopback)')).toBeInTheDocument()

    const normalRow = screen.getByText('Allow HTTPS inbound').closest('tr') as HTMLTableRowElement
    expect(within(normalRow).queryByText(/raw PREROUTING guard/)).not.toBeInTheDocument()
  })

  it('long Service values render in full inside the fixed-width wrapping cell', async () => {
    const longPorts =
      '80,443,8000-8100,9000,9001,9002,9003,9004,9005,9006,9007,9008,9009,9010,9011,9012,9013'
    server.use(
      http.get('/api/v1/firewall/rules/:instanceId', () =>
        HttpResponse.json([
          {
            ...firewallRules[0],
            id: 41,
            name: 'Wide service rule',
            service_protocol: 'tcp',
            service_ports: longPorts,
          },
        ]),
      ),
    )

    const Wrapper = createWrapper()
    render(<FirewallRules />, { wrapper: Wrapper })

    const serviceText = await screen.findByText(`TCP:${longPorts}`)
    const cell = serviceText.closest('td') as HTMLTableCellElement
    expect(cell).toBeTruthy()
    expect(cell.className).toContain('w-40')
    expect(serviceText.className).toContain('max-w-[8rem]')
    expect(serviceText.className).toContain('[overflow-wrap:anywhere]')
    expect(serviceText.textContent).toBe(`TCP:${longPorts}`)
  })
})

/* ------------------------------------------------------------------ */
/*  Task 14 — real rule endpoints + save-versus-deploy feedback        */
/* ------------------------------------------------------------------ */

describe('FirewallRules rule mutations', () => {
  beforeEach(() => {
    // Tripwire: the legacy instance-scoped rule URLs must never be hit.
    // Method-scoped to PATCH/DELETE so the legitimate two-segment
    // POST /firewall/rules/:ruleId/move cannot match.
    server.use(
      http.patch('/api/v1/firewall/rules/:instanceId/:ruleId', () => {
        throw new Error('legacy instance-scoped PATCH /rules/:instanceId/:ruleId hit')
      }),
      http.delete('/api/v1/firewall/rules/:instanceId/:ruleId', () => {
        throw new Error('legacy instance-scoped DELETE /rules/:instanceId/:ruleId hit')
      }),
    )
  })

  it('editing a rule PATCHes /api/v1/firewall/rules/:ruleId with the body and shows the not-deployed toast', async () => {
    let patchUrl = ''
    let patchBody: Record<string, unknown> = {}
    server.use(
      http.patch('/api/v1/firewall/rules/:ruleId', async ({ request }) => {
        patchUrl = new URL(request.url).pathname
        patchBody = (await request.json()) as Record<string, unknown>
        return HttpResponse.json(firewallRules[0])
      }),
    )

    render(<FirewallRules />, { wrapper: createWrapper() })

    await openRowActions('Allow HTTPS inbound')
    await userEvent.click(await screen.findByText('Edit'))

    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Edit Firewall Rule')
    const desc = within(dialog).getByLabelText('Description')
    await userEvent.clear(desc)
    await userEvent.type(desc, 'Updated via QA')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save Rule' }))

    await waitFor(() => {
      expect(patchUrl).toBe('/api/v1/firewall/rules/1')
    })
    expect(patchBody.name).toBe('Allow HTTPS inbound')
    expect(patchBody.description).toBe('Updated via QA')
    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith('Rule updated (not deployed)')
    })
  }, 20000)

  it('confirming the toggle sends PATCH /api/v1/firewall/rules/:id with {enabled:false}', async () => {
    let patchUrl = ''
    let patchBody: Record<string, unknown> | null = null
    server.use(
      http.patch('/api/v1/firewall/rules/:ruleId', async ({ request }) => {
        patchUrl = new URL(request.url).pathname
        patchBody = (await request.json()) as Record<string, unknown>
        return HttpResponse.json({ ...firewallRules[0], enabled: false })
      }),
    )

    render(<FirewallRules />, { wrapper: createWrapper() })

    await screen.findByText('Allow HTTPS inbound')
    const row = screen.getByText('Allow HTTPS inbound').closest('tr') as HTMLTableRowElement
    await userEvent.click(within(row).getByRole('switch'))

    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent(/Disable rule/)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Disable' }))

    await waitFor(() => {
      expect(patchUrl).toBe('/api/v1/firewall/rules/1')
    })
    expect(patchBody).toEqual({ enabled: false })
    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith('Rule disabled (not deployed)')
    })
  }, 20000)

  it('deleting sends DELETE /api/v1/firewall/rules/:ruleId', async () => {
    let deleteUrl = ''
    server.use(
      http.delete('/api/v1/firewall/rules/:ruleId', ({ request }) => {
        deleteUrl = new URL(request.url).pathname
        return new HttpResponse(null, { status: 204 })
      }),
    )

    render(<FirewallRules />, { wrapper: createWrapper() })

    await openRowActions('Allow HTTPS inbound')
    await userEvent.click(await screen.findByText('Delete'))

    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

    await waitFor(() => {
      expect(deleteUrl).toBe('/api/v1/firewall/rules/1')
    })
    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith('Rule deleted (not deployed)')
    })
  }, 20000)

  it('"Move up" sends POST /api/v1/firewall/rules/:id/move?direction=up', async () => {
    let moveUrl = ''
    let moveSearch = ''
    server.use(
      http.post('/api/v1/firewall/rules/:ruleId/move', ({ request }) => {
        const url = new URL(request.url)
        moveUrl = url.pathname
        moveSearch = url.search
        return HttpResponse.json({ ok: true })
      }),
    )

    render(<FirewallRules />, { wrapper: createWrapper() })

    await openRowActions('Allow HTTPS inbound')
    await userEvent.click(await screen.findByText('Move up'))

    await waitFor(() => {
      expect(moveUrl).toBe('/api/v1/firewall/rules/1/move')
    })
    expect(moveSearch).toBe('?direction=up')
    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith('Rule moved (not deployed)')
    })
  }, 20000)

  it('delete failure shows the server message and keeps the dialog open', async () => {
    server.use(
      http.delete('/api/v1/firewall/rules/:ruleId', () =>
        HttpResponse.json({ detail: 'Rule is referenced by a NAT rule' }, { status: 500 }),
      ),
    )

    render(<FirewallRules />, { wrapper: createWrapper() })

    await openRowActions('Allow HTTPS inbound')
    await userEvent.click(await screen.findByText('Delete'))

    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Rule is referenced by a NAT rule')
    })
    expect(toast.success).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toHaveTextContent(/Are you sure you want to delete/)
  }, 20000)
})

describe('NatRules', () => {
  it('instance-notice renders when no instance selected', () => {
    useInstanceStore.setState({ selectedInstanceId: null })

    const Wrapper = createWrapper()
    render(<NatRules />, { wrapper: Wrapper })

    expect(
      screen.getByText(/Select an instance from the top bar to manage its NAT rules/i),
    ).toBeInTheDocument()
  })
})
