/**
 * Canonical section order and S|M|L visibility for the detail views (#1828).
 *
 * Each list below is the top-to-bottom render order of a detail view. The views
 * mark every gated section with `data-section="<key>"` in that same order; a unit
 * test checks the view source against this config, so reorder sections here first.
 *
 * Per view mode a section is one of:
 * - `show`: always rendered (sections that hide when their own data is missing,
 *   such as an empty Description, still do that in the view)
 * - `hide`: never rendered
 * - `ifContent`: rendered when it has data, or when the viewer can add data
 *   (`canAdd`); otherwise hidden. `large` is the full view and never uses it.
 */

export type ViewMode = 'minimal' | 'medium' | 'large';

export const VIEW_MODES: ReadonlyArray<ViewMode> = ['minimal', 'medium', 'large'];

export type ModeRule = 'show' | 'hide' | 'ifContent';

/** Who can add data to a section: `write` = write access to the entity, `read` = anyone who can see it. */
export type CanAdd = 'write' | 'read' | 'none';

export interface DetailSection {
  key: string;
  minimal: ModeRule;
  medium: ModeRule;
  large: Exclude<ModeRule, 'ifContent'>;
  canAdd?: CanAdd;
}

export interface SectionPermissions {
  canRead: boolean;
  canWrite: boolean;
}

/** How a view renders a section: not at all, normally, or only once it has content. */
export type SectionRender = 'hide' | 'show' | 'showIfContent';

const ALWAYS = { minimal: 'show', medium: 'show', large: 'show' } as const;
const FULL_ONLY = { minimal: 'hide', medium: 'hide', large: 'show' } as const;
const MEDIUM_UP = { minimal: 'hide', medium: 'show', large: 'show' } as const;
const MEDIUM_UP_IF_CONTENT = { minimal: 'hide', medium: 'ifContent', large: 'show' } as const;
const ALL_IF_CONTENT = { minimal: 'ifContent', medium: 'ifContent', large: 'show' } as const;

export const DATA_PRODUCT_SECTIONS: ReadonlyArray<DetailSection> = [
  { key: 'description', ...ALWAYS },
  // Owners, Ontos team and imported ODCS/ODPS team; sub-sections follow the mode (#1829).
  { key: 'teams-owners', ...ALWAYS },
  { key: 'deliverables', ...ALWAYS },
  { key: 'consumables', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
  { key: 'lineage', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
  { key: 'subscribers', ...MEDIUM_UP },
  // Readers request access through the Requests… menu, not this panel.
  { key: 'access-grants', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
  { key: 'management-ports', ...FULL_ONLY },
  { key: 'support-channels', ...FULL_ONLY },
  { key: 'authoritative-definitions', ...FULL_ONLY },
  { key: 'custom-properties', ...FULL_ONLY },
  { key: 'entity-relationships', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
  { key: 'costs', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
  { key: 'quality', ...ALL_IF_CONTENT, canAdd: 'write' },
  { key: 'ratings', ...ALWAYS },
  { key: 'metadata', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
];

export const DATA_CONTRACT_SECTIONS: ReadonlyArray<DetailSection> = [
  { key: 'description', ...ALWAYS },
  // Owners, Ontos team and imported ODCS/ODPS team; sub-sections follow the mode (#1829).
  { key: 'teams-owners', ...ALWAYS },
  { key: 'schemas', ...ALWAYS },
  { key: 'linked-products', ...ALL_IF_CONTENT, canAdd: 'write' },
  { key: 'quality-rules', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
  { key: 'sla', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
  { key: 'access-control', ...FULL_ONLY },
  { key: 'custom-properties', ...FULL_ONLY },
  { key: 'support-channels', ...FULL_ONLY },
  { key: 'authoritative-definitions', ...FULL_ONLY },
  { key: 'entity-relationships', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
  { key: 'costs', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
  { key: 'quality', ...ALL_IF_CONTENT, canAdd: 'write' },
  { key: 'ratings', ...ALWAYS },
  { key: 'metadata', ...MEDIUM_UP_IF_CONTENT, canAdd: 'write' },
];

function canAddData(canAdd: CanAdd | undefined, perms: SectionPermissions): boolean {
  if (canAdd === 'write') return perms.canWrite;
  if (canAdd === 'read') return perms.canRead || perms.canWrite;
  return false;
}

/**
 * How to render `key` in `mode`. Unknown keys and unknown modes are hidden, so a
 * bad localStorage value or a typo never shows a section by accident.
 *
 * Pass `hasData` when the view already holds the section's data; leave it out for
 * self-loading panels, which then get `showIfContent` and report through `SectionGate`.
 */
export function getSectionRender(
  sections: ReadonlyArray<DetailSection>,
  key: string,
  mode: ViewMode,
  perms: SectionPermissions,
  hasData?: boolean,
): SectionRender {
  const section = sections.find((s) => s.key === key);
  if (!section || !(VIEW_MODES as ReadonlyArray<string>).includes(mode)) return 'hide';
  const rule = section[mode];
  if (rule === 'show') return 'show';
  if (rule === 'hide') return 'hide';
  if (canAddData(section.canAdd, perms)) return 'show';
  if (hasData === undefined) return 'showIfContent';
  return hasData ? 'show' : 'hide';
}

/** Whether `key` shows in `mode` once its content is known. */
export function isSectionVisible(
  sections: ReadonlyArray<DetailSection>,
  key: string,
  mode: ViewMode,
  opts: SectionPermissions & { hasData: boolean },
): boolean {
  return getSectionRender(sections, key, mode, opts, opts.hasData) === 'show';
}
