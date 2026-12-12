/**
 * The diff modal marks the files Sync All deleted as orphans (#258).
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';

import '@/i18n/config';
import { GitDiffModal } from './git-diff-modal';

describe('GitDiffModal', () => {
  it('shows an orphaned badge on the files Sync All deleted only', async () => {
    globalThis.fetch = vi.fn(async () => ({
      ok: true,
      json: async () => ({
        pending_changes_count: 3,
        changed_files: [
          { path: 'contracts/retired-v1-0-0.yaml', change_type: 'deleted', orphaned: true },
          { path: 'contracts/old-v1-0-0.yaml', change_type: 'deleted', orphaned: false },
          { path: 'contracts/orders-v1-0-0.yaml', change_type: 'added', orphaned: false },
        ],
      }),
    })) as unknown as typeof fetch;

    render(<GitDiffModal open onOpenChange={() => {}} onPush={async () => {}} isPushing={false} />);

    const orphan = (await screen.findByText('contracts/retired-v1-0-0.yaml')).parentElement!;
    expect(within(orphan).getByText('Orphaned')).toBeInTheDocument();
    for (const path of ['contracts/old-v1-0-0.yaml', 'contracts/orders-v1-0-0.yaml']) {
      expect(within(screen.getByText(path).parentElement!).queryByText('Orphaned')).toBeNull();
    }
  });
});
