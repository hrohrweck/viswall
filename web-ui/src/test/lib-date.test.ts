import { describe, it, expect } from 'vitest'
import { parseUtc } from '../lib/date'

describe('parseUtc naive-UTC API timestamps', () => {
  it('reads an offset-less timestamp as UTC', () => {
    expect(parseUtc('2026-12-16T18:27:07').getTime()).toBe(Date.UTC(2026, 11, 16, 18, 27, 7))
  })

  it('reads Z and explicit offsets as the same instant', () => {
    expect(parseUtc('2026-12-16T18:27:07Z').getTime()).toBe(Date.UTC(2026, 11, 16, 18, 27, 7))
    expect(parseUtc('2026-12-16T19:27:07+01:00').getTime()).toBe(Date.UTC(2026, 11, 16, 18, 27, 7))
  })

  it('passes numbers and Date inputs through unchanged', () => {
    const ms = Date.UTC(2026, 11, 16, 18, 27, 7)
    expect(parseUtc(ms).getTime()).toBe(ms)
    const d = new Date(ms)
    expect(parseUtc(d)).toBe(d)
  })

  it('parses a date-only string as midnight UTC', () => {
    expect(parseUtc('2026-12-16').getTime()).toBe(Date.UTC(2026, 11, 16))
  })

  it('yields an invalid Date for an empty string', () => {
    expect(Number.isNaN(parseUtc('').getTime())).toBe(true)
  })
})
