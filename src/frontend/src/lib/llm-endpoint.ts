// LLM_ENDPOINT: a Unity Gateway model service has a three-part name
// (system.ai.<model>); anything else is a legacy serving endpoint (see
// backend common/llm_client.py, resolve_llm_target).
const MODEL_SERVICE_NAME = /^[^.\s`]+\.[^.\s`]+\.[^.\s`]+$/;
const LEGACY_PPT_PREFIX = 'databricks-';

export interface LegacyLlmEndpoint {
  /** The value is a legacy serving endpoint name (not a three-part model service). */
  legacy: boolean;
  /** The system.ai model service that replaces a databricks-* endpoint, if known. */
  suggestion: string | null;
}

export function legacyLlmEndpoint(value: string): LegacyLlmEndpoint {
  const name = value.trim();
  if (!name || MODEL_SERVICE_NAME.test(name)) return { legacy: false, suggestion: null };
  const model = name.startsWith(LEGACY_PPT_PREFIX) ? name.slice(LEGACY_PPT_PREFIX.length) : '';
  return { legacy: true, suggestion: model ? `system.ai.${model}` : null };
}
