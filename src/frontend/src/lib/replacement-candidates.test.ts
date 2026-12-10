import { describe, expect, it } from 'vitest';

import { type ReplacementCandidate, replacementCandidates } from './replacement-candidates';

const item = (id: string, status: string, name = id, version = '1.0.0'): ReplacementCandidate => ({
  id, name, version, status,
});

describe('replacementCandidates', () => {
  it('offers only approved or active entities', () => {
    const items = [
      item('a', 'approved'),
      item('b', 'active'),
      item('c', 'draft'),
      item('d', 'sandbox'),
      item('e', 'proposed'),
      item('f', 'under_review'),
      item('g', 'deprecated'),
      item('h', 'retired'),
    ];
    const ids = replacementCandidates(items, 'self').map((c) => c.id);
    expect(ids.sort()).toEqual(['a', 'b']);
  });

  it('never offers the entity itself', () => {
    const items = [item('self', 'active', 'Sales'), item('other', 'active', 'Orders')];
    expect(replacementCandidates(items, 'self').map((c) => c.id)).toEqual(['other']);
  });

  it('matches status case-insensitively', () => {
    const items = [item('a', 'Active'), item('b', 'APPROVED')];
    expect(replacementCandidates(items, 'self').map((c) => c.id).sort()).toEqual(['a', 'b']);
  });

  it('puts the same-name versions of the entity first, then the rest by name', () => {
    const items = [
      item('self', 'active', 'Sales'),
      item('zeta', 'active', 'Zeta'),
      item('sales-v2', 'approved', 'sales ', '2.0.0'),
      item('alpha', 'active', 'Alpha'),
    ];
    expect(replacementCandidates(items, 'self').map((c) => c.id)).toEqual([
      'sales-v2', 'alpha', 'zeta',
    ]);
  });

  it('keeps the name order when the entity is not in the list', () => {
    const items = [item('b', 'active', 'Beta'), item('a', 'active', 'Alpha')];
    expect(replacementCandidates(items, 'missing').map((c) => c.id)).toEqual(['a', 'b']);
  });

  it('offers a custom stage whose Stage Category is active', () => {
    const items: ReplacementCandidate[] = [
      { id: 'pub', name: 'Published custom', status: 'published', status_category: 'active' },
      { id: 'rev', name: 'In review custom', status: 'in_review', status_category: 'draft' },
    ];
    expect(replacementCandidates(items, 'self').map((c) => c.id)).toEqual(['pub']);
  });

  it('offers an approved entity, whatever its category', () => {
    const items: ReplacementCandidate[] = [
      { id: 'appr', name: 'Approved', status: 'approved', status_category: 'review' },
    ];
    expect(replacementCandidates(items, 'self').map((c) => c.id)).toEqual(['appr']);
  });

  it('falls back to the status when no category is given', () => {
    const items: ReplacementCandidate[] = [
      { id: 'act', name: 'Active', status: 'active', status_category: null },
      { id: 'drf', name: 'Draft', status: 'draft', status_category: null },
    ];
    expect(replacementCandidates(items, 'self').map((c) => c.id)).toEqual(['act']);
  });

  it('returns an empty list when nothing qualifies', () => {
    expect(replacementCandidates([item('c', 'draft')], 'self')).toEqual([]);
  });
});
