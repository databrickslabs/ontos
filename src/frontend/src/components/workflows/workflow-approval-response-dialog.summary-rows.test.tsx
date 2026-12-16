/**
 * What the approver decides on is in the summary, without opening "Details":
 * the principal the access is for (on behalf of), the requested status, the
 * replacement and sunset date, and the output ports, catalogs and consumer
 * principals of the request. Only low-value rows (ids, a repeat of the
 * resource's name) stay behind "Details" (#1934 follow-up).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

import i18n from '@/i18n/config';
import WorkflowApprovalResponseDialog, { requestFields } from './workflow-approval-response-dialog';

// Stable references: the dialog's load effect depends on them
const api = vi.hoisted(() => ({
  get: async () => ({ data: null }),
  post: async () => ({ data: {} }),
  toast: () => {},
}));
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: api.get, post: api.post }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: api.toast }) }));
vi.mock('@/hooks/use-is-ontos-admin', () => ({ useIsOntosAdmin: () => false }));

const PORT = { name: 'orders', fqn: 'sales.eazle.orders' };

function renderDialog(payload: Record<string, unknown>) {
  return render(
    <MemoryRouter>
      <WorkflowApprovalResponseDialog
        isOpen
        onOpenChange={() => {}}
        payload={{ execution_id: 'e-1', ...payload } as never}
      />
    </MemoryRouter>,
  );
}

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('WorkflowApprovalResponseDialog summary rows', () => {
  it('shows the principal the access is for without opening Details', async () => {
    renderDialog({
      entity_type: 'access_grant', entity_name: 'Orders', permission_level: 'READ',
      requester_email: 'ann@example.com', on_behalf_of: { type: 'group', value: 'nl-commercial' },
      full_payload: {},
    });

    expect(await screen.findByText('group nl-commercial')).toBeInTheDocument();
  });

  it('shows the decision-relevant request fields in the summary', async () => {
    renderDialog({
      entity_type: 'data_product', entity_id: 'p-1', entity_name: 'Orders',
      full_payload: {
        product_id: 'p-1', product_name: 'Orders',
        target_status: 'deprecated', sunset_date: '2027-03-01',
        replacement_id: 'p-2', replacement_name: 'Orders v2',
        output_ports: [PORT], catalogs: ['sales'],
        consumer_principals: [{ type: 'group', value: 'nl-commercial' }],
      },
    });

    expect(await screen.findByText('2027-03-01')).toBeInTheDocument();
    expect(screen.getByText('Orders v2')).toBeInTheDocument();
    expect(screen.getByText('sales.eazle.orders')).toBeInTheDocument();
    expect(screen.getByText('sales')).toBeInTheDocument();
    expect(screen.getByText('nl-commercial (group)')).toBeInTheDocument();
    expect(screen.getByText('Requested status')).toBeInTheDocument();
    // Ids and a repeat of the resource's name only under Details
    expect(screen.queryByText('p-1')).toBeNull();
    expect(screen.queryByText('Product name')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /^Details$/ }));
    expect(await screen.findByText('Product name')).toBeInTheDocument();
  });

  it('reads the request fields of a workflow approval from its nested trigger payload', async () => {
    // Home passes the notification's payload; the trigger's own payload is nested in it
    renderDialog({
      entity_type: 'data_product', entity_name: 'POS', permission_level: 'READ',
      full_payload: {
        timeout_days: 2, step_id: 's-1', workflow_id: 'w-1',
        full_payload: {
          catalogs: ['sales'], output_ports: [PORT],
          consumer_principals: [{ type: 'group', value: 'nl-commercial' }],
          data_product_name: 'POS', request_id: 'r-1',
        },
      },
    });

    expect(await screen.findByText('nl-commercial (group)')).toBeInTheDocument();
    expect(screen.getByText('sales')).toBeInTheDocument();
    expect(screen.getByText('sales.eazle.orders')).toBeInTheDocument();
    // The workflow's own settings only under Details
    expect(screen.queryByText(/Timeout Days/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /^Details$/ }));
    expect(await screen.findByText(/Timeout Days/)).toBeInTheDocument();
  });

  it('shows the workflow message once and leaves out requester-only and step fields', async () => {
    renderDialog({
      entity_type: 'access_grant', entity_name: 'POS', workflow_message: 'Check the DPA first.',
      full_payload: {
        workflow_message: 'Check the DPA first.', requester_entity_name: 'my own label',
        overdue_since: '2026-12-10', step_id: 's-1', workflow_id: 'w-1',
      },
    });

    expect(await screen.findAllByText('Check the DPA first.')).toHaveLength(1);
    expect(screen.queryByText('my own label')).toBeNull();
    expect(screen.queryByText('2026-12-10')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /^Details$/ }));
    expect(screen.queryByText('my own label')).toBeNull();
  });

  it('keeps an id without a name, and a name that is not the resource, in the summary', async () => {
    renderDialog({
      entity_type: 'data_domain', entity_name: 'Finance',
      full_payload: { domain_id: 'dom-7', name: 'Finance EU', project_id: 'pr-1', project_name: 'Ledger' },
    });

    expect(await screen.findByText('dom-7')).toBeInTheDocument();
    expect(screen.getByText('Finance EU')).toBeInTheDocument();
    expect(screen.getByText('Ledger')).toBeInTheDocument();
    // An id with its name next to it is only under Details
    expect(screen.queryByText('pr-1')).toBeNull();
  });

  it('hides a name that repeats the resource', async () => {
    renderDialog({ entity_type: 'data_domain', entity_name: 'Finance', full_payload: { name: 'Finance' } });

    await screen.findByText(/Data Domain · Finance|Finance/);
    expect(screen.queryByText('Name')).toBeNull();
  });

  it('shows the definition of a concept approval nested in a workflow notification', async () => {
    renderDialog({
      entity_type: 'concept', entity_name: 'Churn',
      full_payload: { step_id: 's-1', full_payload: { definition: 'A customer who left.', concept_type: 'term' } },
    });

    expect(await screen.findByText('A customer who left.')).toBeInTheDocument();
    expect(screen.getByText('term')).toBeInTheDocument();
  });

  it('renders rows with the same label without a duplicate key warning', async () => {
    const warn = vi.spyOn(console, 'error').mockImplementation(() => {});
    renderDialog({
      entity_type: 'concept', entity_name: 'Churn',
      full_payload: { concept_type: 'term', type: 'other type' },
    });
    await screen.findByText('other type');
    expect(warn.mock.calls.some((c) => String(c[0]).includes('same key'))).toBe(false);
    warn.mockRestore();
  });
});

describe('requestFields', () => {
  it('unwraps the trigger payload of a workflow notification only', () => {
    expect(requestFields({ step_id: 's', full_payload: { catalogs: ['a'] } })).toEqual({
      catalogs: ['a'], step_id: 's', full_payload: { catalogs: ['a'] },
    });
    // A trigger entity that carries its own full_payload is read as it is
    const entity = { catalogs: ['b'], full_payload: { catalogs: ['c'] } };
    expect(requestFields(entity)).toBe(entity);
  });
});
