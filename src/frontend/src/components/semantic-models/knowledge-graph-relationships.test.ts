import { describe, it, expect } from 'vitest';
import type { OntologyConcept } from '@/types/ontology';
import {
  buildRelationshipElements,
  selectRelationshipProperties,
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
});
