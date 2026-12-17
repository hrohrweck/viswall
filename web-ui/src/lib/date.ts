const HAS_ZONE = /[zZ]$|[+-]\d{2}:?\d{2}$/

/** Parse an API timestamp. The backend stores naive UTC (no offset suffix), so offset-less strings are read as UTC. */
export function parseUtc(value: string | number | Date): Date {
  if (value instanceof Date) return value
  if (typeof value === 'number') return new Date(value)
  return HAS_ZONE.test(value) ? new Date(value) : new Date(`${value}Z`)
}
