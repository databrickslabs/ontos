import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18next from 'i18next';
import { I18nextProvider, initReactI18next } from 'react-i18next';

import en from '@/i18n/locales/en/access-policies.json';
import type { DutyStatus } from '@/types/access-policy';
import DutiesPanel from './duties-panel';

vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: vi.fn(), post: vi.fn() }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

const i18n = i18next.createInstance();
i18n.use(initReactI18next).init({
  lng: 'en',
  resources: { en: { 'access-policies': en } },
  interpolation: { escapeValue: false },
});

const ack = (parties: DutyStatus['parties']): DutyStatus => ({
  action: 'ontos:acknowledgeTerms',
  label: 'Acknowledge terms',
  fulfilled: false,
  can_fulfill: true,
  fulfilled_by_assignee_only: true,
  parties,
});

const panel = (duties: DutyStatus[]) =>
  render(
    <I18nextProvider i18n={i18n}>
      <DutiesPanel agreementId="a1" initial={duties} />
    </I18nextProvider>,
  );

describe('DutiesPanel', () => {
  it('shows each party of an acceptance on its own (#1195)', () => {
    panel([
      ack([
        { party: 'user:ana@example.com', fulfilled: true, can_be_fulfilled: true },
        { party: 'user:bob@example.com', fulfilled: false, can_be_fulfilled: true },
        { party: 'group:contractors', fulfilled: false, can_be_fulfilled: false },
      ]),
    ]);
    const items = screen.getByTestId('duty-parties').querySelectorAll('li');
    expect([...items].map((li) => li.textContent)).toEqual([
      'ana@example.com: accepted',
      'bob@example.com: not accepted yet',
      "group:contractors: a group can't accept — only a named user can",
    ]);
  });

  it('lists no parties for a single-party acceptance', () => {
    panel([ack([{ party: 'user:ana@example.com', fulfilled: false, can_be_fulfilled: true }])]);
    expect(screen.queryByTestId('duty-parties')).toBeNull();
    expect(screen.getByRole('button', { name: 'Accept the terms' })).toBeTruthy();
  });
});
