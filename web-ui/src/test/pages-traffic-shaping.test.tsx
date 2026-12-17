import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from './msw/node'
import { useInstanceStore } from '../stores/instance'
import { toast } from 'sonner'
import { TrafficShaping } from '../pages/TrafficShaping'

/**
 * TrafficShaping page tests — Task 21.
 *
 * Covers the create save path's success feedback and the failure path where
 * the server message is surfaced via toast and the dialog stays open.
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

/*  ResizeObserver polyfill — Switch → Radix useSize                            */

let originalResizeObserver: typeof globalThis.ResizeObserver
beforeAll(() => {
  originalResizeObserver = globalThis.ResizeObserver
  globalThis.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof globalThis.ResizeObserver
})
afterAll(() => {
  globalThis.ResizeObserver = originalResizeObserver
})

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
  // Policy stats are irrelevant to these tests; keep the enabled policy's
  // stats query from dialing the real dev server.
  server.use(
    http.get('/api/v1/firewall/qos/:instanceId/:policyId/stats', () =>
      HttpResponse.json({ queues: [] }),
    ),
  )
})

async function openCreateDialog() {
  await screen.findByText('wan-shaping')
  await userEvent.click(screen.getByRole('button', { name: /add policy/i }))
  const dialog = await screen.findByRole('dialog')
  const nameInput = within(dialog).getAllByRole('textbox')[0]
  await userEvent.type(nameInput, 'lan-shaping')
  return dialog
}

describe('TrafficShaping', () => {
  it('creating a policy shows the existing success toast', async () => {
    server.use(
      http.post('/api/v1/firewall/qos/1', () =>
        HttpResponse.json({ id: 2, name: 'lan-shaping' }, { status: 201 }),
      ),
    )

    const Wrapper = createWrapper()
    render(<TrafficShaping />, { wrapper: Wrapper })

    const dialog = await openCreateDialog()
    await userEvent.click(within(dialog).getByRole('button', { name: /^create$/i }))

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith('QoS policy created')
    })
    expect(toast.error).not.toHaveBeenCalled()
  }, 20000)

  it('creating a policy failure shows the server message and keeps the dialog open', async () => {
    server.use(
      http.post('/api/v1/firewall/qos/1', () =>
        HttpResponse.json({ detail: 'Policy name already exists' }, { status: 500 }),
      ),
    )

    const Wrapper = createWrapper()
    render(<TrafficShaping />, { wrapper: Wrapper })

    const dialog = await openCreateDialog()
    await userEvent.click(within(dialog).getByRole('button', { name: /^create$/i }))

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Policy name already exists')
    })
    expect(toast.success).not.toHaveBeenCalledWith('QoS policy created')
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('New QoS Policy')).toBeInTheDocument()
  }, 20000)
})
