// Codes of a refused commit, with the key of their translated text (#1984)
const COMMIT_ERROR_KEYS = new Map<string, string>([
  ['new_version_required', 'data-contracts:commit.errors.newVersionRequired'],
  ['change_summary_required', 'data-contracts:commit.errors.changeSummaryRequired'],
])

/**
 * The text of an error response's `detail`: a plain string, or a coded
 * `{code, message}` (translated when the code is known), else the fallback.
 */
export function commitErrorText(
  detail: unknown,
  fallback: string,
  t: (key: string, defaultValue: string) => string,
): string {
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const { code, message } = detail as { code?: unknown; message?: unknown }
    const english = typeof message === 'string' && message ? message : fallback
    const key = typeof code === 'string' ? COMMIT_ERROR_KEYS.get(code) : undefined
    return key ? t(key, english) : english
  }
  return fallback
}
