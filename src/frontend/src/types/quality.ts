export type EntityKind = 'data_domain' | 'data_product' | 'data_contract' | 'asset';

export type QualityDimension =
  | 'accuracy'
  | 'completeness'
  | 'conformity'
  | 'consistency'
  | 'coverage'
  | 'timeliness'
  | 'uniqueness'
  | 'other';

export type QualitySource =
  | 'manual'
  | 'dbt'
  | 'dqx'
  | 'great_expectations'
  | 'soda'
  | 'external';

export const QUALITY_DIMENSIONS: QualityDimension[] = [
  'accuracy', 'completeness', 'conformity', 'consistency',
  'coverage', 'timeliness', 'uniqueness', 'other',
];

export const QUALITY_SOURCES: QualitySource[] = [
  'manual', 'dbt', 'dqx', 'great_expectations', 'soda', 'external',
];

export interface QualityItem {
  id: string;
  entity_id: string;
  entity_type: EntityKind;
  title?: string | null;
  description?: string | null;
  dimension: QualityDimension;
  source: QualitySource;
  score_percent: number;
  checks_passed?: number | null;
  checks_total?: number | null;
  measured_at: string;
  /** The rule measured (a contract's quality check id, #898); a rule's measurement has its column. */
  check_id?: string | null;
  /** The column measured (a contract schema property id). */
  property_id?: string | null;
  /** Read-only: the rule's fingerprint when measured (kept after the rule is deleted). */
  check_fingerprint?: string | null;
  /** Read-only: the names of the linked rule and column. */
  check_name?: string | null;
  property_name?: string | null;
  /** The source's run (#1102): a re-post of it changes nothing, a newer run updates the row. */
  external_run_id?: string | null;
  created_by?: string | null;
  updated_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface QualityItemCreate {
  entity_id: string;
  entity_type: EntityKind;
  title?: string | null;
  description?: string | null;
  dimension: QualityDimension;
  source?: QualitySource;
  score_percent: number;
  checks_passed?: number | null;
  checks_total?: number | null;
  measured_at?: string | null;
  check_id?: string | null;
  property_id?: string | null;
  external_run_id?: string | null;
}

export interface QualityItemUpdate extends Partial<Omit<QualityItemCreate, 'entity_id' | 'entity_type' | 'external_run_id'>> {}

/** One rule's result in a run (POST /api/data-contracts/{id}/quality-results, #898). */
export interface QualityCheckResult {
  check_id?: string | null;
  fingerprint?: string | null;
  score_percent?: number | null;
  checks_passed?: number | null;
  checks_total?: number | null;
  passed?: boolean | null;
  dimension?: QualityDimension | null;
  title?: string | null;
  description?: string | null;
}

export interface QualityRunResults {
  source?: QualitySource;
  measured_at?: string | null;
  external_run_id?: string | null;
  results: QualityCheckResult[];
}

export interface QualitySummary {
  overall_score_percent: number;
  items_count: number;
  by_dimension: Record<string, number>;
  by_source: Record<string, number>;
  measured_at?: string | null;
  /** The source of the latest measurement (an asset's last DQ run, #2125). */
  measured_source?: string | null;
}

/** A gate on an asset's last data quality run failed (#2125): no run, or a stale one. */
export type DqRunGateState = { code: 'maturity_dq_no_run' | 'maturity_dq_run_stale'; days?: number | null } | null;

export const dimensionColors: Record<QualityDimension, string> = {
  accuracy: '#3b82f6',
  completeness: '#22c55e',
  conformity: '#8b5cf6',
  consistency: '#f59e0b',
  coverage: '#06b6d4',
  timeliness: '#ec4899',
  uniqueness: '#f97316',
  other: '#64748b',
};

export function scoreColor(pct: number): string {
  if (pct >= 90) return '#22c55e';
  if (pct >= 70) return '#f59e0b';
  return '#ef4444';
}
