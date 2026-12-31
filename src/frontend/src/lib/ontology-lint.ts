/** Helpers of the ontology lint findings (see components/knowledge/ontology-lint-panel.tsx). */

const shortName = (value: unknown): string => {
  const text = String(value ?? '');
  return text.split(/[#/:]/).filter(Boolean).pop() ?? text;
};

// Params that hold one IRI: shown by their local name.
const IRI_PARAMS = new Set(['target', 'other', 'via', 'datatype']);

/** Params of a finding as the translated text wants them: IRIs short, lists joined. */
export function displayParams(params: Record<string, unknown>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(params ?? {})) {
    if (Array.isArray(value)) out[key] = value.map(shortName).join(', ');
    else if (value === null || value === undefined) out[key] = '';
    else if (IRI_PARAMS.has(key)) out[key] = shortName(value);
    else out[key] = String(value);
  }
  if (Array.isArray(params?.members)) {
    // The classes of a cycle, as a set: the order says nothing about the path.
    const shown = (params.members as unknown[]).map(shortName).join(', ');
    const more = Number(params.total ?? 0) - (params.members as unknown[]).length;
    out.cycle = more > 0 ? `${shown}, … (+${more})` : shown;
  }
  return out;
}
