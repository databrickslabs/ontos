// Single source of truth for settings types

import type { DeploymentPolicy } from './deployment-policy';

export enum FeatureAccessLevel {
    NONE = "None",
    READ_ONLY = "Read-only",
    USE = "Use",
    READ_WRITE = "Read/Write",
    FILTERED = "Filtered",
    FULL = "Full",
    ADMIN = "Admin",
}

// Permission group buckets — mirror the sidebar nav groups plus a Settings
// bucket and a catch-all `Other` bucket for cross-cutting permissions.
// Used by the role configuration UI to group features by area.
export type PermissionGroup =
    | 'Discover'
    | 'Build'
    | 'Govern'
    | 'Deploy'
    | 'Settings'
    | 'Other';

export const PERMISSION_GROUP_ORDER: PermissionGroup[] = [
    'Discover',
    'Build',
    'Govern',
    'Deploy',
    'Settings',
    'Other',
];

export interface FeatureConfig {
    name: string;
    allowed_levels: FeatureAccessLevel[];
    group?: PermissionGroup;
    /**
     * When true, the feature is enforced at the API layer but is not
     * surfaced as a configurable row in the role editor. Used for
     * backend-only permissions that admins implicitly hold (e.g.
     * `notifications`, `entity_subscriptions`).
     */
    hidden_from_role_dialog?: boolean;
    /**
     * When true, the feature has no dedicated sidebar entry — it is
     * surfaced inline (panels on detail pages, inline actions, etc.).
     * The role editor renders these features in a separate "Background"
     * sub-section under their primary group so admins can distinguish
     * them from the main sidebar features.
     */
    cross_cutting?: boolean;
}

export enum HomeSection {
    REQUIRED_ACTIONS = 'REQUIRED_ACTIONS',
    DATA_CURATION = 'DATA_CURATION',
    DISCOVERY = 'DISCOVERY',
    // Journey home (#1347): replaces the Full overview for the roles that have it.
    JOURNEY = 'JOURNEY',
    // Marketplace home (#1325): the marketplace page replaces the home page.
    MARKETPLACE = 'MARKETPLACE',
}

// --- Approval Privileges ---
export enum ApprovalEntity {
    DOMAINS = 'DOMAINS',
    CONTRACTS = 'CONTRACTS',
    PRODUCTS = 'PRODUCTS',
    BUSINESS_TERMS = 'BUSINESS_TERMS',
    ASSET_REVIEWS = 'ASSET_REVIEWS',
}

export type ApprovalPrivileges = Partial<Record<ApprovalEntity, boolean>>;

// Sentinel value for "no role required" in role request permissions
export const NO_ROLE_SENTINEL = '__NO_ROLE__';

export interface AppRole {
    id: string;
    name: string;
    description?: string | null;
    assigned_groups: string[];
    /** Individual users (by email) assigned to this role, parallel to assigned_groups (#196/#760). */
    assigned_users?: string[];
    feature_permissions: Record<string, FeatureAccessLevel>;
    home_sections?: HomeSection[];
    /** Feature ids hidden from this role's menus (#1325). Visibility only, not access. */
    hidden_nav_features?: string[];
    approval_privileges?: ApprovalPrivileges;
    deployment_policy?: DeploymentPolicy | null;
    is_admin?: boolean;
    /** Import privilege (#853 review): may this role adopt an entity's UUID from an imported file as the primary key? */
    can_adopt_entity_ids?: boolean;
    // Role hierarchy fields
    requestable_by_roles?: string[];  // Role IDs that can request this role (use '__NO_ROLE__' for users without any role)
    approver_roles?: string[];  // Role IDs that can approve access requests for this role
}

export type UserPermissions = Record<string, FeatureAccessLevel>;


// --- Search Configuration Types ---

export enum MatchType {
    PREFIX = "prefix",
    SUBSTRING = "substring",
    EXACT = "exact",
    FUZZY = "fuzzy",
}

export enum SortField {
    MATCH_PRIORITY = "match_priority",
    BOOST_SCORE = "boost_score",
    TITLE_ASC = "title_asc",
    TITLE_DESC = "title_desc",
}

export interface FieldConfig {
    indexed: boolean;
    match_type: MatchType;
    priority: number;
    boost: number;
    source?: string | null;
    /** Match query stems in this field; null/absent = the type's setting, else the global default. */
    stemming?: boolean | null;
}

export interface DefaultFieldsConfig {
    title: FieldConfig;
    description: FieldConfig;
    tags: FieldConfig;
}

export interface DefaultsConfig {
    fields: DefaultFieldsConfig;
}

export interface AssetTypeConfig {
    enabled: boolean;
    inherit_defaults: boolean;
    fields: Record<string, FieldConfig>;
    extra_fields: Record<string, FieldConfig>;
    /** Stemming for this type's fields that don't set it; null/absent = the global default. */
    stemming?: boolean | null;
}

export interface RankingConfig {
    primary_sort: SortField;
    secondary_sort: SortField;
    tertiary_sort: SortField;
}

/** Live search backend/engine state: requested vs active, and why they differ. */
export interface SearchEngineStatus {
    backend_requested?: string;
    backend_active?: string;
    engine_requested?: string | null;
    engine_active?: string | null;
    trgm?: boolean;
    lakebase_installed?: string[];
    reason?: string | null;
    probe_last_at?: string | null;
    probe_last_outcome?: string | null;
    status?: string;
}

export type SearchMode = 'auto' | 'lexical' | 'semantic' | 'hybrid';

/** Keyword + semantic fusion (Reciprocal Rank Fusion) on the Postgres backend. */
export interface HybridConfig {
    mode: SearchMode;
    lexical_weight: number;
    bm25_weight: number;
    vector_weight: number;
    rrf_k: number;
    candidate_limit: number;
    min_vector_similarity: number;
}

/** Match query terms by their stem too (#1851); off by default. */
export interface StemmingConfig {
    enabled: boolean;
    weight: number;
}

export interface SearchConfig {
    version: string;
    defaults: DefaultsConfig;
    asset_types: Record<string, AssetTypeConfig>;
    ranking: RankingConfig;
    hybrid: HybridConfig;
    stemming: StemmingConfig;
}

export interface SearchConfigUpdate {
    defaults?: DefaultsConfig;
    asset_types?: Record<string, AssetTypeConfig>;
    ranking?: RankingConfig;
    hybrid?: HybridConfig;
    stemming?: StemmingConfig;
}