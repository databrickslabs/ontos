import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { conceptSubmitErrorText } from './concept-submit-error';

const t = i18n.t.bind(i18n);
const FALLBACK = 'Failed to submit for review';
const selfPick = {
  detail: {
    code: 'self_review_reviewer',
    message: "You can't pick yourself as the reviewer; pick someone else or leave it empty.",
    params: { reviewer: 'me@example.com' },
  },
};

describe('conceptSubmitErrorText', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('translates the self-review refusal into the user language', async () => {
    expect(conceptSubmitErrorText(selfPick, t, FALLBACK)).toBe(
      "You can't pick yourself as the reviewer; pick someone else or leave it empty.",
    );
    await i18n.changeLanguage('de');
    expect(conceptSubmitErrorText(selfPick, t, FALLBACK)).toBe(
      'Sie können sich nicht selbst als Prüfer auswählen; wählen Sie eine andere Person oder lassen Sie das Feld leer.',
    );
  });

  it('passes only the known params, so a server param cannot act as an i18next option', async () => {
    await i18n.changeLanguage('de');
    const withReserved = {
      detail: { ...selfPick.detail, params: { reviewer: 'me@example.com', lng: 'en', ns: 'common' } },
    };
    expect(conceptSubmitErrorText(withReserved, t, FALLBACK)).toBe(
      'Sie können sich nicht selbst als Prüfer auswählen; wählen Sie eine andere Person oder lassen Sie das Feld leer.',
    );
  });

  it('translates an app-wide server error too', async () => {
    await i18n.changeLanguage('de');
    const body = { detail: { code: 'user_token_required', message: 'English token text' } };
    expect(conceptSubmitErrorText(body, t, FALLBACK)).toMatch(/^Diese Anfrage benötigt Ihr Databricks-Zugriffstoken/);
  });

  it('shows a plain detail as is, an unknown code by its message, and anything else as the fallback', () => {
    expect(conceptSubmitErrorText({ detail: 'Concept not found' }, t, FALLBACK)).toBe('Concept not found');
    expect(
      conceptSubmitErrorText({ detail: { code: 'other', message: 'Other text' } }, t, FALLBACK),
    ).toBe('Other text');
    expect(conceptSubmitErrorText({ detail: { code: 'other' } }, t, FALLBACK)).toBe(FALLBACK);
    expect(conceptSubmitErrorText({}, t, FALLBACK)).toBe(FALLBACK);
    expect(conceptSubmitErrorText(null, t, FALLBACK)).toBe(FALLBACK);
  });
});
