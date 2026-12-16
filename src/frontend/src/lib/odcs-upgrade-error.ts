import type { TFunction } from 'i18next';

/** Codes of the refusals of `POST /api/data-contracts/{id}/upgrade`. */
const UPGRADE_CODES = new Set([
  'contract_not_found',
  'odcs_version_unsupported',
  'odcs_upgrade_not_newer',
  'odcs_upgrade_target_required',
  'odcs_upgrade_invalid',
  'invalid_version_format',
  'odcs_upgrade_version_taken',
]);

type CodedDetail = { code?: unknown; params?: unknown };

/**
 * The message for a failed ODCS upgrade, from the response body's `detail`:
 * a coded refusal in the user's language with its parameters, anything else
 * (a server error, a body that isn't JSON) as the generic message.
 */
export function odcsUpgradeErrorText(body: unknown, t: TFunction): string {
  const detail = (body as { detail?: unknown } | null)?.detail as CodedDetail | undefined;
  const code = typeof detail?.code === 'string' ? detail.code : null;
  if (code && UPGRADE_CODES.has(code)) {
    const params = detail?.params && typeof detail.params === 'object'
      ? detail.params as Record<string, unknown> : {};
    return t(`data-contracts:upgradeDialog.errors.${code}`, params);
  }
  return t('data-contracts:upgradeDialog.errors.failed');
}
