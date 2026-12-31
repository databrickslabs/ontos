import type { ElementDefinition } from 'cytoscape';
import type { OntologyConcept } from '@/types/ontology';
import { DEFAULT_GRAPH_OPTIONS } from '@/stores/glossary-preferences-store';

/** Concept types drawn as nodes (circles) in the knowledge graph. */
export function isGraphNodeType(concept: OntologyConcept): boolean {
  return concept.concept_type === 'class' || concept.concept_type === 'concept';
}

/** Colour of the node a collapsed relationship is drawn as (light theme). */
const RELATIONSHIP_NODE_COLOR = '#6366f1';

/**
 * IRIs of the nodes left on screen once the user has hidden `hiddenRoots`.
 * A root is a node with no parent among `concepts`; hiding it hides
 * everything below it.
 */
export function visibleNodeIris(
  concepts: OntologyConcept[],
  hiddenRoots: Set<string>
): Set<string> {
  const byIri = new Map(concepts.map((c) => [c.iri, c]));
  const visible = new Set<string>();
  const queue = concepts
    .filter((c) => !(c.parent_concepts ?? []).some((parent) => byIri.has(parent)))
    .filter((root) => !hiddenRoots.has(root.iri))
    .map((root) => root.iri);
  while (queue.length > 0) {
    const iri = queue.shift()!;
    if (visible.has(iri)) continue;
    visible.add(iri);
    for (const child of byIri.get(iri)?.child_concepts ?? []) {
      if (byIri.has(child)) queue.push(child);
    }
  }
  return visible;
}

/**
 * The classes a property links from and to. `domains` / `ranges` list every
 * named class with unions expanded ("Review or Complaint" gives both); older
 * responses only carry the single `domain` / `range`, used as a fallback.
 */
export function relationshipEnds(p: OntologyConcept): { domains: string[]; ranges: string[] } {
  const pick = (list: string[] | undefined, single: string | undefined) =>
    list && list.length > 0 ? list : single ? [single] : [];
  return { domains: pick(p.domains, p.domain), ranges: pick(p.ranges, p.range) };
}

/**
 * Object properties that can be drawn as arrows between classes: at least one
 * of their domain classes and one of their range classes must be a node among
 * `concepts`. Datatype and annotation properties, and properties whose ends
 * are missing or outside the shown set, stay ordinary nodes.
 *
 * `relationships` lets the caller pass properties that are not shown as nodes
 * (the Explore "Properties" filter is off); `concepts` may contain them too.
 * The result is deduplicated by IRI.
 *
 * `visibleIris`, when given, also requires those classes to be on screen: a
 * property whose classes the user has hidden gets no arrow, so it has to stay
 * a node or it would disappear from the graph altogether.
 */
export function selectRelationshipProperties(
  concepts: OntologyConcept[],
  relationships: OntologyConcept[] = [],
  visibleIris?: Set<string>
): OntologyConcept[] {
  const classIris = new Set(
    concepts
      .filter((c) => isGraphNodeType(c) && (!visibleIris || visibleIris.has(c.iri)))
      .map((c) => c.iri)
  );
  const seen = new Set<string>();
  const result: OntologyConcept[] = [];
  for (const p of [...relationships, ...concepts]) {
    if (p.concept_type !== 'property' || seen.has(p.iri)) continue;
    if (p.property_type === 'datatype' || p.property_type === 'annotation') continue;
    const { domains, ranges } = relationshipEnds(p);
    if (!domains.some((d) => classIris.has(d)) || !ranges.some((r) => classIris.has(r))) continue;
    seen.add(p.iri);
    result.push(p);
  }
  return result;
}

/**
 * Cytoscape elements for the given properties:
 * - each relationship becomes a labelled `relationship-edge` from each of its
 *   domain classes to each of its range classes, carrying the property as
 *   `conceptData` so a click can open it;
 * - a relationship that would need more than `maxArrows` arrows (shown domain
 *   classes x shown range classes) becomes one labelled `relationship-node`
 *   instead, with an unlabelled edge from each domain class and to each range
 *   class, so it adds domains + ranges edges, not domains x ranges. The user
 *   sets the limit in the graph toolbar;
 * - each property still shown as a node gets an unlabelled `attribute-edge`
 *   from each of its domain classes, so it no longer floats on its own.
 * Only classes in `visibleIris` are linked. Domains and ranges are used as
 * declared: a subclass does not inherit its parent's relationships.
 */
export function buildRelationshipElements(
  relationshipProps: OntologyConcept[],
  propertyNodes: OntologyConcept[],
  visibleIris: Set<string>,
  labelOf: (concept: OntologyConcept) => string,
  maxArrows: number = DEFAULT_GRAPH_OPTIONS.graphMaxRelationshipArrows
): ElementDefinition[] {
  const elements: ElementDefinition[] = [];
  for (const p of relationshipProps) {
    const ends = relationshipEnds(p);
    const domains = ends.domains.filter((d) => visibleIris.has(d));
    const ranges = ends.ranges.filter((r) => visibleIris.has(r));
    const label = labelOf(p);
    if (domains.length * ranges.length <= maxArrows) {
      for (const source of domains) {
        for (const target of ranges) {
          elements.push({
            data: { id: `rel_${p.iri}|${source}|${target}`, source, target, label, conceptData: p },
            classes: 'relationship-edge',
          });
        }
      }
      continue;
    }
    elements.push({
      data: {
        id: p.iri,
        label,
        type: 'concept',
        conceptType: 'property',
        color: RELATIONSHIP_NODE_COLOR,
        conceptData: p,
      },
      classes: 'concept-node property-node relationship-node',
    });
    for (const source of domains) {
      elements.push({
        data: { id: `rel_${p.iri}|${source}|`, source, target: p.iri, label: '', conceptData: p },
        classes: 'relationship-edge',
      });
    }
    for (const target of ranges) {
      elements.push({
        data: { id: `rel_${p.iri}||${target}`, source: p.iri, target, label: '', conceptData: p },
        classes: 'relationship-edge',
      });
    }
  }
  for (const p of propertyNodes) {
    if (!visibleIris.has(p.iri)) continue;
    for (const source of relationshipEnds(p).domains) {
      if (!visibleIris.has(source)) continue;
      elements.push({
        data: { id: `attr_${p.iri}|${source}`, source, target: p.iri, label: '' },
        classes: 'attribute-edge',
      });
    }
  }
  return elements;
}
