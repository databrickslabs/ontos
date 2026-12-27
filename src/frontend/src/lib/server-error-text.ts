import i18n from 'i18next';

/** Code of an unexpected server error; the backend keeps the exception's text in its log. */
export const INTERNAL_ERROR_CODE = 'internal_error';

const parsed = (body: unknown): any => {
  if (typeof body !== 'string') return body;
  try {
    return JSON.parse(body);
  } catch {
    return null;
  }
};

/**
 * The text of an unexpected server error (`{detail, code: 'internal_error',
 * params: {errorId}}`) in the user's language, or `null` for any other error.
 * Takes the parsed JSON body or its raw text.
 */
export function internalErrorText(body: unknown): string | null {
  const error = parsed(body);
  if (!error || typeof error !== 'object' || error.code !== INTERNAL_ERROR_CODE) return null;
  const english = typeof error.detail === 'string' ? error.detail : '';
  if (!i18n.isInitialized) return english || null;
  const params = error.params && typeof error.params === 'object' ? error.params : {};
  return String(i18n.t('errors:internalError', { ...params, defaultValue: english }));
}

/** Code of a request that needs the user's Databricks token and has none. */
export const USER_TOKEN_REQUIRED_CODE = 'user_token_required';

/**
 * The text of a request refused for a missing user token
 * (`{detail: {code: 'user_token_required', message}}`) in the user's language,
 * or `null` for any other error. Takes the parsed JSON body or its raw text.
 */
export function userTokenRequiredText(body: unknown): string | null {
  const error = parsed(body);
  const detail = error && typeof error === 'object' ? error.detail : null;
  if (!detail || typeof detail !== 'object' || detail.code !== USER_TOKEN_REQUIRED_CODE) {
    return null;
  }
  const english = typeof detail.message === 'string' ? detail.message : '';
  if (!i18n.isInitialized) return english || null;
  return String(i18n.t('errors:userTokenRequired', { defaultValue: english }));
}

/** Code of a value outside the tag's possible_values (422, `params: {tag, value, allowed}`). */
export const TAG_VALUE_NOT_ALLOWED_CODE = 'tag_value_not_allowed';

/**
 * The text of a tag value the tag doesn't allow (`{detail: {code, message, params}}`)
 * in the user's language, or `null` for any other error. Takes the parsed JSON body or its raw text.
 */
export function tagValueNotAllowedText(body: unknown): string | null {
  const error = parsed(body);
  const detail = error && typeof error === 'object' ? error.detail : null;
  if (!detail || typeof detail !== 'object' || detail.code !== TAG_VALUE_NOT_ALLOWED_CODE) {
    return null;
  }
  const english = typeof detail.message === 'string' ? detail.message : '';
  if (!i18n.isInitialized) return english || null;
  const params = detail.params && typeof detail.params === 'object' ? detail.params : {};
  const allowed = Array.isArray(params.allowed) ? params.allowed.join(', ') : '';
  return String(i18n.t('errors:tagValueNotAllowed', { ...params, allowed, defaultValue: english }));
}

/**
 * Codes of a quality rule refused on save (#1101) and of a quality measurement
 * whose rule or column links are refused (#898), with their `errors:` keys.
 */
export const QUALITY_RULE_ERROR_KEYS: Record<string, string> = {
  quality_rule_origin_invalid: 'errors:qualityRuleOriginInvalid',
  quality_rule_arguments_invalid: 'errors:qualityRuleArgumentsInvalid',
  quality_item_check_not_found: 'errors:qualityItemCheckNotFound',
  quality_item_property_not_found: 'errors:qualityItemPropertyNotFound',
  quality_item_property_mismatch: 'errors:qualityItemPropertyMismatch',
  quality_item_link_other_entity: 'errors:qualityItemLinkOtherEntity',
  quality_item_link_not_supported: 'errors:qualityItemLinkNotSupported',
  quality_result_score_missing: 'errors:qualityResultScoreMissing',
  quality_result_check_ambiguous: 'errors:qualityResultCheckAmbiguous',
  quality_result_check_duplicate: 'errors:qualityResultCheckDuplicate',
  quality_item_run_duplicate: 'errors:qualityItemRunDuplicate',
  // runs of the authored rules (#2236)
  quality_run_no_executable_rules: 'errors:qualityRunNoExecutableRules',
  quality_run_in_progress: 'errors:qualityRunInProgress',
  quality_run_job_not_enabled: 'errors:qualityRunJobNotEnabled',
  quality_run_jobs_unavailable: 'errors:qualityRunJobsUnavailable',
  quality_run_job_start_failed: 'errors:qualityRunJobStartFailed',
};

/**
 * The text of a quality rule refused on save (an unknown origin, arguments that are
 * not an object) or of a quality measurement whose links are refused, in the user's
 * language, or `null` for any other error.
 */
export function qualityRuleErrorText(body: unknown): string | null {
  const error = parsed(body);
  const detail = error && typeof error === 'object' ? error.detail : null;
  const key = detail && typeof detail === 'object' ? QUALITY_RULE_ERROR_KEYS[detail.code] : undefined;
  if (!key) return null;
  const english = typeof detail.message === 'string' ? detail.message : '';
  if (!i18n.isInitialized) return english || null;
  const params = detail.params && typeof detail.params === 'object' ? detail.params : {};
  const allowed = Array.isArray(params.allowed) ? params.allowed.join(', ') : '';
  return String(i18n.t(key, { ...params, allowed, defaultValue: english }));
}

/**
 * An app-wide server error (an unexpected error, a missing user token), a refused
 * tag value or a refused quality rule, in the user's language, or `null` for any other error.
 */
export function serverErrorText(body: unknown): string | null {
  return internalErrorText(body) ?? userTokenRequiredText(body) ?? tagValueNotAllowedText(body)
    ?? qualityRuleErrorText(body);
}
