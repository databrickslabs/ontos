import { describe, it, expect } from 'vitest';
import { act, render } from '@testing-library/react';

import { SectionGate } from './section-gate';
import { useReportContentState, type ContentState, type OnContentState } from '@/hooks/use-report-content-state';

/** Stand-in for a self-loading panel: reports whatever state the test sets. */
function FakePanel({ state, onContentState }: { state: ContentState; onContentState?: OnContentState }) {
  useReportContentState(onContentState, state);
  return <div>panel ({state})</div>;
}

const section = (container: HTMLElement) => container.querySelector('[data-section="quality"]') as HTMLElement | null;

describe('SectionGate', () => {
  it("renders nothing for 'hide'", () => {
    const { container } = render(
      <SectionGate section="quality" render="hide">{() => <div>panel</div>}</SectionGate>,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("renders the section for 'show' without asking for content state", () => {
    let received: OnContentState | undefined = () => {};
    const { container } = render(
      <SectionGate section="quality" render="show">
        {(onContentState) => {
          received = onContentState;
          return <div>panel</div>;
        }}
      </SectionGate>,
    );
    expect(section(container)).toBeVisible();
    expect(received).toBeUndefined();
  });

  it('renders no wrapper when the section has nothing to render', () => {
    const { container } = render(<SectionGate section="quality" render="show">{() => false}</SectionGate>);
    expect(container).toBeEmptyDOMElement();
  });

  it("keeps a 'showIfContent' section hidden while loading and when empty", () => {
    const { container, rerender } = render(
      <SectionGate section="quality" render="showIfContent">
        {(onContentState) => <FakePanel state="loading" onContentState={onContentState} />}
      </SectionGate>,
    );
    expect(section(container)).not.toBeVisible();
    rerender(
      <SectionGate section="quality" render="showIfContent">
        {(onContentState) => <FakePanel state="empty" onContentState={onContentState} />}
      </SectionGate>,
    );
    expect(section(container)).not.toBeVisible();
  });

  it("shows a 'showIfContent' section once it has content, and keeps it shown", () => {
    const gate = (state: ContentState) => (
      <SectionGate section="quality" render="showIfContent">
        {(onContentState) => <FakePanel state={state} onContentState={onContentState} />}
      </SectionGate>
    );
    const { container, rerender } = render(gate('loading'));
    act(() => rerender(gate('content')));
    expect(section(container)).toBeVisible();
    act(() => rerender(gate('empty')));
    expect(section(container)).toBeVisible();
  });

  it('hides the section again when the entity changes', () => {
    const gate = (entity: string, state: ContentState) => (
      <SectionGate section="quality" resetKey={entity} render="showIfContent">
        {(onContentState) => <FakePanel state={state} onContentState={onContentState} />}
      </SectionGate>
    );
    const { container, rerender } = render(gate('product-a', 'content'));
    expect(section(container)).toBeVisible();
    act(() => rerender(gate('product-b', 'loading')));
    expect(section(container)).not.toBeVisible();
    act(() => rerender(gate('product-b', 'empty')));
    expect(section(container)).not.toBeVisible();
    act(() => rerender(gate('product-b', 'content')));
    expect(section(container)).toBeVisible();
  });
});
