import type { ElementDefinition } from 'cytoscape';
import type { OntologyConcept } from '@/types/ontology';
import {
  buildRelationshipElements,
  selectRelationshipProperties,
  visibleNodeIris as visibleNodeIrisAfterHiding,
} from './knowledge-graph-relationships';

// Domain colors from app.py
// prettier-ignore
export const DOMAIN_COLORS = [
  '#FF6B6B', '#4ECDC4', '#45B7D1', '#96CEB4', '#FFEAA7', '#DDA0DD',
  '#98D8C8', '#F7DC6F', '#BB8FCE', '#85C1E9', '#F8B500', '#00CED1',
  '#FF7F50', '#9FE2BF', '#DE3163', '#40E0D0', '#CCCCFF', '#FFB347',
  '#77DD77', '#AEC6CF', '#FDFD96', '#836953', '#C23B22', '#779ECB', '#966FD6',
];

export interface GraphData {
  elements: ElementDefinition[];
  rootNodes: OntologyConcept[];
  rootColors: Map<string, string>;
  getRootDescendants: (rootIri: string) => Set<string>;
}

export interface GraphDataOptions {
  concepts: OntologyConcept[];
  /** Properties to draw as arrows even when they are not shown as nodes. */
  relationships?: OntologyConcept[];
  /** Roots the user has hidden; everything below them is left out. */
  hiddenRoots: Set<string>;
  showDomainBoxes: boolean;
  showRelationships: boolean;
  /** Most arrows one relationship may use before it collapses into a node. */
  maxRelationshipArrows: number;
  labelOf: (concept: OntologyConcept) => string;
}

/** The Cytoscape elements, roots and root colours of the knowledge graph. */
export function buildGraphData({
  concepts,
  relationships,
  hiddenRoots,
  showDomainBoxes,
  showRelationships,
  maxRelationshipArrows,
  labelOf,
}: GraphDataOptions): GraphData {
  // Include classes, concepts, and properties (matching the tree view)
  const nodeConcepts = concepts.filter(
    (c) =>
      c.concept_type === 'class' || c.concept_type === 'concept' || c.concept_type === 'property'
  );

  // Object properties linking two shown classes are drawn as arrows between
  // them instead of as free-standing nodes. Classes under a hidden root do
  // not count: a property with no arrow to draw has to stay a node.
  const relationshipProps = showRelationships
    ? selectRelationshipProperties(
        concepts,
        relationships,
        visibleNodeIrisAfterHiding(nodeConcepts, hiddenRoots)
      )
    : [];
  const relationshipIris = new Set(relationshipProps.map((p) => p.iri));

  const visibleConcepts = nodeConcepts.filter((c) => !relationshipIris.has(c.iri));

  // Build concept map for fast lookups
  const conceptMap = new Map(visibleConcepts.map((c) => [c.iri, c]));

  // Identify root nodes: no parents, OR all parents are outside the visible set
  const rootNodes = visibleConcepts.filter((c) => {
    if (!c.parent_concepts || c.parent_concepts.length === 0) return true;
    return c.parent_concepts.every((parentIri) => !conceptMap.has(parentIri));
  });

  // Generate colors for each root
  const rootColors = new Map<string, string>();
  rootNodes.forEach((root, index) => {
    rootColors.set(root.iri, DOMAIN_COLORS[index % DOMAIN_COLORS.length]);
  });

  const nodeToRoot = new Map<string, string>();

  const findRoot = (iri: string, visited = new Set<string>()): string | null => {
    if (visited.has(iri)) return null;
    visited.add(iri);

    const concept = conceptMap.get(iri);
    if (!concept) return null;

    if (!concept.parent_concepts || concept.parent_concepts.length === 0) {
      return iri;
    }

    // All parents external → this is a root in the visible set
    if (concept.parent_concepts.every((p) => !conceptMap.has(p))) {
      return iri;
    }

    for (const parentIri of concept.parent_concepts) {
      const root = findRoot(parentIri, visited);
      if (root) return root;
    }

    return null;
  };

  visibleConcepts.forEach((concept) => {
    const root = findRoot(concept.iri);
    if (root) {
      nodeToRoot.set(concept.iri, root);
    }
  });

  // Get all descendants of a root (including the root itself)
  const getRootDescendants = (rootIri: string): Set<string> => {
    const descendants = new Set<string>([rootIri]);
    const queue = [rootIri];

    while (queue.length > 0) {
      const currentIri = queue.shift()!;
      const concept = conceptMap.get(currentIri);

      if (concept?.child_concepts) {
        concept.child_concepts.forEach((childIri) => {
          if (!descendants.has(childIri) && conceptMap.has(childIri)) {
            descendants.add(childIri);
            queue.push(childIri);
          }
        });
      }
    }

    return descendants;
  };

  // Filter nodes based on hidden roots
  const visibleNodeIris = visibleNodeIrisAfterHiding(visibleConcepts, hiddenRoots);

  const filteredConcepts = visibleConcepts.filter((c) => visibleNodeIris.has(c.iri));

  // Build elements array
  const elements: ElementDefinition[] = [];

  // Add domain compound nodes (parents) if enabled
  if (showDomainBoxes) {
    rootNodes.forEach((root) => {
      if (!hiddenRoots.has(root.iri)) {
        elements.push({
          data: {
            id: `domain_${root.iri}`,
            label: labelOf(root),
            type: 'domain',
            color: rootColors.get(root.iri),
          },
          classes: 'domain-node',
        });
      }
    });
  }

  // Add concept nodes
  filteredConcepts.forEach((concept) => {
    const rootIri = nodeToRoot.get(concept.iri) || concept.iri;
    const color = rootColors.get(rootIri) || '#64748b';

    const isProperty = concept.concept_type === 'property';
    const nodeData: ElementDefinition = {
      data: {
        id: concept.iri,
        label: labelOf(concept),
        type: 'concept',
        conceptType: concept.concept_type,
        color: color,
        conceptData: concept,
        sourceContext: concept.source_context,
        childCount: concept.child_concepts?.length || 0,
        parentCount: concept.parent_concepts?.length || 0,
      },
      classes: isProperty ? 'concept-node property-node' : 'concept-node',
    };

    // Add parent reference for compound nodes
    if (showDomainBoxes && !hiddenRoots.has(rootIri)) {
      nodeData.data.parent = `domain_${rootIri}`;
    }

    elements.push(nodeData);
  });

  // Add edges for parent-child relationships
  filteredConcepts.forEach((concept) => {
    concept.child_concepts.forEach((childIri) => {
      const childExists = filteredConcepts.some((c) => c.iri === childIri);
      if (childExists) {
        elements.push({
          data: {
            id: `edge_${concept.iri}_${childIri}`,
            source: concept.iri,
            target: childIri,
            // Generic hierarchy relation; future: derive from RDF predicate when typed edges land.
            label: 'subClassOf',
          },
          classes: 'hierarchy-edge',
        });
      }
    });
  });

  if (showRelationships) {
    elements.push(
      ...buildRelationshipElements(
        relationshipProps,
        filteredConcepts.filter((c) => c.concept_type === 'property'),
        visibleNodeIris,
        labelOf,
        maxRelationshipArrows
      )
    );
  }

  return { elements, rootNodes, rootColors, getRootDescendants };
}
