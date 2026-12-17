import { describe, it, expect } from 'vitest'
import { getErrMsg } from '../lib/utils'

function axiosLike(data: unknown): unknown {
  return { response: { data } }
}

describe('getErrMsg structured API errors', () => {
  it('returns a plain string detail as-is', () => {
    expect(getErrMsg(axiosLike({ detail: 'Instance not found' }))).toBe('Instance not found')
  })

  it('renders a FastAPI 422 detail array as its msg value', () => {
    const err = axiosLike({
      detail: [
        { loc: ['body', 'to_destination'], msg: "invalid NAT target: ''", type: 'value_error' },
      ],
    })
    expect(getErrMsg(err)).toBe("invalid NAT target: ''")
  })

  it('joins unique msg values from a 422 detail array with "; "', () => {
    const err = axiosLike({
      detail: [
        { loc: ['body', 'name'], msg: 'Field required', type: 'missing' },
        { loc: ['body', 'to_destination'], msg: "invalid NAT target: ''", type: 'value_error' },
        { loc: ['body', 'name'], msg: 'Field required', type: 'missing' },
      ],
    })
    expect(getErrMsg(err)).toBe("Field required; invalid NAT target: ''")
  })

  it('appends 409 dependents count-first, sorted by count descending', () => {
    const err = axiosLike({
      detail: {
        message: 'Instance still has dependent objects. Delete or move them first.',
        dependents: { firewall_rules: 3, mail_domain: 1 },
      },
    })
    expect(getErrMsg(err)).toBe(
      'Instance still has dependent objects. Delete or move them first.: 3 firewall_rules, 1 mail_domain'
    )
  })

  it('falls back to the generic message for a detail object without a message', () => {
    expect(getErrMsg(axiosLike({ detail: { code: 'x' } }))).toBe('An unexpected error occurred')
  })

  it('falls back to the generic message for a non-error input', () => {
    expect(getErrMsg({ something: true })).toBe('An unexpected error occurred')
  })
})
