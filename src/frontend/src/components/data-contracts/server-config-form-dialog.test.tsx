import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const toastMock = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: toastMock }) }));

import ServerConfigFormDialog from './server-config-form-dialog';
import type { ServerConfig } from '@/types/data-contract';

// #1267: the form edits only some of a server's fields. Editing a server on the
// contract page dropped the rest (catalog, project, account, region, roles,
// customProperties), so the next export lost them.
const STORED: ServerConfig = {
  id: 'srv-1',
  server: 'uc-prod',
  type: 'databricks',
  environment: 'prod',
  description: 'Production',
  host: 'adb-1.cloud.databricks.com',
  schema: 'sales',
  catalog: 'main',
  project: 'acme-analytics',
  account: 'acme-eu',
  region: 'eu-west-1',
  roles: [{ role: 'reader', access: 'read' }],
  customProperties: [{ property: 'tier', value: 'gold' }],
  properties: { warehouse: 'WH_S' },
};

function renderDialog(initial?: ServerConfig) {
  const onSubmit = vi.fn(async (_server: ServerConfig) => {});
  render(
    <ServerConfigFormDialog isOpen onOpenChange={() => {}} onSubmit={onSubmit} initial={initial} />,
  );
  return onSubmit;
}

const saveButton = () => screen.getByRole('button', { name: /save changes|add server/i });

describe('ServerConfigFormDialog', () => {
  beforeEach(() => toastMock.mockClear());

  it('keeps the fields it does not edit when a server is edited', async () => {
    const onSubmit = renderDialog(STORED);

    const description = await screen.findByDisplayValue('Production');
    await userEvent.clear(description);
    await userEvent.type(description, 'Production, EU');
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toEqual({ ...STORED, description: 'Production, EU' });
  });

  it('clears a field the form edits when it is emptied', async () => {
    const onSubmit = renderDialog(STORED);

    await userEvent.clear(await screen.findByDisplayValue('adb-1.cloud.databricks.com'));
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const sent = onSubmit.mock.calls[0][0];
    expect(sent.host).toBeUndefined();
    expect(sent.catalog).toBe('main');
    expect(sent.region).toBe('eu-west-1');
  });

  it('sends only the form fields for a new server', async () => {
    const onSubmit = renderDialog();

    await userEvent.type(screen.getByRole('textbox', { name: /server name/i }), 'dev');
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toEqual({
      id: undefined,
      server: 'dev',
      type: 'databricks',
      description: undefined,
      environment: 'production',
      host: undefined,
      port: undefined,
      database: undefined,
      schema: undefined,
      location: undefined,
      properties: undefined,
    });
  });
});
