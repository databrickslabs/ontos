import { describe, it, expect } from 'vitest';
import {
  contractActionVisibility, inPersonalDraftStage, isContractPersonalDraft, isDraftOwner,
  productActionVisibility,
} from './action-visibility';

const contractBase = {
  status: 'proposed',
  canWrite: true,
  canApprove: true,
  canEditInPlace: true,
  isPersonalDraft: false,
};

describe('contractActionVisibility (#1730)', () => {
  it('shows Approve/Reject on a pending review only to a CONTRACTS approver', () => {
    expect(contractActionVisibility(contractBase).approveReject).toBe(true);
    expect(contractActionVisibility({ ...contractBase, status: 'under_review' }).approveReject).toBe(true);
    expect(contractActionVisibility({ ...contractBase, canApprove: false }).approveReject).toBe(false);
  });

  it('never shows Approve/Reject outside a pending review, even for an approver', () => {
    expect(contractActionVisibility({ ...contractBase, status: 'draft' }).approveReject).toBe(false);
    expect(contractActionVisibility({ ...contractBase, status: 'active' }).approveReject).toBe(false);
  });

  it('hides Clone for Editing and New Version from a read-only user on an active contract', () => {
    const v = contractActionVisibility({
      status: 'active', canWrite: false, canApprove: false, canEditInPlace: false, isPersonalDraft: false,
    });
    expect(v.cloneForEditing).toBe(false);
    expect(v.newVersion).toBe(false);
    expect(v.editMetadata).toBe(false);
    expect(v.delete).toBe(false);
  });

  it('shows Clone for Editing to a writer on an active contract', () => {
    const v = contractActionVisibility({
      status: 'active', canWrite: true, canApprove: false, canEditInPlace: false, isPersonalDraft: false,
    });
    expect(v.cloneForEditing).toBe(true);
    expect(v.newVersion).toBe(true);
    expect(v.editMetadata).toBe(false);
    expect(v.delete).toBe(false);
  });

  it('shows edit and delete to a writer when the contract is editable in place', () => {
    const v = contractActionVisibility({ ...contractBase, status: 'draft' });
    expect(v.editMetadata).toBe(true);
    expect(v.delete).toBe(true);
    expect(v.cloneForEditing).toBe(false);
  });

  it('hides every write action from a user without write permission, even when editable', () => {
    const v = contractActionVisibility({ ...contractBase, status: 'draft', canWrite: false });
    expect(v.editMetadata).toBe(false);
    expect(v.delete).toBe(false);
    expect(v.newVersion).toBe(false);
    expect(v.cloneForEditing).toBe(false);
  });

  it('hides New Version and Clone on a personal draft (the draft banner handles those)', () => {
    const v = contractActionVisibility({ ...contractBase, status: 'draft', isPersonalDraft: true });
    expect(v.newVersion).toBe(false);
    expect(v.cloneForEditing).toBe(false);
  });

  it('shows Commit / Discard on a personal draft only to its owner (#2002)', () => {
    const draft = { ...contractBase, status: 'draft', isPersonalDraft: true };
    expect(contractActionVisibility({ ...draft, isDraftOwner: true }).commitDiscard).toBe(true);
    expect(contractActionVisibility({ ...draft, isDraftOwner: false }).commitDiscard).toBe(false);
    expect(contractActionVisibility(draft).commitDiscard).toBe(false);
    expect(contractActionVisibility({ ...contractBase, isDraftOwner: true }).commitDiscard).toBe(false);
  });
});

describe('a stale draft stamp outside draft (#2002 review)', () => {
  it('shows no Commit / Discard on a stamped contract that left draft, even to its owner', () => {
    const stamped = { ...contractBase, isPersonalDraft: true, isDraftOwner: true };
    expect(contractActionVisibility({ ...stamped, status: 'proposed' }).commitDiscard).toBe(false);
    expect(contractActionVisibility({ ...stamped, status: 'active' }).commitDiscard).toBe(false);
    expect(contractActionVisibility({ ...stamped, status: 'draft' }).commitDiscard).toBe(true);
    // The Stage Category wins over the key: a custom group's first stage
    expect(contractActionVisibility({ ...stamped, status: 'idea', statusCategory: 'draft' })
      .commitDiscard).toBe(true);
    expect(contractActionVisibility({ ...stamped, status: 'draft', statusCategory: 'review' })
      .commitDiscard).toBe(false);
  });

  it('is a personal draft only with an owner stamp in the draft stage', () => {
    const owner = 'producer@test.local';
    expect(isContractPersonalDraft({ draftOwnerId: owner, status: 'draft' })).toBe(true);
    expect(isContractPersonalDraft({ draftOwnerId: owner, status: 'proposed' })).toBe(false);
    expect(isContractPersonalDraft({ draftOwnerId: owner, status: 'active', status_category: 'active' }))
      .toBe(false);
    expect(isContractPersonalDraft({ draftOwnerId: owner, status: 'idea', status_category: 'draft' }))
      .toBe(true);
    expect(isContractPersonalDraft({ draftOwnerId: null, status: 'draft' })).toBe(false);
    expect(isContractPersonalDraft(null)).toBe(false);
    expect(inPersonalDraftStage('DRAFT')).toBe(true);
    expect(inPersonalDraftStage(undefined)).toBe(false);
  });
});

describe('isDraftOwner (#2002)', () => {
  it('matches the draft owner against the username, as the commit route does', () => {
    expect(isDraftOwner('producer@test.local', { username: 'producer@test.local' })).toBe(true);
    expect(isDraftOwner('producer@test.local', { username: 'steward@test.local' })).toBe(false);
    expect(isDraftOwner(null, { username: 'producer@test.local' })).toBe(false);
    expect(isDraftOwner('producer@test.local', null)).toBe(false);
    expect(isDraftOwner('producer@test.local', { username: null })).toBe(false);
  });
});

describe('productActionVisibility (#1730)', () => {
  it('hides Delete unless the user is a data-products admin', () => {
    expect(productActionVisibility({ canAdmin: false, canModify: true, isReadOnly: false }).delete).toBe(false);
    expect(productActionVisibility({ canAdmin: true, canModify: false, isReadOnly: true }).delete).toBe(true);
  });

  it('hides Create Genie Agent from a read-only consumer on an active product', () => {
    const v = productActionVisibility({ canAdmin: false, canModify: false, isReadOnly: true });
    expect(v.createGenieSpace).toBe(false);
    expect(v.newVersion).toBe(false);
    expect(v.delete).toBe(false);
  });

  it('shows Create Genie Agent and New Version to a user who can modify the product', () => {
    const v = productActionVisibility({ canAdmin: false, canModify: true, isReadOnly: false });
    expect(v.createGenieSpace).toBe(true);
    expect(v.newVersion).toBe(true);
  });

  it('hides New Version when the product is read-only even if canModify is set', () => {
    const v = productActionVisibility({ canAdmin: true, canModify: true, isReadOnly: true });
    expect(v.newVersion).toBe(false);
  });
});
