import { fireEvent, waitFor } from '@testing-library/react';
import { expect } from 'vitest';

/** The native select (the tests' stand-in for the Radix Select) offering `value`. */
export type SelectWith = (value: string) => HTMLSelectElement | undefined;

/**
 * Picks `groupId` in a dialog's LifecycleGroupPicker and waits until the
 * status picker offers the group's stages with `firstStage` selected.
 *
 * The picker preselects the type's default group in an effect. `waitFor` can
 * resolve on the commit that shows the picker, before that effect has run; the
 * change event then flushes the effect, whose default overwrites the pick (the
 * shard-3 flake after #1519). The effect only fires while no group is set, so
 * picking again until the stages show is deterministic: a pick made after it
 * sticks, and a pick that never sticks still fails.
 */
export async function pickLifecycleGroup(
  selectWith: SelectWith,
  groupId: string,
  firstStage: string,
): Promise<void> {
  await waitFor(() => {
    if (selectWith(firstStage)?.value !== firstStage) {
      const picker = selectWith(groupId);
      expect(picker).toBeDefined();
      fireEvent.change(picker!, { target: { value: groupId } });
    }
    expect(selectWith(firstStage)?.value).toBe(firstStage);
  }, { timeout: 5000 });
}
