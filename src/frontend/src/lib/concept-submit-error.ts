import type { TFunction } from 'i18next';

/** Codes of a refused concept submit-for-review (`semantic-models:submitReview.errors`). */
const SUBMIT_ERROR_CODES = new Set(['self_review_reviewer']);

/**
 * The message for a refused concept submit-for-review, from its JSON body.
 * A coded `detail = {code, message, params}` (e.g. `self_review_reviewer`: the
 * submitter picked themselves as the reviewer, param `reviewer`) is translated;
 * a plain string `detail` is shown as is; anything else gives `fallback`.
 */
export function conceptSubmitErrorText(body: unknown, t: TFunction, fallback: string): string {
  const detail = body && typeof body === 'object' ? (body as any).detail : null;
  if (typeof detail === 'string' && detail) return detail;
  if (!detail || typeof detail !== 'object') return fallback;
  const message = typeof detail.message === 'string' && detail.message ? detail.message : fallback;
  if (!SUBMIT_ERROR_CODES.has(detail.code)) return message;
  const params = detail.params && typeof detail.params === 'object' ? detail.params : {};
  return String(
    t(`semantic-models:submitReview.errors.${detail.code}`, { ...params, defaultValue: message }),
  );
}
