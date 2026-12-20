import type { ElementDefinition } from 'cytoscape';
import type { OntologyConcept } from '@/types/ontology';

/** Concept types drawn as nodes (circles) in the knowledge graph. */
export function isGraphNodeType(concept: OntologyConcept): boolean {
  return concept.concept_type === 'class' || concept.concept_type === 'concept';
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
 */
export function selectRelationshipProperties(
  concepts: OntologyConcept[],
  relationships: OntologyConcept[] = [],
): OntologyConcept[] {
  const classIris = new Set(concepts.filter(isGraphNodeType).map((c) => c.iri));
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
 * Cytoscape edges for the given properties:
 * - each relationship becomes a labelled `relationship-edge` from each of its
 *   domain classes to each of its range classes, carrying the property as
 *   `conceptData` so a click can open it;
 * - each property still shown as a node gets an unlabelled `attribute-edge`
 *   from each of its domain classes, so it no longer floats on its own.
 * Edges are only made when both ends are in `visibleIris`.
 */
export function buildRelationshipElements(
  relationshipProps: OntologyConcept[],
  propertyNodes: OntologyConcept[],
  visibleIris: Set<string>,
  labelOf: (concept: OntologyConcept) => string,
): ElementDefinition[] {
  const elements: ElementDefinition[] = [];
  for (const p of relationshipProps) {
    const { domains, ranges } = relationshipEnds(p);
    const label = labelOf(p);
    for (const source of domains) {
      if (!visibleIris.has(source)) continue;
      for (const target of ranges) {
        if (!visibleIris.has(target)) continue;
        elements.push({
          data: { id: `rel_${p.iri}|${source}|${target}`, source, target, label, conceptData: p },
          classes: 'relationship-edge',
        });
      }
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
