import { serverErrorText } from '@/lib/server-error-text';

const MAX_JSON_LENGTH = 200;

/**
 * The text of a FastAPI `detail`, as useApi shows it: a string as is, a
 * structured `{code, message}` by its message, a validation list as
 * "loc → msg" entries; `null` when there is none.
 */
export function detailText(detail: unknown): string | null {
  if (typeof detail === 'string') return detail || null;
  if (Array.isArray(detail) && detail.length > 0) {
    return detail
      .map((d: { loc?: unknown; msg?: unknown }) => {
        const loc = Array.isArray(d?.loc) ? d.loc.join(' → ') : '';
        const msg = typeof d?.msg === 'string' ? d.msg : JSON.stringify(d);
        return loc ? `${loc}: ${msg}` : msg;
      })
      .join('; ');
  }
  if (detail && typeof detail === 'object') {
    const { message } = detail as { message?: unknown };
    if (typeof message === 'string' && message) return message;
  }
  return null;
}

/**
 * The text of a caught error for a toast or an inline message: an Error's
 * message (String() would prefix it with "Error: "), a string as is, a
 * server error body in the user's language or by its detail or message;
 * anything else as (shortened) JSON instead of "[object Object]".
 */
export function errorText(err: unknown): string {
  if (err instanceof Error) return err.message || err.name;
  if (typeof err === 'string') return err;
  if (typeof err === 'object' && err !== null) {
    const translated = serverErrorText(err);
    if (translated) return translated;
    const { message, detail } = err as { message?: unknown; detail?: unknown };
    const fromDetail = detailText(detail);
    if (fromDetail) return fromDetail;
    if (typeof message === 'string' && message) return message;
    try {
      const json = JSON.stringify(err);
      return json.length > MAX_JSON_LENGTH ? `${json.slice(0, MAX_JSON_LENGTH)}…` : json;
    } catch {
      return Object.prototype.toString.call(err);
    }
  }
  return String(err);
}
