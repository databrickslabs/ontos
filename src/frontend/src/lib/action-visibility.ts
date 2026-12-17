/**
 * Which header actions a user may see on a contract or product detail page (#1730).
 *
 * Status alone is not enough: an action is shown only when the caller's
 * permission allows it, mirroring the server gate of the matching route:
 *   - Approve / Reject  -> ApprovalChecker('CONTRACTS') (approval privilege)
 *   - Clone, New Version, Edit Metadata, Delete (contracts) -> data-contracts READ_WRITE
 *   - Delete (products) -> data-products ADMIN
 *   - Create Genie Agent, New Version (products) -> canModify (write + ownership/status)
 */

export interface ContractActionInput {
  status: string | null | undefined;
  /** data-contracts READ_WRITE (permissions store) */
  canWrite: boolean;
  /** CONTRACTS approval privilege (userHasApprovalPrivilege) */
  canApprove: boolean;
  /** Editable in place: admin, or draft/proposed status */
  canEditInPlace: boolean;
  isPersonalDraft: boolean;
  /** The caller owns the personal draft (isDraftOwner) */
  isDraftOwner?: boolean;
  /** Stage Category of ``status`` (``status_category`` of the contract GET) */
  statusCategory?: string | null;
  /** The stage awaits a steward's decision (by stage category); default: proposed / under_review */
  awaitingReview?: boolean;
}

export interface ContractActionVisibility {
  approveReject: boolean;
  /** Commit Changes / Discard Draft: the owner's, as the commit and discard routes */
  commitDiscard: boolean;
  cloneForEditing: boolean;
  newVersion: boolean;
  editMetadata: boolean;
  delete: boolean;
}

export function contractActionVisibility(args: ContractActionInput): ContractActionVisibility {
  const status = (args.status || '').toLowerCase();
  const awaitingReview = args.awaitingReview
    ?? (status === 'proposed' || status === 'under_review');
  return {
    approveReject: awaitingReview && args.canApprove,
    commitDiscard: args.isPersonalDraft && !!args.isDraftOwner
      && inPersonalDraftStage(args.status, args.statusCategory),
    cloneForEditing: args.canWrite && !args.canEditInPlace && !args.isPersonalDraft,
    newVersion: args.canWrite && !args.isPersonalDraft,
    editMetadata: args.canWrite && args.canEditInPlace,
    delete: args.canWrite && args.canEditInPlace,
  };
}

/**
 * Whether a contract is in the stage a personal draft lives in: the first, draft stage
 * of its lifecycle. The GET sends ``draftOwnerId`` only there; the UI checks the stage
 * as well, so a stamp left on a proposed or active contract never shows the "Personal
 * Draft" banner or Discard (#2002). The Stage Category when known, else the status key.
 */
export function inPersonalDraftStage(
  status: string | null | undefined,
  statusCategory?: string | null,
): boolean {
  const category = (statusCategory || '').toLowerCase();
  if (category) return category === 'draft';
  return (status || '').toLowerCase() === 'draft';
}

/** A personal draft: stamped with an owner, and in the draft stage (#2002). */
export function isContractPersonalDraft(contract: {
  draftOwnerId?: string | null;
  status?: string | null;
  status_category?: string | null;
} | null | undefined): boolean {
  return contract?.draftOwnerId != null
    && inPersonalDraftStage(contract.status, contract.status_category);
}

/**
 * Whether the caller owns a personal draft. The commit and discard routes compare
 * ``draft_owner_id`` with the caller's username, so this does too (#2002).
 */
export function isDraftOwner(
  draftOwnerId: string | null | undefined,
  user: { username?: string | null } | null | undefined,
): boolean {
  return !!draftOwnerId && !!user?.username && draftOwnerId === user.username;
}

export interface ProductActionInput {
  /** data-products ADMIN */
  canAdmin: boolean;
  /** Result of canUserModifyProduct (write + ownership + editable status) */
  canModify: boolean;
  /** Result of isProductReadOnly */
  isReadOnly: boolean;
}

export interface ProductActionVisibility {
  createGenieSpace: boolean;
  newVersion: boolean;
  delete: boolean;
}

export function productActionVisibility(args: ProductActionInput): ProductActionVisibility {
  return {
    createGenieSpace: args.canModify,
    newVersion: !args.isReadOnly && args.canModify,
    delete: args.canAdmin,
  };
}
