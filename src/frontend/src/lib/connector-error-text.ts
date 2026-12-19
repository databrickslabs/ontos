import i18n from 'i18next';

/**
 * Codes the connectors return (test result `error`, save refusal
 * `detail.code`) that have a text in `settings:connectors.errors.<code>`.
 */
export const CONNECTOR_ERROR_CODES = [
  'odf_repository_url_missing',
  'odf_repository_url_invalid',
  'odf_repository_unreachable',
  'odf_object_not_found',
  'odf_object_too_large',
  'odf_block_hash_invalid',
  'odf_block_hash_mismatch',
  'odf_hash_algorithm_unsupported',
  'odf_block_undecodable',
  'odf_block_malformed',
  'odf_sequence_mismatch',
  'odf_seed_missing',
  'odf_seed_repeated',
  'odf_seed_missing_id',
  'odf_dataset_kind_invalid',
  'odf_event_kind_mismatch',
  'odf_chain_cycle',
  'odf_chain_too_long',
  'odf_chain_limit_invalid',
  'odf_dataset_id_mismatch',
] as const;

const KNOWN = new Set<string>(CONNECTOR_ERROR_CODES);

/**
 * The text of a connector error code in the user's language; any other text
 * (an unknown code, a free message) is returned as it is.
 */
export function connectorErrorText(code: string | null | undefined): string | undefined {
  if (!code) return undefined;
  if (!KNOWN.has(code) || !i18n.isInitialized) return code;
  return String(i18n.t(`settings:connectors.errors.${code}`, { defaultValue: code }));
}
