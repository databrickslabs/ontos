/**
 * The group picker preselects the type's default only while nothing is set:
 * a pick made before the preselecting effect has run must stay.
 *
 * The Radix Select hangs in jsdom, so it is replaced by a native select.
 */
import { useState } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import LifecycleGroupPicker from './lifecycle-group-picker';
import type { LifecycleStageGroup } from '@/types/lifecycle-stage-groups';

vi.mock('@/components/ui/select', () => ({
  Select: ({ value, onValueChange, children }: any) => (
    <select aria-label="group" value={value ?? ''} onChange={(e) => onValueChange(e.target.value)}>
      <option value="" />
      {children}
    </select>
  ),
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: ({ children }: any) => <>{children}</>,
  SelectItem: ({ value, children }: any) => <option value={value}>{children}</option>,
}));

const group = (id: string, isDefault: boolean): LifecycleStageGroup => ({
  id, name: id, entity_type: 'asset', is_default_for_type: isDefault, transitions: [],
  stages: [{ key: 'draft', label: 'Draft', category: 'draft', color: null, order: 0,
    is_initial: true }],
}) as any;
const GROUPS = [group('g-default', true), group('g-other', false)];

let setGroups: (g: LifecycleStageGroup[]) => void;
let readValue: () => string | null;

function Harness({ initial }: { initial?: string | null }) {
  const [groups, setG] = useState<LifecycleStageGroup[]>([]);
  const [value, setValue] = useState<string | null>(initial ?? null);
  setGroups = setG;
  readValue = () => value;
  return <LifecycleGroupPicker groups={groups} value={value} onChange={setValue} />;
}

const select = () => screen.getByRole('combobox', { hidden: true }) as HTMLSelectElement;

describe('LifecycleGroupPicker early pick', () => {
  afterEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  });

  it('keeps a group picked on the commit that shows the picker', async () => {
    render(<Harness />);
    // Groups arrive outside act, as from a fetch: the picker's passive effect
    // is still pending when the DOM shows the select
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = false;
    let picked = false;
    const done = new Promise<void>((resolve) => {
      const observer = new MutationObserver(() => {
        const el = document.querySelector('select');
        if (!el || picked) return;
        picked = true;
        observer.disconnect();
        fireEvent.change(el, { target: { value: 'g-other' } });
        resolve();
      });
      observer.observe(document.body, { childList: true, subtree: true });
    });
    setGroups(GROUPS);
    await done;
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });

    expect(readValue()).toBe('g-other');
    expect(select().value).toBe('g-other');
  });

  it('preselects the default when the user does not pick', async () => {
    render(<Harness />);
    await act(async () => { setGroups(GROUPS); });
    expect(readValue()).toBe('g-default');
    expect(select().value).toBe('g-default');
  });

  it('never overwrites an existing value', async () => {
    render(<Harness initial="g-other" />);
    await act(async () => { setGroups(GROUPS); });
    expect(readValue()).toBe('g-other');
  });
});
