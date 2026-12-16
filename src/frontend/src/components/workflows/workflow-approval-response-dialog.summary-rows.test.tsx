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
import WorkflowApprovalResponseDialog from './workflow-approval-response-dialog';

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
});
