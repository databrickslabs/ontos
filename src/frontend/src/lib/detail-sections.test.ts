import { describe, it, expect } from 'vitest';
import dataProductSource from '@/views/data-product-details.tsx?raw';
import dataContractSource from '@/views/data-contract-details.tsx?raw';
import {
  DATA_CONTRACT_SECTIONS,
  DATA_PRODUCT_SECTIONS,
  VIEW_MODES,
  getSectionRender,
  isSectionVisible,
  type DetailSection,
  type ViewMode,
} from './detail-sections';

const READER = { canRead: true, canWrite: false };
const WRITER = { canRead: true, canWrite: true };

const keys = (sections: ReadonlyArray<DetailSection>) => sections.map((s) => s.key);

/** Section keys in the order their `<SectionGate section="…">` markers appear in a view. */
const gateOrder = (source: string) =>
  [...source.matchAll(/<SectionGate section="([^"]+)"/g)].map((m) => m[1]);

describe.each([
  ['data product', DATA_PRODUCT_SECTIONS, dataProductSource],
  ['data contract', DATA_CONTRACT_SECTIONS, dataContractSource],
] as const)('%s sections', (_name, sections, source) => {
  it('renders its sections in config order', () => {
    expect(gateOrder(source)).toEqual(keys(sections));
  });

  it('has unique keys and puts Metadata last', () => {
    expect(new Set(keys(sections)).size).toBe(sections.length);
    expect(keys(sections)[sections.length - 1]).toBe('metadata');
  });

  it("shows every section in 'large', with or without data", () => {
    for (const { key } of sections) {
      expect(getSectionRender(sections, key, 'large', READER)).toBe('show');
      expect(isSectionVisible(sections, key, 'large', { ...READER, hasData: false })).toBe(true);
    }
  });

  it('only uses ifContent together with a canAdd rule', () => {
    for (const s of sections) {
      if (s.minimal === 'ifContent' || s.medium === 'ifContent') {
        expect(s.canAdd).toBeDefined();
      }
    }
  });

  it('shows ifContent sections to writers even when empty', () => {
    for (const s of sections) {
      for (const mode of ['minimal', 'medium'] as const) {
        if (s[mode] === 'ifContent') {
          expect(isSectionVisible(sections, s.key, mode, { ...WRITER, hasData: false })).toBe(true);
        }
      }
    }
  });

  it('shows ifContent sections to readers only when they have data', () => {
    for (const s of sections) {
      for (const mode of ['minimal', 'medium'] as const) {
        if (s[mode] === 'ifContent' && s.canAdd === 'write') {
          expect(isSectionVisible(sections, s.key, mode, { ...READER, hasData: false })).toBe(false);
          expect(isSectionVisible(sections, s.key, mode, { ...READER, hasData: true })).toBe(true);
          expect(getSectionRender(sections, s.key, mode, READER)).toBe('showIfContent');
        }
      }
    }
  });
});

describe('getSectionRender', () => {
  it('hides unknown sections and unknown view modes', () => {
    expect(getSectionRender(DATA_PRODUCT_SECTIONS, 'no-such-section', 'large', WRITER)).toBe('hide');
    expect(getSectionRender(DATA_PRODUCT_SECTIONS, 'ratings', 'xxl' as ViewMode, WRITER)).toBe('hide');
  });

  it('uses hasData when the view knows it', () => {
    expect(getSectionRender(DATA_PRODUCT_SECTIONS, 'consumables', 'medium', READER, false)).toBe('hide');
    expect(getSectionRender(DATA_PRODUCT_SECTIONS, 'consumables', 'medium', READER, true)).toBe('show');
    expect(getSectionRender(DATA_PRODUCT_SECTIONS, 'consumables', 'medium', WRITER, false)).toBe('show');
  });

  it('treats canAdd read as anyone who can see the entity', () => {
    const sections: DetailSection[] = [
      { key: 'x', minimal: 'ifContent', medium: 'ifContent', large: 'show', canAdd: 'read' },
    ];
    expect(getSectionRender(sections, 'x', 'minimal', READER)).toBe('show');
    expect(getSectionRender(sections, 'x', 'minimal', { canRead: false, canWrite: false })).toBe('showIfContent');
  });
});

/** The target matrix from #1828, mode by mode, for a reader without data. */
describe('reader without data', () => {
  const visible = (sections: ReadonlyArray<DetailSection>, mode: ViewMode) =>
    sections.filter((s) => isSectionVisible(sections, s.key, mode, { ...READER, hasData: false })).map((s) => s.key);

  it('data product', () => {
    expect(visible(DATA_PRODUCT_SECTIONS, 'minimal')).toEqual(['description', 'ownership', 'deliverables', 'ratings']);
    expect(visible(DATA_PRODUCT_SECTIONS, 'medium')).toEqual([
      'description', 'ownership', 'deliverables', 'team', 'subscribers', 'ratings',
    ]);
  });

  it('data contract', () => {
    expect(visible(DATA_CONTRACT_SECTIONS, 'minimal')).toEqual(['description', 'ownership', 'schemas', 'ratings']);
    expect(visible(DATA_CONTRACT_SECTIONS, 'medium')).toEqual(['description', 'ownership', 'schemas', 'team', 'ratings']);
  });
});

describe('VIEW_MODES', () => {
  it('lists the three modes from small to large', () => {
    expect(VIEW_MODES).toEqual(['minimal', 'medium', 'large']);
  });
});
