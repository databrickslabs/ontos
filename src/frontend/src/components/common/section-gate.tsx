import * as React from 'react';

import type { SectionRender } from '@/lib/detail-sections';
import type { OnContentState } from '@/hooks/use-report-content-state';

interface SectionGateProps {
  /** From `getSectionRender()`. */
  render: SectionRender;
  /** Value of the `data-section` marker (see `lib/detail-sections.ts`). */
  section: string;
  /**
   * The entity the section belongs to. Detail views are reused when the route switches
   * to another entity, so content seen for one entity must not keep the section shown
   * for the next.
   */
  resetKey?: string;
  /** Renders the section; pass `onContentState` on to the self-loading panel. */
  children: (onContentState: OnContentState | undefined) => React.ReactNode;
}

/**
 * Renders a detail-view section according to its `SectionRender`.
 *
 * For `showIfContent` the section is mounted but hidden until its panel reports
 * `content`, so the panel can load its data without a skeleton that appears and
 * then disappears. Once shown it stays shown (e.g. when the user picks an empty
 * month in the costs panel).
 */
export function SectionGate({ resetKey, ...props }: SectionGateProps) {
  // Keyed by entity, so content seen for one entity can't keep the section shown
  // for the next one when the route reuses the view.
  return <SectionGateInner key={resetKey ?? ''} {...props} />;
}

function SectionGateInner({ render, section, children }: Omit<SectionGateProps, 'resetKey'>) {
  const [hasContent, setHasContent] = React.useState(false);
  const onContentState = React.useCallback<OnContentState>((state) => {
    if (state === 'content') setHasContent(true);
  }, []);

  if (render === 'hide') return null;
  const content = children(render === 'show' ? undefined : onContentState);
  // Sections that are missing their own data (e.g. no description) render nothing,
  // so an empty wrapper doesn't add a gap to the parent's `space-y-*`.
  if (content === null || content === undefined || content === false || content === '') return null;
  if (render === 'show') return <div data-section={section}>{content}</div>;
  return (
    <div data-section={section} hidden={!hasContent}>
      {content}
    </div>
  );
}
