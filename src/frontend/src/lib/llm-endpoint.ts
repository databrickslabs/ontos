// LLM_ENDPOINT: a Unity Gateway model service has a three-part name
// (system.ai.<model>); anything else is a legacy serving endpoint (see
// backend common/llm_client.py, resolve_llm_target).
const MODEL_SERVICE_NAME = /^[^.\s`]+\.[^.\s`]+\.[^.\s`]+$/;
const LEGACY_PPT_PREFIX = 'databricks-';

export function legacyLlmEndpoint(value: string): { legacy: boolean; suggestion: string | null } {
  const name = value.trim();
  if (!name || MODEL_SERVICE_NAME.test(name)) return { legacy: false, suggestion: null };
  const model = name.startsWith(LEGACY_PPT_PREFIX) ? name.slice(LEGACY_PPT_PREFIX.length) : '';
  return { legacy: true, suggestion: model ? `system.ai.${model}` : null };
}
