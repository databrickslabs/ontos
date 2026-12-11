import { describe, it, expect } from 'vitest';
import { contractActionVisibility, productActionVisibility } from './action-visibility';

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
});

describe('productActionVisibility (#1730)', () => {
  it('hides Delete unless the user is a data-products admin', () => {
    expect(productActionVisibility({ canAdmin: false, canModify: true, isReadOnly: false }).delete).toBe(false);
    expect(productActionVisibility({ canAdmin: true, canModify: false, isReadOnly: true }).delete).toBe(true);
  });

  it('hides Create Genie Space from a read-only consumer on an active product', () => {
    const v = productActionVisibility({ canAdmin: false, canModify: false, isReadOnly: true });
    expect(v.createGenieSpace).toBe(false);
    expect(v.newVersion).toBe(false);
    expect(v.delete).toBe(false);
  });

  it('shows Create Genie Space and New Version to a user who can modify the product', () => {
    const v = productActionVisibility({ canAdmin: false, canModify: true, isReadOnly: false });
    expect(v.createGenieSpace).toBe(true);
    expect(v.newVersion).toBe(true);
  });

  it('hides New Version when the product is read-only even if canModify is set', () => {
    const v = productActionVisibility({ canAdmin: true, canModify: true, isReadOnly: true });
    expect(v.newVersion).toBe(false);
  });
});
