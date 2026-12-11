/** Display helpers for people (owners, team members, imported contacts) — #1829. */

export type Membership = 'in_team' | 'external' | 'imported';

export interface PrincipalInfo {
  name?: string | null;
  /** Email or username; used for contact actions and to match owners against team members. */
  email?: string | null;
  /** Business role (owners), team role or ODCS/ODPS role (imported). */
  role?: string | null;
  membership?: Membership;
  /** ISO timestamp the person became owner. */
  since?: string | null;
  /** Team members can be groups; they get no contact actions. */
  isGroup?: boolean;
}

export function principalLabel(p: PrincipalInfo): string {
  return (p.name || p.email || '').trim() || '?';
}

/** Up to two initials from the name, else from the email's local part. */
export function principalInitials(p: PrincipalInfo): string {
  const source = (p.name || p.email || '?').trim();
  // Names can be emails too (e.g. team members without a display name).
  const local = source.includes('@') ? source.split('@')[0] : source;
  const parts = local.split(/[\s._-]+/).filter(Boolean);
  if (parts.length === 0) return '?';
  const first = parts[0][0];
  const second = parts.length > 1 ? parts[parts.length - 1][0] : '';
  return (first + second).toUpperCase();
}

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function isEmail(value: string | null | undefined): value is string {
  return !!value && EMAIL_RE.test(value.trim());
}

/** The canonical @-mention token used in comment bodies (#239, #329). */
export function mentionToken(email: string): string {
  return `@${email.trim()}`;
}

/** Case-insensitive identity match on email/username. */
export function samePrincipal(a: string | null | undefined, b: string | null | undefined): boolean {
  return !!a && !!b && a.trim().toLowerCase() === b.trim().toLowerCase();
}
