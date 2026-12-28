import type { TFunction } from 'i18next';

const parsed = (body: unknown): any => {
  if (typeof body !== 'string') return body;
  try {
    return JSON.parse(body);
  } catch {
    return null;
  }
};

/** Codes of the contract custom-property route refusals (`data-contracts:customPropertyErrors`). */
const CUSTOM_PROPERTY_ERROR_KEYS: Record<string, string> = {
  reserved_custom_property: 'data-contracts:customPropertyErrors.reservedCustomProperty',
};

/**
 * The message for a contract custom-property write refused because it names a compliance
 * values entry (`detail = {code: 'reserved_custom_property', message, params: {property}}`),
 * which only an ODCS import writes. `null` for any other error. Takes the parsed JSON body or
 * its raw text.
 */
export function contractCustomPropertyErrorText(body: unknown, t: TFunction): string | null {
  const error = parsed(body);
  const detail = error && typeof error === 'object' ? error.detail : null;
  if (!detail || typeof detail !== 'object' || !CUSTOM_PROPERTY_ERROR_KEYS[detail.code]) {
    return null;
  }
  const params = detail.params && typeof detail.params === 'object' ? detail.params : {};
  return String(
    t(CUSTOM_PROPERTY_ERROR_KEYS[detail.code], { ...params, defaultValue: detail.message ?? '' }),
  );
}
