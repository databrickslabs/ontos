import { create } from 'zustand';
import { persist, createJSONStorage } from 'zustand/middleware';

import type { LineageDirection } from '@/components/lineage/lineage-toolbar';
import type { LineageDetail } from '@/components/lineage/layout';
import { DEFAULT_VIEW_OPTIONS } from '@/components/lineage/highlight';
import type { ViewOptions } from '@/components/lineage/highlight';

/**
 * Business lineage view preferences, persisted per browser. Depth and detail
 * (the toolbar's Entities / Structure / Fields mode) are remembered per user:
 * until a user picks one, the view uses the defaults below. Per-graph state
 * (selection, zoom/pan, dragged positions) is not stored. Embedded views that
 * pin direction/depth (e.g. impact analysis) keep local state and never read or
 * write this store.
 */

/** A user's last depth and detail choice; unset fields fall back to the defaults. */
export interface LineageUserChoice {
  maxDepth?: number;
  detail?: LineageDetail;
}

interface LineagePreferencesState {
  direction: LineageDirection;
  viewOptions: ViewOptions;
  /** With a selection: only the path (true) or everything, rest dimmed (false) */
  focusMode: boolean;
  /** Last depth / detail per user key (see `lineageUserKey`) */
  byUser: Record<string, LineageUserChoice>;

  setDirection: (direction: LineageDirection) => void;
  setUserMaxDepth: (userKey: string, maxDepth: number) => void;
  setUserDetail: (userKey: string, detail: LineageDetail) => void;
  setViewOptions: (viewOptions: ViewOptions) => void;
  setFocusMode: (focusMode: boolean) => void;
}

/** Entities mode: one row per entity, so a product's graph stays readable. */
export const DEFAULT_LINEAGE_DETAIL: LineageDetail = 'entities';

/** Depth for entity types without their own entry in SOURCE_REACHING_DEPTH. */
export const DEFAULT_LINEAGE_DEPTH = 2;

/**
 * Relationship hops from an entity of this type to its source systems: the
 * depth the lineage view opens at until the user picks one. A Data Product
 * needs 4 (#1623).
 */
export const SOURCE_REACHING_DEPTH: Record<string, number> = {
  DataProduct: 4,
};

export function defaultLineageDepth(entityType: string): number {
  return SOURCE_REACHING_DEPTH[entityType] ?? DEFAULT_LINEAGE_DEPTH;
}

/** Key a user's choices by email (then username); one shared key when unknown. */
export function lineageUserKey(user: { email?: string | null; username?: string | null } | null | undefined): string {
  return (user?.email || user?.username || '').toLowerCase() || '_anonymous';
}

export const DEFAULT_LINEAGE_PREFERENCES = {
  direction: 'both' as LineageDirection,
  viewOptions: DEFAULT_VIEW_OPTIONS,
  focusMode: true,
  byUser: {} as Record<string, LineageUserChoice>,
};

export const useLineagePreferencesStore = create<LineagePreferencesState>()(
  persist(
    (set) => ({
      ...DEFAULT_LINEAGE_PREFERENCES,

      setDirection: (direction) => set({ direction }),
      setUserMaxDepth: (userKey, maxDepth) =>
        set((s) => ({ byUser: { ...s.byUser, [userKey]: { ...s.byUser[userKey], maxDepth } } })),
      setUserDetail: (userKey, detail) =>
        set((s) => ({ byUser: { ...s.byUser, [userKey]: { ...s.byUser[userKey], detail } } })),
      setViewOptions: (viewOptions) => set({ viewOptions }),
      setFocusMode: (focusMode) => set({ focusMode }),
    }),
    {
      name: 'lineage-preferences',
      storage: createJSONStorage(() => localStorage),
      // v2: depth and detail moved into byUser. The v1 values were shared by
      // everyone on the browser and can't be told apart from the old defaults
      // (depth 2, Structure), so they are dropped and the new defaults apply.
      version: 2,
      migrate: (persisted) => {
        const p = { ...((persisted || {}) as Record<string, unknown>) };
        delete p.maxDepth;
        delete p.detail;
        return p as unknown as LineagePreferencesState;
      },
      partialize: (state) => ({
        direction: state.direction,
        viewOptions: state.viewOptions,
        focusMode: state.focusMode,
        byUser: state.byUser,
      }),
      // Deep-merge view options so options added later get their defaults
      merge: (persisted, current) => {
        const p = (persisted || {}) as Partial<LineagePreferencesState>;
        return {
          ...current,
          ...p,
          byUser: { ...(p.byUser || {}) },
          viewOptions: {
            ...DEFAULT_VIEW_OPTIONS,
            ...p.viewOptions,
            layers: { ...DEFAULT_VIEW_OPTIONS.layers, ...p.viewOptions?.layers },
            edges: { ...DEFAULT_VIEW_OPTIONS.edges, ...p.viewOptions?.edges },
          },
        };
      },
    },
  ),
);
