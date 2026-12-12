/**
 * A refused commit shows its reason as text (#1984): a coded `detail`
 * (`{code, message}`) is translated, an unknown code falls back to its message,
 * and a non-text `detail` (e.g. a 422 list) to the generic error, instead of
 * handing an object to React.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '@/i18n/config';
import CommitDraftDialog from './commit-draft-dialog';
import { commitErrorText } from './commit-error-text';

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

const DIFF = {
  parent_version: '1.0.0',
  parent_status: 'active',
  suggested_bump: 'patch',
  analysis: { summary: 'Added a column', breaking_changes: [], new_features: [], fixes: [] },
};

const json = (status: number, body: unknown) =>
  Promise.resolve(new Response(JSON.stringify(body), {
    status, headers: { 'Content-Type': 'application/json' },
  }));

const mockFetch = (commitStatus: number, commitBody: unknown) => {
  const fetchMock = vi.fn((url: string) => (
    url.endsWith('/diff-from-parent') ? json(200, DIFF) : json(commitStatus, commitBody)
  ));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
};

const commit = async () => {
  render(
    <CommitDraftDialog
      isOpen onOpenChange={() => {}} contractId="d1" contractName="Orders" onSuccess={() => {}}
    />,
  );
  fireEvent.click(await screen.findByRole('button', { name: /Commit Version 1\.0\.1/ }));
};

afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('CommitDraftDialog refusals', () => {
  it('translates a missing version', async () => {
    const fetchMock = mockFetch(400, {
      detail: { code: 'new_version_required', message: 'new_version is required' },
    });

    await commit();

    expect(await screen.findByText('A version is required to commit the draft.')).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith('/api/data-contracts/d1/commit', expect.anything());
  });

  it('translates a missing change summary', async () => {
    mockFetch(400, {
      detail: { code: 'change_summary_required', message: 'change_summary is required' },
    });

    await commit();

    expect(
      await screen.findByText('A change summary is required to commit the draft.'),
    ).toBeTruthy();
  });

  it('shows the message of an unknown code', async () => {
    mockFetch(400, { detail: { code: 'something_new', message: 'Server says no' } });

    await commit();

    expect(await screen.findByText('Server says no')).toBeTruthy();
  });

  it('shows a plain text detail as is', async () => {
    mockFetch(403, { detail: 'Only the draft owner can commit this draft' });

    await commit();

    expect(await screen.findByText('Only the draft owner can commit this draft')).toBeTruthy();
  });

  it('shows the generic error for a list detail', async () => {
    mockFetch(422, { detail: [{ loc: ['body'], msg: 'Field required', type: 'missing' }] });

    await commit();

    await waitFor(() => expect(screen.getByText('Failed to commit draft')).toBeTruthy());
  });
});

describe('commitErrorText', () => {
  const t = (key: string, defaultValue: string) => String(i18n.t(key, { defaultValue }));

  beforeEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('translates a known code in the user language', async () => {
    await i18n.loadLanguages('de');
    await i18n.changeLanguage('de');

    expect(commitErrorText({ code: 'new_version_required', message: 'x' }, 'fallback', t))
      .toBe(String(i18n.t('data-contracts:commit.errors.newVersionRequired')));
    expect(commitErrorText({ code: 'new_version_required', message: 'x' }, 'fallback', t))
      .not.toBe('A version is required to commit the draft.');
  });

  it('does not treat object prototype names as codes', () => {
    expect(commitErrorText({ code: 'toString', message: 'Server text' }, 'fallback', t))
      .toBe('Server text');
  });

  it('falls back for an empty or missing detail', () => {
    expect(commitErrorText('', 'fallback', t)).toBe('fallback');
    expect(commitErrorText(undefined, 'fallback', t)).toBe('fallback');
    expect(commitErrorText({ code: 'new_version_required' }, 'fallback', t))
      .toBe('A version is required to commit the draft.');
  });
});
