const PROP_PREFIX = 'prop_'

const isEmpty = (val: unknown) => val === '' || val === null || val === undefined

/**
 * Properties to send when an asset is edited in its form dialog, with
 * `properties_mode: 'merge'` (#1629).
 *
 * The form shows only the fields of the asset type's ontology schema, while an
 * asset can store more (an imported column keeps `data_type`, `nullable`, ...).
 * The server merges: only the fields the user changed from the value the form
 * opened with are sent, a cleared one as null (removed), so the stored ones the
 * form doesn't show are kept without the dialog sending them back. `values` and
 * `defaults` are the form values, properties prefixed with `prop_`. Undefined
 * when no property changed.
 */
export function editedProperties(
  values: Record<string, any>,
  defaults: Record<string, any>,
): Record<string, any> | undefined {
  const edited: Record<string, any> = {}
  for (const [key, val] of Object.entries(values)) {
    if (!key.startsWith(PROP_PREFIX) || val === defaults[key]) continue
    edited[key.slice(PROP_PREFIX.length)] = isEmpty(val) ? null : val
  }
  return Object.keys(edited).length > 0 ? edited : undefined
}

/** Properties of a new asset: the non-empty `prop_` form values. */
export function newAssetProperties(values: Record<string, any>): Record<string, any> {
  const properties: Record<string, any> = {}
  for (const [key, val] of Object.entries(values)) {
    if (key.startsWith(PROP_PREFIX) && !isEmpty(val)) {
      properties[key.slice(PROP_PREFIX.length)] = val
    }
  }
  return properties
}
