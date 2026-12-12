import { create } from 'zustand';
import { persist, createJSONStorage } from 'zustand/middleware';

import type { LineageDirection } from '@/components/lineage/lineage-toolbar';
import { LINEAGE_DEPTHS } from '@/components/lineage/lineage-toolbar';
import type { LineageDetail } from '@/components/lineage/layout';
import { DEFAULT_VIEW_OPTIONS } from '@/components/lineage/highlight';
import type { ViewOptions } from '@/components/lineage/highlight';

/**
 * Business lineage view preferences, persisted per browser. Depth and detail
 * (the toolbar's Entities / Structure / Fields mode) are remembered per user and
 * entity type, so a depth picked on a Table doesn't apply to a Data Product:
 * until a user picks one for a type, the view uses the defaults below. Per-graph state
 * (selection, zoom/pan, dragged positions) is not stored. Embedded views that
 * pin direction/depth (e.g. impact analysis) keep local state and never read or
 * write this store.
 */

/** A user's last depth and detail choice for one entity type; unset fields fall back to the defaults. */
export interface LineageUserChoice {
  maxDepth?: number;
  detail?: LineageDetail;
}

/** Choices per user key, then per entity type. */
export type LineageChoicesByUser = Record<string, Record<string, LineageUserChoice>>;

interface LineagePreferencesState {
  direction: LineageDirection;
  viewOptions: ViewOptions;
  /** With a selection: only the path (true) or everything, rest dimmed (false) */
  focusMode: boolean;
  /** Last depth / detail per user key (see `lineageUserKey`) and entity type */
  byUser: LineageChoicesByUser;

  setDirection: (direction: LineageDirection) => void;
  setUserMaxDepth: (userKey: string, entityType: string, maxDepth: number) => void;
  setUserDetail: (userKey: string, entityType: string, detail: LineageDetail) => void;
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

/**
 * Key a user's choices by email (then username). Null when the user is not
 * known: choices are then kept for the session only, never under a shared key.
 */
export function lineageUserKey(user: { email?: string | null; username?: string | null } | null | undefined): string | null {
  return (user?.email || user?.username || '').toLowerCase() || null;
}

const DETAILS: readonly string[] = ['entities', 'structure', 'fields'];

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return !!v && typeof v === 'object' && !Array.isArray(v);
}

function sanitizeChoice(raw: unknown): LineageUserChoice | null {
  if (!isPlainObject(raw)) return null;
  const choice: LineageUserChoice = {};
  if (typeof raw.maxDepth === 'number' && LINEAGE_DEPTHS.includes(raw.maxDepth)) {
    choice.maxDepth = raw.maxDepth;
  }
  if (typeof raw.detail === 'string' && DETAILS.includes(raw.detail)) choice.detail = raw.detail as LineageDetail;
  return choice.maxDepth !== undefined || choice.detail !== undefined ? choice : null;
}

/** Keep only well-formed stored choices (user → entity type → choice). */
function sanitizeByUser(raw: unknown): LineageChoicesByUser {
  const out: LineageChoicesByUser = {};
  if (!isPlainObject(raw)) return out;
  for (const [user, types] of Object.entries(raw)) {
    if (!isPlainObject(types)) continue;
    const perType: Record<string, LineageUserChoice> = {};
    for (const [entityType, value] of Object.entries(types)) {
      const choice = sanitizeChoice(value);
      if (choice) perType[entityType] = choice;
    }
    if (Object.keys(perType).length) out[user] = perType;
  }
  return out;
}

function withChoice(
  byUser: LineageChoicesByUser,
  userKey: string,
  entityType: string,
  patch: LineageUserChoice,
): LineageChoicesByUser {
  const types = byUser[userKey] ?? {};
  return { ...byUser, [userKey]: { ...types, [entityType]: { ...types[entityType], ...patch } } };
}

export const DEFAULT_LINEAGE_PREFERENCES = {
  direction: 'both' as LineageDirection,
  viewOptions: DEFAULT_VIEW_OPTIONS,
  focusMode: true,
  byUser: {} as LineageChoicesByUser,
};

export const useLineagePreferencesStore = create<LineagePreferencesState>()(
  persist(
    (set) => ({
      ...DEFAULT_LINEAGE_PREFERENCES,

      setDirection: (direction) => set({ direction }),
      setUserMaxDepth: (userKey, entityType, maxDepth) =>
        set((s) => ({ byUser: withChoice(s.byUser, userKey, entityType, { maxDepth }) })),
      setUserDetail: (userKey, entityType, detail) =>
        set((s) => ({ byUser: withChoice(s.byUser, userKey, entityType, { detail }) })),
      setViewOptions: (viewOptions) => set({ viewOptions }),
      setFocusMode: (focusMode) => set({ focusMode }),
    }),
    {
      name: 'lineage-preferences',
      storage: createJSONStorage(() => localStorage),
      // v3: byUser[user][entityType]. Older depth/detail are dropped and the
      // defaults apply: v1 kept one value shared by everyone on the browser,
      // v2 one value per user for all entity types, and neither says which
      // type it was picked on. Direction, view options and focus mode are kept.
      version: 3,
      migrate: (persisted, version) => {
        const p = { ...((persisted || {}) as Record<string, unknown>) };
        if (version < 3) {
          delete p.maxDepth;
          delete p.detail;
          delete p.byUser;
        }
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
          byUser: sanitizeByUser(p.byUser),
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
