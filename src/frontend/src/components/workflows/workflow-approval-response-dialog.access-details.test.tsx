/**
 * An access request's details show the data product's output ports and
 * principals by name (they showed "[object Object]"), leave out empty lists,
 * and don't repeat fields already shown.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

import i18n from '@/i18n/config';
import WorkflowApprovalResponseDialog from './workflow-approval-response-dialog';

const api = vi.hoisted(() => ({
  get: async () => ({ data: null }),
  post: vi.fn(async () => ({ data: {} })),
  toast: vi.fn(),
}));

vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: api.get, post: api.post }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: api.toast }) }));
vi.mock('@/hooks/use-is-ontos-admin', () => ({ useIsOntosAdmin: () => false }));

const PORT = { name: 'orders', catalog: 'ontos_demo_dev2_catalog', schema: 'eazle', table: 'orders', fqn: 'ontos_demo_dev2_catalog.eazle.orders' };

function renderDialog(fullPayload: Record<string, unknown>) {
  return render(
    <WorkflowApprovalResponseDialog
      isOpen
      onOpenChange={() => {}}
      payload={{
        execution_id: 'e-1',
        entity_type: 'access_grant',
        entity_name: 'eB2B Orders',
        permission_level: 'READ',
        requested_duration_days: 30,
        full_payload: { permission_level: 'READ', ...fullPayload },
      } as never}
    />,
  );
}

afterEach(async () => {
  await i18n.changeLanguage('en');
});

/** The request details beyond the summary sit behind the "Details" toggle. */
async function openDetails() {
  fireEvent.click(await screen.findByRole('button', { name: /^(Details|Detalhes)$/ }));
}

describe('WorkflowApprovalResponseDialog access request details', () => {
  it('shows output ports by table name, not as [object Object]', async () => {
    renderDialog({ output_ports: [PORT], catalogs: ['ontos_demo_dev2_catalog'] });
    await openDetails();
    expect(await screen.findByText('ontos_demo_dev2_catalog.eazle.orders')).toBeInTheDocument();
    expect(screen.queryByText(/\[object Object\]/)).toBeNull();
  });

  it('shows principals with their type and leaves out empty lists', async () => {
    renderDialog({
      consumer_principals: [{ type: 'group', value: 'nl-commercial' }],
      consumer_principals_value: 'nl-commercial',
      output_ports: [],
    });
    await openDetails();
    expect(await screen.findByText('nl-commercial (group)')).toBeInTheDocument();
    expect(screen.queryByText(/Output Ports/)).toBeNull();
    // consumer_principals_value repeats the first principal
    expect(screen.queryByText(/Consumer Principals Value/)).toBeNull();
  });

  it('does not repeat the permission level of requests made before #1687', async () => {
    renderDialog({ requested_permission_level: 'READ', wizard_data: { team: 'x' } });
    await screen.findByText('30 days');
    expect(screen.queryByText(/Requested Permission Level/)).toBeNull();
    expect(screen.queryByText(/Wizard Data/)).toBeNull();
  });
});
