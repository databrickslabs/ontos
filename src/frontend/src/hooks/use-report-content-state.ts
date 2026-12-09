import * as React from 'react';

/** What a self-loading panel reports about its data (see `SectionGate`). */
export type ContentState = 'loading' | 'empty' | 'content';

export type OnContentState = (state: ContentState) => void;

/** Reports `state` to `onContentState` whenever it changes. */
export function useReportContentState(
  onContentState: OnContentState | undefined,
  state: ContentState,
) {
  React.useEffect(() => {
    onContentState?.(state);
  }, [onContentState, state]);
}
