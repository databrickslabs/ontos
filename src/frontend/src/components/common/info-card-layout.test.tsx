import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';

import { InfoCardLayout } from './info-card-layout';

/** ResizeObserver that reports one fixed width when observing starts. */
function stubResizeObserver(width: number) {
  vi.stubGlobal('ResizeObserver', class {
    constructor(private cb: ResizeObserverCallback) {}
    observe() {
      this.cb([{ contentRect: { width } } as ResizeObserverEntry], this as unknown as ResizeObserver);
    }
    disconnect() {}
    unobserve() {}
  });
}

afterEach(() => vi.unstubAllGlobals());

describe('InfoCardLayout', () => {
  it('puts the aside next to the content when the card is wide', () => {
    stubResizeObserver(900);
    render(<InfoCardLayout aside={<span>owners</span>}>fields</InfoCardLayout>);
    expect(screen.getByTestId('info-card-aside').parentElement).toHaveAttribute('data-layout', 'side-by-side');
  });

  it('stacks the aside below the content when the card is narrow, whatever the viewport', () => {
    stubResizeObserver(400);
    render(<InfoCardLayout aside={<span>owners</span>}>fields</InfoCardLayout>);
    expect(screen.getByTestId('info-card-aside').parentElement).toHaveAttribute('data-layout', 'stacked');
  });

  it('renders only the content without an aside', () => {
    stubResizeObserver(400);
    render(<InfoCardLayout>fields</InfoCardLayout>);
    expect(screen.getByText('fields')).toBeInTheDocument();
    expect(screen.queryByTestId('info-card-aside')).not.toBeInTheDocument();
  });
});
