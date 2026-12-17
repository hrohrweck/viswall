import { beforeAll, afterAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { toast } from 'sonner'
import { MailClassificationView } from '../pages/Mail/MailClassificationView'
import { server } from './msw/node'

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

function Wrapper({ children }: { children: React.ReactNode }) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

beforeEach(() => {
  vi.mocked(toast.success).mockClear()
  vi.mocked(toast.error).mockClear()
})

describe('MailClassificationView action feedback', () => {
  it('shows the server message when the deliver action fails', async () => {
    server.use(
      http.post('/api/v1/mail/messages/:messageId/action', () =>
        HttpResponse.json({ detail: 'Message action rejected: message already delivered' }, { status: 500 }),
      ),
    )

    const user = userEvent.setup()
    render(<MailClassificationView domainId={1} />, { wrapper: Wrapper })

    const deliverButtons = await screen.findAllByTitle('Deliver')
    await user.click(deliverButtons[0])

    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: /deliver/i }))

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Message action rejected: message already delivered')
    })
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('shows the server message when the reclassify action fails', async () => {
    server.use(
      http.post('/api/v1/mail/messages/:messageId/reclassify', () =>
        HttpResponse.json({ detail: 'Classifier unavailable' }, { status: 500 }),
      ),
    )

    const user = userEvent.setup()
    render(<MailClassificationView domainId={1} />, { wrapper: Wrapper })

    const reclassifyButtons = await screen.findAllByTitle('Reclassify')
    await user.click(reclassifyButtons[0])

    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: /reclassify/i }))

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Classifier unavailable')
    })
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('keeps the success toast when the action succeeds', async () => {
    const user = userEvent.setup()
    render(<MailClassificationView domainId={1} />, { wrapper: Wrapper })

    const deliverButtons = await screen.findAllByTitle('Deliver')
    await user.click(deliverButtons[0])

    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: /deliver/i }))

    await waitFor(() => {
      expect(toast.success).toHaveBeenCalledWith('Message delivered')
    })
    expect(toast.error).not.toHaveBeenCalled()
  })
})
