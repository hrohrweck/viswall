import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

/**
 * Merge Tailwind utility classes, resolving conflicts (tailwind-merge)
 * and conditionally joining (clsx).
 *
 * Use for token-class composition across the UI kit — never hand-concat
 * conditional class strings.
 */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs))
}

export function getErrMsg(err: unknown): string {
  if (
    typeof err === 'object' &&
    err !== null &&
    'response' in err
  ) {
    const response = (err as { response?: { data?: { detail?: unknown } } }).response
    if (
      typeof response === 'object' &&
      response !== null &&
      'data' in response
    ) {
      const data = (response as { data?: { detail?: unknown } }).data
      if (
        typeof data === 'object' &&
        data !== null &&
        'detail' in data
      ) {
        const detail = (data as { detail: unknown }).detail

        if (typeof detail === 'string') {
          return detail
        }

        // FastAPI 422 wire shape: detail is [{loc, msg, type}]; show the
        // unique msgs joined with '; '.
        if (Array.isArray(detail)) {
          const msgs = [
            ...new Set(
              detail
                .filter(
                  (item): item is { msg: string } =>
                    typeof item === 'object' &&
                    item !== null &&
                    'msg' in item &&
                    typeof (item as { msg?: unknown }).msg === 'string'
                )
                .map((item) => item.msg)
            ),
          ]
          if (msgs.length > 0) {
            return msgs.join('; ')
          }
        }

        // Refused-delete (409) wire shape: {message, dependents?: {table:
        // count}} — dependents render count-first, sorted by count descending.
        if (
          typeof detail === 'object' &&
          detail !== null &&
          'message' in detail &&
          typeof (detail as { message?: unknown }).message === 'string'
        ) {
          const { message, dependents } = detail as {
            message: string
            dependents?: Record<string, unknown>
          }
          if (dependents !== undefined && dependents !== null) {
            const entries = Object.entries(dependents)
              .filter((entry): entry is [string, number] => typeof entry[1] === 'number')
              .sort(([, a], [, b]) => b - a)
            if (entries.length > 0) {
              const rendered = entries
                .map(([table, count]) => `${count} ${table}`)
                .join(', ')
              return `${message}: ${rendered}`
            }
          }
          return message
        }
      }
    }
  }

  if (err instanceof Error) {
    return err.message
  }

  if (typeof err === 'string') {
    return err
  }

  return 'An unexpected error occurred'
}
