/**
 * A panel's load-error toast waits for the detail page's entity (#1661): shown
 * once the entity has loaded, dropped when the panel unmounts first (the page
 * shows not-found or the error instead).
 */
import { useEffect } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { EntityLoadProvider, useLoadErrorToast, type EntityLoadStatus } from './entity-load-context';

const toast = vi.hoisted(() => vi.fn());
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

const panel: { fail: (title: string) => void } = { fail: () => {} };
function Panel({ onReady }: { onReady: (fail: (title: string) => void) => void }) {
  const loadErrorToast = useLoadErrorToast();
  useEffect(() => onReady((title) => loadErrorToast({ title, variant: 'destructive' })), [onReady, loadErrorToast]);
  return null;
}
const ready = (fail: (title: string) => void) => {
  panel.fail = fail;
};
const fail = (title: string) => panel.fail(title);

function Page({ status, showPanel = true, entityId = 'e-1' }: { status: EntityLoadStatus; showPanel?: boolean; entityId?: string }) {
  return (
    <EntityLoadProvider status={status} entityId={entityId}>
      {showPanel && <Panel onReady={ready} />}
    </EntityLoadProvider>
  );
}

describe('useLoadErrorToast', () => {
  it('toasts at once outside a detail page', () => {
    render(<Panel onReady={ready} />);
    act(() => fail('Load failed'));
    expect(toast).toHaveBeenCalledWith({ title: 'Load failed', variant: 'destructive' });
  });

  it('toasts at once when the entity has loaded', () => {
    render(<Page status="loaded" />);
    act(() => fail('Load failed'));
    expect(toast).toHaveBeenCalledTimes(1);
  });

  it('holds the toast while the entity loads and shows it once it has loaded', () => {
    const { rerender } = render(<Page status="loading" />);
    act(() => fail('Load failed'));
    expect(toast).not.toHaveBeenCalled();
    rerender(<Page status="loaded" />);
    expect(toast).toHaveBeenCalledWith({ title: 'Load failed', variant: 'destructive' });
  });

  it('drops a held toast when the panel unmounts (the entity is missing)', () => {
    const { rerender } = render(<Page status="loading" />);
    act(() => fail('Load failed'));
    rerender(<Page status="loading" showPanel={false} />);
    rerender(<Page status="loaded" showPanel={false} />);
    expect(toast).not.toHaveBeenCalled();
  });

  it('drops a held toast when the page switches to another entity', () => {
    const { rerender } = render(<Page status="loading" entityId="v1" />);
    act(() => fail('Load failed'));
    // e.g. another version: the panel stays mounted and loads again
    rerender(<Page status="loading" entityId="v2" />);
    rerender(<Page status="loaded" entityId="v2" />);
    expect(toast).not.toHaveBeenCalled();
  });

  it('shows every failure held while the entity loads', () => {
    const { rerender } = render(<Page status="loading" />);
    act(() => fail('Owners failed'));
    act(() => fail('Owners failed again'));
    rerender(<Page status="loaded" />);
    expect(toast).toHaveBeenCalledTimes(2);
  });

  it('drops a failure that arrives after the panel unmounted', () => {
    const { unmount } = render(<Page status="loaded" />);
    const lateFail = panel.fail;
    unmount();
    lateFail('Load failed');
    expect(toast).not.toHaveBeenCalled();
  });
});
