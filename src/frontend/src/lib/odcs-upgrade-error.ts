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
    // A count that isn't a number finds no plural form: the generic message
    return t(`data-contracts:upgradeDialog.errors.${code}`, {
      ...params, defaultValue: t('data-contracts:upgradeDialog.errors.failed') });
  }
  return t('data-contracts:upgradeDialog.errors.failed');
}

/** Codes of the warnings of a successful upgrade (`upgradeWarnings`). */
const UPGRADE_WARNING_CODES = new Set([
  'odcs_upgrade_preexisting_errors',
]);

/**
 * The warnings of a successful ODCS upgrade, from the response's
 * `upgradeWarnings`, each in the user's language with its parameters. A code
 * the UI doesn't know is left out.
 */
export function odcsUpgradeWarningTexts(body: unknown, t: TFunction): string[] {
  const warnings = (body as { upgradeWarnings?: unknown } | null)?.upgradeWarnings;
  if (!Array.isArray(warnings)) return [];
  return warnings.flatMap((warning) => {
    const coded = warning as CodedDetail | null;
    const code = typeof coded?.code === 'string' ? coded.code : null;
    if (!code || !UPGRADE_WARNING_CODES.has(code)) return [];
    const params = coded?.params && typeof coded.params === 'object'
      ? coded.params as Record<string, unknown> : {};
    // A count that isn't a number finds no plural form: left out
    const text = t(`data-contracts:upgradeDialog.warnings.${code}`, { ...params, defaultValue: '' });
    return text ? [text] : [];
  });
}
