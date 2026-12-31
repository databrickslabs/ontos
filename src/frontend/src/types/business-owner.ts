export type OwnerObjectType =
  | 'data_product'
  | 'data_contract'
  | 'data_domain'
  | 'business_term'
  | 'asset'
  | 'tag'
  | 'access_policy'
  | 'access_audience'
  | 'access_asset_collection'
  | 'access_target'
  | 'authority_relation';

/** Who holds the role: one user (``user_email``) or a workspace group (#1795). */
export type OwnerPrincipalType = 'user' | 'group';

export interface BusinessOwnerRead {
  id: string;
  object_type: OwnerObjectType;
  object_id: string;
  principal_type?: OwnerPrincipalType;
  /** Null for a group owner. */
  user_email: string | null;
  /** The group's workspace id (a group owner). */
  group_id?: string | null;
  /** The user's name, or a group's display name. */
  user_name?: string | null;
  role_id: string;
  role_name?: string | null;
  /** Whether the role makes the user an owner for owner-routed approvals (Data Owner, Owner) */
  is_owner_role?: boolean;
  is_active: boolean;
  assigned_at: string;
  removed_at?: string | null;
  removal_reason?: string | null;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface BusinessOwnerCreate {
  object_type: OwnerObjectType;
  object_id: string;
  principal_type?: OwnerPrincipalType;
  user_email?: string;
  user_name?: string | null;
  /** Display name of the workspace group (principal_type 'group'). */
  group_name?: string;
  role_id: string;
}

export interface BusinessOwnerUpdate {
  user_email?: string | null;
  user_name?: string | null;
  role_id?: string | null;
  is_active?: boolean | null;
  removal_reason?: string | null;
}

export interface BusinessOwnerHistory {
  object_type: OwnerObjectType;
  object_id: string;
  current_owners: BusinessOwnerRead[];
  previous_owners: BusinessOwnerRead[];
}
