import { describe, it, expect } from 'vitest';
import type { OntologyConcept } from '@/types/ontology';
import {
  buildRelationshipElements,
  selectRelationshipProperties,
  visibleNodeIris,
} from './knowledge-graph-relationships';

const node = (
  iri: string,
  concept_type: OntologyConcept['concept_type'] = 'class'
): OntologyConcept => ({
  iri,
  label: iri,
  concept_type,
  parent_concepts: [],
  child_concepts: [],
  properties: [],
  tagged_assets: [],
  synonyms: [],
  examples: [],
});

const prop = (
  iri: string,
  domain?: string,
  range?: string,
  property_type: OntologyConcept['property_type'] = 'object'
): OntologyConcept => ({ ...node(iri, 'property'), property_type, domain, range });

const booking = node('urn:booking');
const customer = node('urn:customer');
const location = node('urn:location');
const bookedBy = prop('urn:booked-by', 'urn:booking', 'urn:customer');
const locatedIn = prop('urn:located-in', 'urn:location', 'urn:location');

describe('visibleNodeIris', () => {
  const child = (iri: string, parent: OntologyConcept): OntologyConcept => {
    parent.child_concepts.push(iri);
    return { ...node(iri), parent_concepts: [parent.iri] };
  };

  it('keeps every root and its descendants when nothing is hidden', () => {
    const vehicle = node('urn:vehicle');
    const car = child('urn:car', vehicle);
    const person = node('urn:person');
    expect(visibleNodeIris([vehicle, car, person], new Set())).toEqual(
      new Set(['urn:vehicle', 'urn:car', 'urn:person'])
    );
  });

  it('drops a hidden root together with its descendants', () => {
    const vehicle = node('urn:vehicle');
    const car = child('urn:car', vehicle);
    const sportsCar = child('urn:sports-car', car);
    const person = node('urn:person');
    expect(visibleNodeIris([vehicle, car, sportsCar, person], new Set(['urn:vehicle']))).toEqual(
      new Set(['urn:person'])
    );
  });

  it('treats a node whose parents are all outside the given set as a root', () => {
    const orphan = { ...node('urn:orphan'), parent_concepts: ['urn:not-loaded'] };
    expect(visibleNodeIris([orphan], new Set())).toEqual(new Set(['urn:orphan']));
    expect(visibleNodeIris([orphan], new Set(['urn:orphan']))).toEqual(new Set());
  });
});

describe('selectRelationshipProperties', () => {
  it('keeps object properties whose domain and range are both shown classes', () => {
    const result = selectRelationshipProperties(
      [booking, customer, location],
      [bookedBy, locatedIn]
    );
    expect(result.map((p) => p.iri)).toEqual(['urn:booked-by', 'urn:located-in']);
  });

  it('drops datatype and annotation properties, missing ends and classes not shown', () => {
    const result = selectRelationshipProperties(
      [booking, customer],
      [
        prop('urn:start-date', undefined, 'http://www.w3.org/2001/XMLSchema#date', 'datatype'),
        prop('urn:ref', 'urn:booking', 'urn:customer', 'annotation'),
        prop('urn:has-address', undefined, 'urn:customer'),
        prop('urn:visits', 'urn:booking', 'urn:not-shown'),
        { ...prop('urn:sub', undefined, 'urn:customer'), domains: ['urn:review'] },
      ]
    );
    expect(result).toEqual([]);
  });

  it('accepts a property without property_type and dedupes across both inputs', () => {
    const untyped = { ...bookedBy, property_type: undefined };
    const result = selectRelationshipProperties([booking, customer, untyped], [untyped]);
    expect(result).toHaveLength(1);
  });

  it('keeps a property whose union domain has at least one shown class', () => {
    const submittedBy = {
      ...prop('urn:submitted-by', undefined, 'urn:customer'),
      domains: ['urn:review', 'urn:booking'],
    };
    expect(selectRelationshipProperties([booking, customer], [submittedBy])).toEqual([submittedBy]);
  });

  it('leaves a property as a node when the user has hidden its domain or range class', () => {
    const concepts = [booking, customer, location, bookedBy, locatedIn];
    const result = selectRelationshipProperties(
      concepts,
      [],
      new Set(['urn:booking', 'urn:location', 'urn:booked-by', 'urn:located-in'])
    );
    expect(result.map((p) => p.iri)).toEqual(['urn:located-in']);
  });

  it('keeps a union property while one domain and one range class are still shown', () => {
    const submittedBy = {
      ...prop('urn:submitted-by', undefined, 'urn:customer'),
      domains: ['urn:booking', 'urn:location'],
    };
    expect(
      selectRelationshipProperties(
        [booking, customer, location],
        [submittedBy],
        new Set(['urn:location', 'urn:customer'])
      )
    ).toEqual([submittedBy]);
  });

  it('does not treat individuals as class ends', () => {
    const vegan = node('urn:vegan', 'individual');
    expect(
      selectRelationshipProperties([booking, vegan], [prop('urn:x', 'urn:booking', 'urn:vegan')])
    ).toEqual([]);
  });
});

