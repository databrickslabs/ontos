import { describe, it, expect } from 'vitest';
import type { ElementDefinition } from 'cytoscape';
import type { OntologyConcept } from '@/types/ontology';
import { buildGraphData, DOMAIN_COLORS, type GraphDataOptions } from './knowledge-graph-data';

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

const prop = (iri: string, domains: string[], ranges: string[]): OntologyConcept => ({
  ...node(iri, 'property'),
  property_type: 'object',
  domains,
  ranges,
});

const build = (overrides: Partial<GraphDataOptions>) =>
  buildGraphData({
    concepts: [],
    hiddenRoots: new Set(),
    showDomainBoxes: false,
    showRelationships: true,
    maxRelationshipArrows: 12,
    labelOf: (c) => c.label ?? c.iri,
    ...overrides,
  });

const classList = (e: ElementDefinition) =>
  Array.isArray(e.classes) ? e.classes : (e.classes ?? '').split(' ');

const ids = (elements: ElementDefinition[], cls: string) =>
  elements.filter((e) => classList(e).includes(cls)).map((e) => e.data.id);

const booking = node('urn:booking');
const customer = node('urn:customer');
const bookedBy = prop('urn:booked-by', ['urn:booking'], ['urn:customer']);

describe('buildGraphData', () => {
  it('draws a relationship between shown classes as an arrow, not a node', () => {
    const { elements } = build({ concepts: [booking, customer, bookedBy] });
    expect(ids(elements, 'concept-node')).toEqual(['urn:booking', 'urn:customer']);
    expect(ids(elements, 'relationship-edge')).toEqual([
      'rel_urn:booked-by|urn:booking|urn:customer',
    ]);
  });

  it('keeps a property as a node when the Relationships toggle is off', () => {
    const { elements } = build({
      concepts: [booking, customer, bookedBy],
      showRelationships: false,
    });
    expect(ids(elements, 'property-node')).toEqual(['urn:booked-by']);
    expect(ids(elements, 'relationship-edge')).toEqual([]);
    expect(ids(elements, 'attribute-edge')).toEqual([]);
  });

  it('keeps a property as a node when one of its classes is under a hidden root', () => {
    const { elements } = build({
      concepts: [booking, customer, bookedBy],
      hiddenRoots: new Set(['urn:customer']),
    });
    // No arrow can be drawn to the hidden class, so the property must not vanish.
    expect(ids(elements, 'relationship-edge')).toEqual([]);
    expect(ids(elements, 'property-node')).toEqual(['urn:booked-by']);
    expect(ids(elements, 'attribute-edge')).toEqual(['attr_urn:booked-by|urn:booking']);
  });

  it('draws arrows up to the arrow limit and collapses a relationship above it', () => {
    const a = node('urn:a');
    const b = node('urn:b');
    const c = node('urn:c');
    const d = node('urn:d');
    // 2 domains x 2 ranges = 4 arrows
    const links = prop('urn:links', ['urn:a', 'urn:b'], ['urn:c', 'urn:d']);
    const concepts = [a, b, c, d, links];

    const atLimit = build({ concepts, maxRelationshipArrows: 4 }).elements;
    expect(ids(atLimit, 'relationship-node')).toEqual([]);
    expect(ids(atLimit, 'relationship-edge')).toHaveLength(4);

    const overLimit = build({ concepts, maxRelationshipArrows: 3 }).elements;
    expect(ids(overLimit, 'relationship-node')).toEqual(['urn:links']);
    // domains + ranges edges instead of domains x ranges
    expect(ids(overLimit, 'relationship-edge')).toEqual([
      'rel_urn:links|urn:a|',
      'rel_urn:links|urn:b|',
      'rel_urn:links||urn:c',
      'rel_urn:links||urn:d',
    ]);
  });

  it('draws a relationship passed only in `relationships` (Properties filter off)', () => {
    const { elements } = build({ concepts: [booking, customer], relationships: [bookedBy] });
    expect(ids(elements, 'property-node')).toEqual([]);
    expect(ids(elements, 'relationship-edge')).toEqual([
      'rel_urn:booked-by|urn:booking|urn:customer',
    ]);
  });

  it('adds hierarchy edges, domain boxes and root colours, and leaves out hidden roots', () => {
    const vehicle = { ...node('urn:vehicle'), child_concepts: ['urn:car'] };
    const car = { ...node('urn:car'), parent_concepts: ['urn:vehicle'] };
    const person = node('urn:person');
    const { elements, rootNodes, rootColors } = build({
      concepts: [vehicle, car, person],
      showDomainBoxes: true,
      hiddenRoots: new Set(['urn:person']),
    });

    expect(rootNodes.map((r) => r.iri)).toEqual(['urn:vehicle', 'urn:person']);
    expect(rootColors.get('urn:vehicle')).toBe(DOMAIN_COLORS[0]);
    expect(ids(elements, 'domain-node')).toEqual(['domain_urn:vehicle']);
    expect(ids(elements, 'concept-node')).toEqual(['urn:vehicle', 'urn:car']);
    expect(ids(elements, 'hierarchy-edge')).toEqual(['edge_urn:vehicle_urn:car']);
    const carNode = elements.find((e) => e.data.id === 'urn:car');
    expect(carNode?.data.parent).toBe('domain_urn:vehicle');
    expect(carNode?.data.color).toBe(DOMAIN_COLORS[0]);
  });
});
