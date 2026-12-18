/**
 * Settings dialog: loads the admin settings, and saves the edited limits,
 * switches and endpoint list (one per line or comma-separated). A load failure
 * shows only the error, and a number field emptied or out of range is not
 * saved (it would go out as 0).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SettingsDialog from './settings-dialog';

const api = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
const toast = vi.hoisted(() => vi.fn());

vi.mock('@/hooks/use-api', () => ({ useApi: () => api }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

const SETTINGS = {
  max_tables_per_run: 199,
  max_tables_per_run_limit: 199,
  max_active_runs_per_user: 1,
  allow_data_sampling: false,
  sample_size: 5,
  send_column_metadata: true,
  allowed_endpoints: ['other-endpoint'],
  default_endpoint: 'my-endpoint',
  endpoints: ['my-endpoint', 'other-endpoint'],
};

describe('SettingsDialog', () => {
  beforeEach(() => {
    api.get.mockReset().mockResolvedValue({ data: SETTINGS });
    api.put.mockReset().mockResolvedValue({ data: SETTINGS });
    toast.mockReset();
  });

  it('saves the edited settings', async () => {
    const onOpenChange = vi.fn();
    render(<SettingsDialog isOpen onOpenChange={onOpenChange} />);

    const maxTables = await screen.findByLabelText('Tables per run');
    expect(maxTables).toHaveValue(199);
    expect(screen.getByText(/default endpoint, my-endpoint, is always allowed/)).toBeInTheDocument();
    await userEvent.clear(maxTables);
    await userEvent.type(maxTables, '50');
    await userEvent.click(screen.getByLabelText('Send column statistics'));
    await userEvent.click(screen.getByLabelText('Allow sample data'));
    const endpoints = screen.getByLabelText('Additional serving endpoints');
    await userEvent.clear(endpoints);
    await userEvent.type(endpoints, 'a-endpoint, b-endpoint{enter}c-endpoint');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
    expect(api.put).toHaveBeenCalledWith('/api/metadata-generation/settings', {
      max_tables_per_run: 50,
      max_active_runs_per_user: 1,
      allow_data_sampling: true,
      sample_size: 5,
      send_column_metadata: false,
      allowed_endpoints: ['a-endpoint', 'b-endpoint', 'c-endpoint'],
    });
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it('shows the API error and stays open', async () => {
    api.put.mockResolvedValue({ data: null, error: "'bad name' is not a valid serving endpoint name" });
    const onOpenChange = vi.fn();
    render(<SettingsDialog isOpen onOpenChange={onOpenChange} />);

    await screen.findByLabelText('Tables per run');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByText(/not a valid serving endpoint name/)).toBeInTheDocument();
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it('does not save more tables per run than fit the job parameter', async () => {
    render(<SettingsDialog isOpen onOpenChange={vi.fn()} />);

    const maxTables = await screen.findByLabelText('Tables per run');
    await userEvent.clear(maxTables);
    await userEvent.type(maxTables, '200');

    expect(screen.getByText('Enter a whole number from 1 to 199.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    expect(api.put).not.toHaveBeenCalled();
  });

  it('shows a coded refusal in the user\'s language', async () => {
    api.put.mockResolvedValue({
      data: null,
      error: 'English text',
      errorCode: 'metadata_generation_table_limit_too_high',
      errorParams: { limit: 199 },
    });
    render(<SettingsDialog isOpen onOpenChange={vi.fn()} />);

    await screen.findByLabelText('Tables per run');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(
      await screen.findByText('A run can cover at most 199 tables, so that their names fit one job parameter.'),
    ).toBeInTheDocument();
  });

  it('takes the highest table limit from the server', async () => {
    api.get.mockResolvedValue({ data: { ...SETTINGS, max_tables_per_run: 80, max_tables_per_run_limit: 120 } });
    render(<SettingsDialog isOpen onOpenChange={vi.fn()} />);

    const maxTables = await screen.findByLabelText('Tables per run');
    await userEvent.clear(maxTables);
    await userEvent.type(maxTables, '121');

    expect(screen.getByText('Enter a whole number from 1 to 120.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('does not send a sample size left invalid while sampling was on, once it is off again', async () => {
    render(<SettingsDialog isOpen onOpenChange={vi.fn()} />);

    await screen.findByLabelText('Tables per run');
    await userEvent.click(screen.getByLabelText('Allow sample data'));
    await userEvent.clear(screen.getByLabelText('Sample rows per table'));
    await userEvent.click(screen.getByLabelText('Allow sample data'));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
    expect(api.put.mock.calls[0][1]).toMatchObject({ allow_data_sampling: false, sample_size: 5 });
  });

  it('shows only the error when the settings fail to load, not a form of placeholder values', async () => {
    api.get.mockResolvedValue({ data: null, error: 'Forbidden' });
    render(<SettingsDialog isOpen onOpenChange={vi.fn()} />);

    expect(await screen.findByText('Forbidden')).toBeInTheDocument();
    expect(screen.queryByLabelText('Tables per run')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it.each([
    ['emptied', ''],
    ['out of range', '9000'],
    ['not whole', '2.5'],
  ])('does not save a limit that is %s', async (_label, value) => {
    render(<SettingsDialog isOpen onOpenChange={vi.fn()} />);

    const maxTables = await screen.findByLabelText('Tables per run');
    await userEvent.clear(maxTables);
    if (value) await userEvent.type(maxTables, value);

    expect(maxTables).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByText('Enter a whole number from 1 to 199.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(api.put).not.toHaveBeenCalled();
  });
});
