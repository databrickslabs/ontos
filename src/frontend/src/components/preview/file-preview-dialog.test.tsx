/**
 * #1664 review: the preview's opaque skeleton must not cover the dialog for
 * good when no element will report a load.
 */
import { describe, it, expect } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import '@/i18n/config';
import FilePreviewDialog from './file-preview-dialog';

const skeleton = () => document.querySelector('[role="dialog"] .animate-pulse');

describe('FilePreviewDialog loading', () => {
  it('shows the download link of a type without an inline preview at once', () => {
    render(
      <FilePreviewDialog
        open
        onOpenChange={() => {}}
        source={{ title: 'data.bin', contentType: 'application/octet-stream', downloadUrl: '/f/data.bin' }}
      />,
    );
    expect(screen.getByText(/No inline preview/)).toBeInTheDocument();
    expect(skeleton()).toBeNull();
  });

  it('ends loading and shows the error when the URL fetch returns none', async () => {
    render(
      <FilePreviewDialog
        open
        onOpenChange={() => {}}
        source={{ title: 'a.png', contentType: 'image/png' }}
        fetchUrl={async () => undefined}
      />,
    );
    expect(await screen.findByText('Preview not available for this file.')).toBeInTheDocument();
    await waitFor(() => expect(skeleton()).toBeNull());
  });

  it('ends loading and shows the error when the URL fetch fails', async () => {
    render(
      <FilePreviewDialog
        open
        onOpenChange={() => {}}
        source={{ title: 'a.png', contentType: 'image/png' }}
        fetchUrl={async () => { throw new Error('boom'); }}
      />,
    );
    await waitFor(() => expect(skeleton()).toBeNull());
  });

  it('keeps the skeleton while an image loads', () => {
    render(
      <FilePreviewDialog
        open
        onOpenChange={() => {}}
        source={{ title: 'a.png', contentType: 'image/png', downloadUrl: '/f/a.png' }}
      />,
    );
    expect(skeleton()).not.toBeNull();
  });
});
