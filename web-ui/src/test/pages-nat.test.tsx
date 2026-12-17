import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { toast } from 'sonner'
import { server } from './msw/node'
import { natRules } from './msw/fixtures'
import { useInstanceStore } from '../stores/instance'
import { NatRules } from '../pages/NatRules'

/**
 * NatRules page tests — Task 17.
 *
 * Covers the create modal's clean payload (trimmed name, null for empty
 * optional fields, only the type-relevant target), resetting both targets
 * when the type changes, and the readable 422 failure path.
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

async function openCreateModal() {
  render(<NatRules />, { wrapper: createWrapper() })
  await screen.findByText(natRules[0].name)
  await userEvent.click(screen.getByRole('button', { name: /add nat rule/i }))
  const dialog = await screen.findByRole('dialog')
  return dialog
}

describe('NatRules create form', () => {
  it('creating an SNAT sends a clean payload and shows the success toast', async () => {
    let postUrl = ''
    let postBody: Record<string, unknown> | null = null
    server.use(
      http.post('/api/v1/firewall/nat/:instanceId', async ({ request }) => {
        postUrl = new URL(request.url).pathname
        postBody = (await request.json()) as Record<string, unknown>
        return HttpResponse.json(
          {
            ...natRules[0],
            id: 99,
            name: 'Office SNAT',
            type: 'snat',
            to_source: '203.0.113.10',
            to_destination: null,
          },
          { status: 201 },
        )
      }),
    )

    const dialog = await openCreateModal()
    await userEvent.type(within(dialog).getByLabelText(/^name/i), '  Office SNAT  ')
    await userEvent.type(within(dialog).getByLabelText('To Source'), ' 203.0.113.10 ')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create' }))

    await waitFor(() => {
      expect(postUrl).toBe('/api/v1/firewall/nat/1')
    })
    expect(postBody).toEqual({
      name: 'Office SNAT',
      type: 'snat',
      enabled: true,
      interface: null,
      source_network: null,
      dest_network: null,
      to_source: '203.0.113.10',
      to_destination: null,
      service_protocol: 'any',
      service_ports: null,
    })
    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith('NAT rule created')
    })
  })

  it('switching SNAT -> DNAT clears the target input', async () => {
    const dialog = await openCreateModal()

    const toSource = within(dialog).getByLabelText('To Source') as HTMLInputElement
    await userEvent.type(toSource, '203.0.113.10')
    expect(toSource.value).toBe('203.0.113.10')

    await userEvent.selectOptions(within(dialog).getByLabelText('Type'), 'dnat')

    const toDestination = within(dialog).getByLabelText('To Destination') as HTMLInputElement
    expect(toDestination.value).toBe('')
    expect(within(dialog).queryByLabelText('To Source')).not.toBeInTheDocument()
  })

  it('422 failure shows the server message and keeps the modal open', async () => {
    server.use(
      http.post('/api/v1/firewall/nat/:instanceId', () =>
        HttpResponse.json(
          { detail: [{ loc: ['body', 'to_source'], msg: "invalid NAT target: 'x'" }] },
          { status: 422 },
        ),
      ),
    )

    const dialog = await openCreateModal()
    await userEvent.type(within(dialog).getByLabelText(/^name/i), 'Bad SNAT')
    await userEvent.type(within(dialog).getByLabelText('To Source'), 'x')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create' }))

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("invalid NAT target: 'x'")
    })
    expect(toast.success).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})
