// Types for Sync Domains (#761) — bidirectional Ontos <-> Unity Catalog domain sync.
// Mirrors src/backend/src/models/domain_sync.py.

export type SyncDirection = 'import_from_uc' | 'export_to_uc';

export type SyncAction = 'create' | 'match' | 'skip' | 'error';

export interface DomainSyncNode {
  name: string;
  level: number; // 1 = root domain, 2..5 = subdomain, 6+ = too deep
  action: SyncAction;
  reason?: string | null; // English fallback of reason_code
  reason_code?: string | null;
  reason_params?: Record<string, unknown>;
  tag_key?: string | null; // full UC tag key, e.g. 'Finance/Tax'
  parent_name?: string | null;
  ontos_id?: string | null;
  uc_domain_id?: string | null;
}

export interface DomainSyncMessage {
  code: string;
  message: string; // English fallback
  params: Record<string, unknown>;
}

export interface DomainSyncPreview {
  direction: SyncDirection;
  nodes: DomainSyncNode[];
  to_create: number;
  to_match: number;
  to_skip: number;
  warnings: DomainSyncMessage[];
}

export interface DomainSyncResult {
  direction: SyncDirection;
  created: number;
  matched: number;
  skipped: number;
  errors: number;
  error_messages: string[];
  nodes: DomainSyncNode[];
}

export interface ImportSyncRequest {
  target_root_id?: string | null;
}

export interface ExportSyncRequest {
  anchor_domain_id?: string | null;
}
