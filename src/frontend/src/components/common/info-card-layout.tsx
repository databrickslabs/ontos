import * as React from 'react';

import { cn } from '@/lib/utils';

interface InfoCardLayoutProps {
  /** The card's main content: key/value grid, tags, linked concepts… */
  children: React.ReactNode;
  /** Right-hand column, e.g. `EntityOwnersColumn`. */
  aside?: React.ReactNode;
  className?: string;
}

/** Card width below which the aside stacks under the content (aside 16rem + gap + ~28rem). */
const SIDE_BY_SIDE_MIN_WIDTH = 720;

/**
 * Body of a detail view's info card: main content on the left and an `aside` column on
 * the right, separated by a vertical divider. When the card is narrow the aside stacks
 * below with a horizontal divider. Shared by every entity with owners (#1829).
 *
 * The switch follows the card's own width, not the viewport: detail views also render
 * inside Settings and next to the Ask Ontos panel, where a wide window still leaves a
 * narrow card.
 */
export function InfoCardLayout({ children, aside, className }: InfoCardLayoutProps) {
  const ref = React.useRef<HTMLDivElement>(null);
  const [sideBySide, setSideBySide] = React.useState(true);
  const hasAside = aside != null;

  React.useLayoutEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    // The observer reports the initial size before paint, so there is no layout jump.
    const observer = new ResizeObserver(([entry]) => {
      setSideBySide(entry.contentRect.width >= SIDE_BY_SIDE_MIN_WIDTH);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasAside]);

  if (!hasAside) return <div className={className}>{children}</div>;
  return (
    <div
      ref={ref}
      className={cn('flex gap-4', sideBySide ? 'flex-row gap-6' : 'flex-col', className)}
      data-layout={sideBySide ? 'side-by-side' : 'stacked'}
    >
      <div className="min-w-0 flex-1">{children}</div>
      <div
        className={cn(sideBySide ? 'w-64 shrink-0 border-l pl-6' : 'border-t pt-4')}
        data-testid="info-card-aside"
      >
        {aside}
      </div>
    </div>
  );
}
