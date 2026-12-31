export type AlignmentLinkType = 'skos:exactMatch' | 'skos:closeMatch' | 'skos:broadMatch';

export const ALIGNMENT_LINK_TYPES: AlignmentLinkType[] = [
  'skos:exactMatch',
  'skos:closeMatch',
  'skos:broadMatch',
];

export interface AlignmentSignal {
  name: 'label' | 'synonym' | 'parent' | 'definition' | 'embedding';
  score: number | null;
  weight: number;
  informative: boolean;
  detail: string;
  /** Why the signal does not apply: no_synonyms, no_parents, no_definition, no_embedding. */
  reason_code?: string | null;
}

export interface AlignmentDemotion {
  /** same_name_different_definition | same_name_different_parents | low_evidence_coverage */
  code: string;
  detail: string;
}

export interface AlignmentSuggestion {
  source_iri: string;
  target_iri: string;
  target_label: string;
  target_definition: string;
  target_collection: string;
  target_collection_iri?: string | null;
  target_origin: 'collection' | 'bundled';
  link_type: AlignmentLinkType;
  score: number;
  evidence_coverage: number;
  rank_score: number;
  low_evidence: boolean;
  signals: AlignmentSignal[];
  demotions: AlignmentDemotion[];
  rationale: string;
}

export interface AlignmentDecision {
  id: string;
  source_iri: string;
  target_iri: string;
  /** Label of the other end of the link (not of the concept the list was read for). */
  target_label?: string | null;
  /** The other concept is no longer in the loaded concept list. */
  concept_missing?: boolean;
  decision: 'accepted' | 'rejected';
  link_type?: AlignmentLinkType | null;
  score?: number | null;
  evidence_coverage?: number | null;
  note?: string | null;
  decided_by?: string | null;
  decided_at?: string | null;
}

export interface ConceptAlignmentResponse {
  concept_iri: string;
  concept_label: string;
  suggestions: AlignmentSuggestion[];
  accepted: AlignmentDecision[];
  rejected_count: number;
  run: {
    embedding_used: boolean;
    embedding_skipped?: string | null;
    candidates_considered: number;
  };
}