describe('buildRelationshipElements', () => {
  const label = (c: OntologyConcept) => `label:${c.iri}`;

  it('draws a labelled, clickable arrow from domain to range, including a loop', () => {
    const els = buildRelationshipElements(
      [bookedBy, locatedIn],
      [],
      new Set(['urn:booking', 'urn:customer', 'urn:location']),
      label
    );
    expect(els).toEqual([
      {
        data: {
          id: 'rel_urn:booked-by|urn:booking|urn:customer',
          source: 'urn:booking',
          target: 'urn:customer',
          label: 'label:urn:booked-by',
          conceptData: bookedBy,
        },
        classes: 'relationship-edge',
      },
      {
        data: {
          id: 'rel_urn:located-in|urn:location|urn:location',
          source: 'urn:location',
          target: 'urn:location',
          label: 'label:urn:located-in',
          conceptData: locatedIn,
        },
        classes: 'relationship-edge',
      },
    ]);
  });

  it('draws one arrow per shown domain and range class of a union', () => {
    const review = node('urn:review');
    const forDeparture = {
      ...prop('urn:for-departure', undefined, undefined),
      domains: ['urn:booking', 'urn:review', 'urn:hidden'],
      ranges: ['urn:customer'],
    };
    const els = buildRelationshipElements(
      [forDeparture],
      [],
      new Set([booking.iri, review.iri, customer.iri]),
      label
    );
    expect(els.map((e) => [e.data.source, e.data.target])).toEqual([
      ['urn:booking', 'urn:customer'],
      ['urn:review', 'urn:customer'],
    ]);
    expect(new Set(els.map((e) => e.data.id)).size).toBe(2);
  });

  it('prefers domains/ranges over the single domain/range', () => {
    const p = { ...bookedBy, domains: ['urn:location'], ranges: ['urn:location'] };
    const els = buildRelationshipElements(
      [p],
      [],
      new Set(['urn:booking', 'urn:customer', 'urn:location']),
      label
    );
    expect(els.map((e) => [e.data.source, e.data.target])).toEqual([
      ['urn:location', 'urn:location'],
    ]);
  });

  it('skips arrows whose ends are hidden', () => {
    expect(buildRelationshipElements([bookedBy], [], new Set(['urn:booking']), label)).toEqual([]);
  });

  it('links a property node to each of its domain classes with an unlabelled edge', () => {
    const startDate = prop(
      'urn:start-date',
      'urn:booking',
      'http://www.w3.org/2001/XMLSchema#date',
      'datatype'
    );
    const noDomain = prop(
      'urn:amount',
      undefined,
      'http://www.w3.org/2001/XMLSchema#decimal',
      'datatype'
    );
    const els = buildRelationshipElements(
      [],
      [startDate, noDomain],
      new Set(['urn:booking', 'urn:start-date', 'urn:amount']),
      label
    );
    expect(els).toEqual([
      {
        data: {
          id: 'attr_urn:start-date|urn:booking',
          source: 'urn:booking',
          target: 'urn:start-date',
          label: '',
        },
        classes: 'attribute-edge',
      },
    ]);
  });

  it('links a property node to every class of a union domain', () => {
    const submittedAt = {
      ...prop('urn:submitted-at', undefined, undefined, 'datatype'),
      domains: ['urn:booking', 'urn:customer'],
    };
    const els = buildRelationshipElements(
      [],
      [submittedAt],
      new Set(['urn:booking', 'urn:customer', 'urn:submitted-at']),
      label
    );
    expect(els.map((e) => e.data.source)).toEqual(['urn:booking', 'urn:customer']);
  });

  describe('a relationship between many classes', () => {
    const iris = (prefix: string, count: number) =>
      Array.from({ length: count }, (_, i) => `urn:${prefix}${i + 1}`);
    const wide = (domains: string[], ranges: string[]) => ({
      ...prop('urn:wide', undefined, undefined),
      domains,
      ranges,
    });
    const ends = (els: ReturnType<typeof buildRelationshipElements>) =>
      els.filter((e) => e.data.source).map((e) => [e.data.source, e.data.target]);

    it('is drawn as one arrow per pair up to the limit', () => {
      const p = wide(iris('d', 3), iris('r', 4));
      const els = buildRelationshipElements([p], [], new Set([...p.domains, ...p.ranges]), label);
      expect(els).toHaveLength(12);
      expect(els.every((e) => e.classes === 'relationship-edge' && e.data.label)).toBe(true);
    });

    it('is collapsed into one node linked to each class above the limit', () => {
      const p = wide(iris('d', 4), iris('r', 4));
      const els = buildRelationshipElements([p], [], new Set([...p.domains, ...p.ranges]), label);
      expect(els.filter((e) => !e.data.source)).toEqual([
        {
          data: {
            id: 'urn:wide',
            label: 'label:urn:wide',
            type: 'concept',
            conceptType: 'property',
            color: '#6366f1',
            conceptData: p,
          },
          classes: 'concept-node property-node relationship-node',
        },
      ]);
      expect(ends(els)).toEqual([
        ...p.domains.map((d) => [d, 'urn:wide']),
        ...p.ranges.map((r) => ['urn:wide', r]),
      ]);
      expect(new Set(els.map((e) => e.data.id)).size).toBe(9);
    });

    it('grows with the number of classes, not the number of pairs', () => {
      const p = wide(iris('d', 10), iris('r', 10));
      const els = buildRelationshipElements([p], [], new Set([...p.domains, ...p.ranges]), label);
      expect(els).toHaveLength(1 + 10 + 10);
    });

    it('collapses sooner when the caller lowers the limit', () => {
      const p = wide(iris('d', 2), iris('r', 3));
      const shown = new Set([...p.domains, ...p.ranges]);
      expect(buildRelationshipElements([p], [], shown, label, 6)).toHaveLength(6);
      const collapsed = buildRelationshipElements([p], [], shown, label, 5);
      expect(collapsed.filter((e) => !e.data.source)).toHaveLength(1);
      expect(ends(collapsed)).toHaveLength(2 + 3);
    });

    it('draws every pair when the caller raises the limit', () => {
      const p = wide(iris('d', 4), iris('r', 4));
      const els = buildRelationshipElements(
        [p],
        [],
        new Set([...p.domains, ...p.ranges]),
        label,
        16
      );
      expect(els).toHaveLength(16);
      expect(els.every((e) => e.classes === 'relationship-edge' && e.data.label)).toBe(true);
    });

    it('counts only the shown classes towards the limit', () => {
      const p = wide(iris('d', 4), iris('r', 4));
      const shown = new Set([...p.domains.slice(0, 2), ...p.ranges]);
      const els = buildRelationshipElements([p], [], shown, label);
      expect(els).toHaveLength(8);
      expect(els.every((e) => e.classes === 'relationship-edge')).toBe(true);
    });

    it('keeps a class that is both domain and range linked in both directions when collapsed', () => {
      const classes = iris('c', 4);
      const p = wide(classes, classes);
      const els = buildRelationshipElements([p], [], new Set(classes), label);
      expect(ends(els)).toEqual([
        ...classes.map((c) => [c, 'urn:wide']),
        ...classes.map((c) => ['urn:wide', c]),
      ]);
    });
  });
});
