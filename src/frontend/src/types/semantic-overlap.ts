// Corresponds to api/models/semantic_overlap.py (#1263, phase 2)
import type {
    ComponentDiff,
    FingerprintLevel,
    MeasureDefinition,
    MeasureRef,
    MeasureVerdict,
} from './metric-view-consistency';

export type CandidateStatus = 'pending' | 'resolved' | 'distinct' | 'dismissed';
export type DecisionAction = 'mark_distinct' | 'dismiss' | 'link_concept' | 'deprecate' | 'reopen';
export type DistinctReason =
    | 'environment_copy'
    | 'regional_variant'
    | 'intentional_variant'
    | 'other';

export interface OverlapRun {
    id: string;
    kind: string;
    scope: Record<string, unknown>;
    status: string;
    stats: Record<string, number>;
    error_code: string | null;
    triggered_by: string | null;
    created_at: string | null;
    finished_at: string | null;
}

export interface CandidateSide {
    measure: MeasureRef;
    fingerprint: string | null;
    /** null unless the user can read the view in Unity Catalog */
    definition: MeasureDefinition | null;
}

export interface OverlapCandidate {
    id: string;
    kind: string;
    verdict: MeasureVerdict;
    status: CandidateStatus;
    score: number | null;
    first_level: FingerprintLevel | null;
    a: CandidateSide;
    b: CandidateSide;
    /** null when either definition can't be shown to the user */
    differences: ComponentDiff[] | null;
    decision_action: string | null;
    decision_reason_code: DistinctReason | null;
    decision_reason: string | null;
    canonical_iri: string | null;
    decided_by: string | null;
    decided_at: string | null;
    review_request_id: string | null;
    created_at: string | null;
    updated_at: string | null;
}

export interface CandidatePage {
    items: OverlapCandidate[];
    total: number;
    counts_by_status: Record<string, number>;
    last_run: OverlapRun | null;
}

export interface DecisionRequest {
    action: DecisionAction;
    reason_code?: DistinctReason;
    reason?: string;
    canonical_iri?: string;
    target?: 'a' | 'b';
}

export interface DecisionError {
    candidate_id: string;
    code: string;
    message: string;
    params: Record<string, unknown>;
}

export interface BatchDecisionResult {
    decided: OverlapCandidate[];
    errors: DecisionError[];
}
