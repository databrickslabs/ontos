/**
 * The domain sync page and its result summary are in the user's language.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

import i18n from '@/i18n/config';
import SyncDomainsView, { syncMessageText, syncSummaryText } from './sync-domains';

const api = vi.hoisted(() => ({
  get: async () => ({ data: [] }),
  post: async () => ({ data: null }),
  toast: () => {},
}));

vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: api.get, post: api.post }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: api.toast }) }));

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('syncSummaryText', () => {
  const result = { created: 2, matched: 1, skipped: 0, errors: 0 };

  it('is one sentence in Portuguese, with the errors only when there were any', async () => {
    await i18n.changeLanguage('pt');
    expect(syncSummaryText(result, i18n.t)).toBe('Criados: 2, vinculados: 1, ignorados: 0.');
    expect(syncSummaryText({ ...result, errors: 3 }, i18n.t)).toBe(
      'Criados: 2, vinculados: 1, ignorados: 0, erros: 3.',
    );
  });

  it('keeps the English sentence in English', () => {
    expect(syncSummaryText(result, i18n.t)).toBe('Created: 2, matched: 1, skipped: 0.');
  });
});

describe('SyncDomainsView', () => {
  it('shows the page in Portuguese', async () => {
    await i18n.changeLanguage('pt');
    render(<SyncDomainsView />);

    expect(await screen.findByRole('heading', { name: 'Sincronizar domínios' })).toBeInTheDocument();
    expect(screen.getByText('Importar do Unity Catalog')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Pré-visualizar' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Aplicar' })).toBeInTheDocument();
    expect(screen.queryByText('Preview')).not.toBeInTheDocument();
  });

  it('describes the export flow, anchor and top-level target after switching direction', async () => {
    render(<SyncDomainsView />);
    expect(await screen.findByText('Place under')).toBeInTheDocument();
    expect(screen.getByText('Unity Catalog → Ontos')).toBeInTheDocument();
    expect(screen.getByText('Top level (no parent)')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('radio', { name: /Export to Unity Catalog/ }));

    expect(await screen.findByText('Anchor')).toBeInTheDocument();
    expect(
      screen.getByText(
        'Its children become UC roots; their children become subdomains, down to five levels.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('Ontos → Unity Catalog')).toBeInTheDocument();
    expect(screen.getByText('Top-level domains')).toBeInTheDocument();
    expect(screen.queryByText('Place under')).not.toBeInTheDocument();
  });
});

describe('syncMessageText', () => {
  it('translates a reason code with its params', async () => {
    await i18n.changeLanguage('pt');
    const text = syncMessageText(
      i18n.t, 'tag_policy_limit_reached', { tag_key: 'Finance/Tax' }, 'English text',
    );
    expect(text).toBe(
      'A conta atingiu o limite de políticas de tag; ' +
      'a política de tag "Finance/Tax" não foi criada.',
    );
  });

  it('keeps the slash of a tag key unescaped', () => {
    expect(syncMessageText(i18n.t, 'tag_policy_missing', { tag_key: 'Finance/Tax' }, null))
      .toBe('The tag policy "Finance/Tax" does not exist in Unity Catalog.');
  });

  it('falls back to the English text for a code it does not know', () => {
    expect(syncMessageText(i18n.t, 'brand_new_code', {}, 'English text')).toBe('English text');
  });

  it('returns the plain text when there is no code', () => {
    expect(syncMessageText(i18n.t, null, null, 'Plain')).toBe('Plain');
  });
});

describe('SyncDomainsView results', () => {
  const nodes = [
    { name: 'Tax', level: 2, action: 'error', tag_key: 'Finance/Tax',
      reason: 'English', reason_code: 'tag_policy_limit_reached',
      reason_params: { tag_key: 'Finance/Tax' } },
    { name: 'L6', level: 6, action: 'skip', reason: 'English', reason_code: 'too_deep',
      reason_params: { level: 6, max: 5 } },
  ];

  it('shows reasons, warnings and tag keys in the user language', async () => {
    api.post = (async (url: string) => ({
      data: url.includes('preview')
        ? {
          direction: 'export_to_uc', nodes, to_create: 1, to_match: 0, to_skip: 1,
          warnings: [
            { code: 'too_deep_summary', message: 'English', params: { total: 1, max: 5 } },
          ],
        }
        : {
          direction: 'export_to_uc', created: 0, matched: 0, skipped: 1, errors: 1,
          error_messages: ['English'], nodes,
        },
    })) as any;
    await i18n.changeLanguage('pt');
    render(<SyncDomainsView />);
    fireEvent.click(await screen.findByRole('radio', { name: /Exportar para o Unity Catalog/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Pré-visualizar' }));

    expect(
      await screen.findByText(/1 domínio\(s\) abaixo de 5 níveis foram ignorados/),
    ).toBeInTheDocument();
    expect(screen.getByText('Finance/Tax')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Aplicar' }));

    expect(
      await screen.findByText(/Tax: A conta atingiu o limite de políticas de tag/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/aceita até 5 níveis; este domínio está no nível 6/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/English/)).not.toBeInTheDocument();
  });
});
