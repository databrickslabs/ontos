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

// What goes over the wire: JSON drops an undefined key, so a cleared field must be
// null (the backend keeps a stored field whose key is left out)
const wire = (onSubmit: ReturnType<typeof renderDialog>) =>
  JSON.parse(JSON.stringify(onSubmit.mock.calls[0][0]));

describe('ServerConfigFormDialog', () => {
  beforeEach(() => toastMock.mockClear());

  it('keeps the fields it does not edit when a server is edited', async () => {
    const onSubmit = renderDialog(STORED);

    const description = await screen.findByDisplayValue('Production');
    await userEvent.clear(description);
    await userEvent.type(description, 'Production, EU');
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    // the fields the form shows but the server doesn't have go as null
    expect(wire(onSubmit)).toEqual({
      ...STORED, description: 'Production, EU', port: null, database: null, location: null,
    });
  });

  it('clears a field the form edits when it is emptied', async () => {
    const onSubmit = renderDialog(STORED);

    await userEvent.clear(await screen.findByDisplayValue('adb-1.cloud.databricks.com'));
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const sent = wire(onSubmit);
    expect(sent.host).toBeNull();
    expect(sent.catalog).toBe('main');
    expect(sent.region).toBe('eu-west-1');
  });

  it('edits the stored catalog in the Database/Catalog field', async () => {
    const onSubmit = renderDialog(STORED);

    const field = await screen.findByDisplayValue('main');
    await userEvent.clear(field);
    await userEvent.type(field, 'analytics');
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const sent = wire(onSubmit);
    expect(sent.catalog).toBe('analytics');
    expect(sent.database).toBeNull();
  });

  it('sends a null catalog when the Database/Catalog field of a catalog-only server is cleared', async () => {
    const onSubmit = renderDialog(STORED);

    await userEvent.clear(await screen.findByDisplayValue('main'));
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const sent = wire(onSubmit);
    expect(sent).toHaveProperty('catalog', null);
    expect(sent).toHaveProperty('database', null);
  });

  it('drops the previous type\'s hidden fields when the type changes', async () => {
    // Radix Select needs these in jsdom
    Element.prototype.hasPointerCapture = () => false;
    Element.prototype.releasePointerCapture = () => {};
    Element.prototype.scrollIntoView = () => {};
    const onSubmit = renderDialog(STORED);

    await screen.findByDisplayValue('Production');
    await userEvent.click(screen.getByRole('combobox', { name: /type/i }));
    await userEvent.click(await screen.findByRole('option', { name: 'postgres' }));
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const sent = wire(onSubmit);
    expect(sent.type).toBe('postgres');
    for (const key of ['catalog', 'project', 'account', 'region'] as const) {
      expect(sent, key).toHaveProperty(key, null);
    }
    // The shown catalog value moves to the new type's database; the rest is kept
    expect(sent.database).toBe('main');
    expect(sent.roles).toEqual(STORED.roles);
    expect(sent.customProperties).toEqual(STORED.customProperties);
    expect(sent.id).toBe('srv-1');
  });

  it.each([
    // databricks -> trino: both have a catalog, the value stays the catalog
    [STORED, 'trino', { catalog: 'main', database: null }],
    // snowflake -> databricks: the shown database becomes the catalog
    [{ ...STORED, type: 'snowflake', catalog: undefined, database: 'SALES' }, 'databricks',
      { catalog: 'SALES', database: null }],
  ] as const)('on a switch to %#, the Database/Catalog field goes to the new type\'s field', async (initial, newType, expected) => {
    Element.prototype.hasPointerCapture = () => false;
    Element.prototype.releasePointerCapture = () => {};
    Element.prototype.scrollIntoView = () => {};
    const onSubmit = renderDialog(initial as ServerConfig);

    await screen.findByDisplayValue('Production');
    await userEvent.click(screen.getByRole('combobox', { name: /type/i }));
    await userEvent.click(await screen.findByRole('option', { name: newType }));
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const sent = wire(onSubmit);
    expect(sent.type).toBe(newType);
    expect(sent).toMatchObject(expected);
  });

  it('sends only the form fields for a new server', async () => {
    const onSubmit = renderDialog();

    await userEvent.type(screen.getByRole('textbox', { name: /server name/i }), 'dev');
    await userEvent.click(saveButton());

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(wire(onSubmit)).toEqual({
      server: 'dev',
      type: 'databricks',
      description: null,
      environment: 'production',
      host: null,
      port: null,
      database: null,
      schema: null,
      location: null,
    });
  });
});
