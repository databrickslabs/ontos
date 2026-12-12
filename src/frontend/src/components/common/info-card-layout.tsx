import * as React from 'react';

import { cn } from '@/lib/utils';

interface InfoCardLayoutProps {
  /** The card's main content: key/value grid, tags, linked concepts… */
  children: React.ReactNode;
  /** Right-hand column, e.g. `EntityOwnersColumn`. */
  aside?: React.ReactNode;
  className?: string;
}

/**
 * Body of a detail view's info card: main content on the left and an `aside` column on
 * the right, separated by a vertical divider. On narrow screens the aside stacks below
 * with a horizontal divider. Shared by every entity with owners (#1829).
 */
export function InfoCardLayout({ children, aside, className }: InfoCardLayoutProps) {
  if (!aside) return <div className={className}>{children}</div>;
  return (
    <div className={cn('flex flex-col gap-4 lg:flex-row lg:gap-6', className)}>
      <div className="min-w-0 flex-1">{children}</div>
      <div
        className="border-t pt-4 lg:w-64 lg:shrink-0 lg:border-l lg:border-t-0 lg:pl-6 lg:pt-0"
        data-testid="info-card-aside"
      >
        {aside}
      </div>
    </div>
  );
}
