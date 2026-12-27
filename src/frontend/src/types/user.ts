export type IdentityIssue = 'groups_unavailable' | 'user_token_missing' | 'scope_missing' | 'lookup_failed';

export interface UserInfo {
  email: string | null;
  username: string | null;
  user: string | null; // Often the display name or username again
  ip: string | null;
  groups: string[] | null; // List of group names
  // Why the identity is incomplete (see backend IDENTITY_ISSUE_*); absent when fully resolved.
  identity_issue?: IdentityIssue | null;
} 