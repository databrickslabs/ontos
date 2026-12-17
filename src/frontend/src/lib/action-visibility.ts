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
  /** The stage awaits a steward's decision (by stage category); default: proposed / under_review */
  awaitingReview?: boolean;
}

export interface ContractActionVisibility {
  approveReject: boolean;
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
    cloneForEditing: args.canWrite && !args.canEditInPlace && !args.isPersonalDraft,
    newVersion: args.canWrite && !args.isPersonalDraft,
    editMetadata: args.canWrite && args.canEditInPlace,
    delete: args.canWrite && args.canEditInPlace,
  };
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
