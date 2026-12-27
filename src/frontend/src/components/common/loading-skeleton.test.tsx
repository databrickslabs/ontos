import { render, screen } from '@testing-library/react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import '@/i18n/config';
import { LoadingSkeleton, SkeletonLine } from './list-view-skeleton';
import { ContentSkeleton } from './content-skeleton';

describe('LoadingSkeleton', () => {
  it('is busy, says it is loading and hides the bones from screen readers', () => {
    const { container } = render(
      <LoadingSkeleton>
        <SkeletonLine height="h-10" />
      </LoadingSkeleton>,
    );
    expect(container.firstElementChild).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByRole('status')).toHaveTextContent('Loading...');
    expect(container.querySelector('[aria-hidden="true"] .animate-pulse, [aria-hidden="true"] div')).not.toBeNull();
  });

  it('reads a label instead of the default text', () => {
    render(<LoadingSkeleton label="Loading connections"><SkeletonLine /></LoadingSkeleton>);
    expect(screen.getByRole('status')).toHaveTextContent('Loading connections');
  });

  it('mounts its status empty, so the text arrives as a change screen readers announce', () => {
    // Without effects (the first paint), the live region is there but empty
    const html = renderToStaticMarkup(<LoadingSkeleton><SkeletonLine /></LoadingSkeleton>);
    expect(html).toContain('role="status"></span>');
  });
});

describe('ContentSkeleton announce', () => {
  it('leaves out the status with announce={false}, still busy', () => {
    const { container } = render(
      <ContentSkeleton loading announce={false}>
        <p>Sample</p>
      </ContentSkeleton>,
    );
    expect(screen.queryByRole('status')).toBeNull();
    expect(container.firstElementChild).toHaveAttribute('aria-busy', 'true');
  });

  it('announces by default', () => {
    render(<ContentSkeleton loading><p>Sample</p></ContentSkeleton>);
    expect(screen.getByRole('status')).toHaveTextContent('Loading...');
  });
});
