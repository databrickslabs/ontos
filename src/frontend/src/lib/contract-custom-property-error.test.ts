/**
 * A contract custom-property write refused for naming a compliance values entry
 * (`reserved_custom_property`) is explained in the user's language (#2157).
 */
import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { contractCustomPropertyErrorText } from './contract-custom-property-error';

const reserved = {
  detail: {
    code: 'reserved_custom_property', message: 'x',
    params: { property: 'ontosComplianceValuesUnmatched' },
  },
};

describe('contractCustomPropertyErrorText', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('names the reserved property', () => {
    expect(contractCustomPropertyErrorText(reserved, i18n.t)).toBe(
      'The custom property ontosComplianceValuesUnmatched is reserved: only an ODCS import '
        + 'writes it.',
    );
  });

  it('is translated in the user language, from the raw text', async () => {
    await i18n.changeLanguage('pt');
    expect(contractCustomPropertyErrorText(JSON.stringify(reserved), i18n.t)).toBe(
      'A propriedade personalizada ontosComplianceValuesUnmatched é reservada: só uma '
        + 'importação ODCS a grava.',
    );
  });

  it('leaves any other error alone', () => {
    expect(contractCustomPropertyErrorText({ detail: { code: 'other' } }, i18n.t)).toBeNull();
    expect(contractCustomPropertyErrorText('not json', i18n.t)).toBeNull();
  });
});
