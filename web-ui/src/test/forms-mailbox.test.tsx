import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { MailboxForm } from '../components/forms/MailboxForm'

describe('MailboxForm — browser credential autofill', () => {
  /* ── 1. Autocomplete attributes keep saved credentials out of the form ── */
  it('marks the Username and Password inputs so browsers do not autofill saved credentials', () => {
    render(<MailboxForm domain="example.com" onSubmit={vi.fn()} onCancel={vi.fn()} />)

    expect(screen.getByLabelText('Username')).toHaveAttribute('autocomplete', 'off')
    expect(screen.getByLabelText('Password')).toHaveAttribute('autocomplete', 'new-password')
  })

  /* ── 2. Existing validation is preserved: a full address is rejected ──── */
  it('still rejects alice@test.example with the local-part message and does not submit', async () => {
    const user = userEvent.setup()
    const spy = vi.fn()
    render(<MailboxForm domain="test.example" onSubmit={spy} onCancel={vi.fn()} />)

    await user.type(screen.getByLabelText('Username'), 'alice@test.example')
    await user.click(screen.getByRole('button', { name: 'Create' }))

    expect(
      await screen.findByText('Enter the local part only (without @domain)'),
    ).toBeInTheDocument()
    expect(spy).not.toHaveBeenCalled()
  })
})
