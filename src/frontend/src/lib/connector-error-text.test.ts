import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { CONNECTOR_ERROR_CODES, connectorErrorText } from './connector-error-text';

const LOCALES = ['en', 'de', 'es', 'fr', 'it', 'ja', 'nl', 'pt'];

describe('connectorErrorText', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('translates a connector code into the user language', async () => {
    await i18n.changeLanguage('pt');
    expect(connectorErrorText('odf_repository_unreachable')).toBe(
      'Não foi possível acessar o repositório.',
    );
  });

  it('gives every code a text in every locale', async () => {
    for (const lng of LOCALES) {
      await i18n.changeLanguage(lng);
      for (const code of CONNECTOR_ERROR_CODES) {
        const text = connectorErrorText(code);
        expect(text, `${lng}/${code}`).toBeTruthy();
        expect(text, `${lng}/${code}`).not.toBe(code);
      }
    }
  });

  it('returns an unknown code or message as it is, and nothing for empty', () => {
    expect(connectorErrorText('some_new_code')).toBe('some_new_code');
    expect(connectorErrorText('Connection refused')).toBe('Connection refused');
    expect(connectorErrorText(null)).toBeUndefined();
    expect(connectorErrorText('')).toBeUndefined();
  });
});
