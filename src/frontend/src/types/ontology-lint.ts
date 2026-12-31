/** Findings of the ontology quality checks (lint), as `GET .../lint` returns them. */
export type LintSeverity = 'error' | 'warning' | 'info';
export type LintState = 'open' | 'accepted' | 'dismissed';
export type LintAction = 'accept' | 'dismiss' | 'reopen';

export interface LintFinding {
  rule_id: string;
  severity: LintSeverity;
  iri: string;
  /** The label of the IRI, else its local name. */
  name: string;
  /** `ontology_lint.message.<rule_id>`; the UI translates it with `params`. */
  message_code: string;
  /** English fallback of the message. */
  message: string;
  params: Record<string, unknown>;
  /** `ontology_lint.fix.<fix>`. */
  fix_code: string;
  state: LintState;
  note?: string | null;
  decided_by?: string | null;
  decided_at?: string | null;
}

export interface LintSummary {
  open: number;
  by_severity: Partial<Record<LintSeverity, number>>;
  by_rule: Record<string, number>;
  accepted: number;
  dismissed: number;
}

export interface LintResult {
  collection_iri: string;
  collection_label?: string | null;
  third_party: boolean;
  excluded: boolean;
  /** A third-party vocabulary over the size limit: not linted, even when asked. */
  too_large?: boolean;
  triples?: number | null;
  max_triples?: number | null;
  findings: LintFinding[];
  summary: LintSummary;
}
