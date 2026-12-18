import type { TFunction } from 'i18next';
import { serverErrorText } from '@/lib/server-error-text';

/**
 * Codes of a refused concept submit-for-review (`semantic-models:submitReview.errors`),
 * each with the params its text may use. Only those are passed to `t`, so a server
 * param can't act as an i18next option (`lng`, `ns`, `count`, ...).
 */
const SUBMIT_ERROR_PARAMS: Record<string, readonly string[]> = {
  self_review_reviewer: ['reviewer'],
};

/**
 * The message for a refused concept submit-for-review, from its JSON body.
 * A submit code (e.g. `self_review_reviewer`: the submitter picked themselves as
 * the reviewer, param `reviewer`) or an app-wide server error (`serverErrorText`)
 * is translated; any other `detail` is shown by its text; anything else gives `fallback`.
 */
export function conceptSubmitErrorText(body: unknown, t: TFunction, fallback: string): string {
  const detail = body && typeof body === 'object' ? (body as any).detail : null;
  const allowed =
    detail && typeof detail === 'object' && typeof detail.code === 'string'
      ? SUBMIT_ERROR_PARAMS[detail.code]
      : undefined;
  if (allowed) {
    const message = typeof detail.message === 'string' && detail.message ? detail.message : fallback;
    const raw = detail.params && typeof detail.params === 'object' ? detail.params : {};
    const params = Object.fromEntries(allowed.filter((k) => k in raw).map((k) => [k, raw[k]]));
    return String(
      t(`semantic-models:submitReview.errors.${detail.code}`, { ...params, defaultValue: message }),
    );
  }
  const appWide = serverErrorText(body);
  if (appWide) return appWide;
  if (typeof detail === 'string' && detail) return detail;
  if (detail && typeof detail === 'object' && typeof detail.message === 'string' && detail.message) {
    return detail.message;
  }
  return fallback;
}
