import type { SourceRef } from './types';
export const scopeStorageKey = 'ontos:knowledge-publisher:source-scopes:v1';
export interface SavedScope {
  name: string;
  refs: SourceRef[];
}
const entityTypes = new Set([
  'asset',
  'data_product',
  'data_contract',
  'ontology_concept',
  'data_domain',
]);
/** Browser-local convenience only; never stores metadata, permissions, plans or confirmations. */
export function readScopes(): SavedScope[] {
  const value: unknown = JSON.parse(localStorage.getItem(scopeStorageKey) || '[]');
  if (!Array.isArray(value) || value.length > 20) throw new Error('invalid_scope_storage');
  return value.map((scope) => {
    if (
      !scope ||
      typeof scope.name !== 'string' ||
      !scope.name.trim() ||
      !Array.isArray(scope.refs) ||
      scope.refs.length > 1000
    )
      throw new Error('invalid_scope_storage');
    return {
      name: scope.name,
      refs: scope.refs.map((ref: SourceRef) => {
        if (
          !ref ||
          !entityTypes.has(ref.entity_type) ||
          typeof ref.entity_id !== 'string' ||
          !ref.entity_id.trim()
        )
          throw new Error('invalid_scope_storage');
        return { entity_type: ref.entity_type, entity_id: ref.entity_id };
      }),
    };
  });
}
export function writeScopes(scopes: SavedScope[]) {
  localStorage.setItem(
    scopeStorageKey,
    JSON.stringify(
      scopes.map((scope) => ({
        name: scope.name,
        refs: scope.refs.map((ref) => ({ entity_type: ref.entity_type, entity_id: ref.entity_id })),
      }))
    )
  );
}
