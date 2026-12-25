/** Helpers of the ontology lint findings (see components/knowledge/ontology-lint-panel.tsx). */

const shortName = (value: unknown): string => {
  const text = String(value ?? '');
  return text.split(/[#/:]/).filter(Boolean).pop() ?? text;
};

/** Params of a finding as the translated text wants them: IRIs short, lists joined. */
export function displayParams(params: Record<string, unknown>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(params ?? {})) {
    if (Array.isArray(value)) out[key] = value.map(shortName).join(', ');
    else if (value === null || value === undefined) out[key] = '';
    else if (key === 'target' || key === 'other' || key === 'datatype') out[key] = shortName(value);
    else out[key] = String(value);
  }
  if (Array.isArray(params?.members)) {
    out.cycle = (params.members as unknown[]).map(shortName).join(' -> ');
  }
  return out;
}
