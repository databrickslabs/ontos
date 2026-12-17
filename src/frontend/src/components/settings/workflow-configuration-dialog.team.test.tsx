import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';

const toast = vi.fn();
const getMock = vi.fn();
const putMock = vi.fn();

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts && 'teamId' in opts ? `${key}:${opts.teamId}`
        : opts && 'arguments' in opts ? `${key}:${opts.arguments}` : key,
    i18n: { language: 'en' },
  }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast }) }));
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: getMock, post: vi.fn(), put: putMock, delete: vi.fn() }),
}));

import WorkflowConfigurationDialog from './workflow-configuration-dialog';

const ownerTeam = {
  name: 'owner_team_id', type: 'team', required: false, default: null,
  description: 'Owner team of the drafts the import creates',
};
const teams = [
  { id: 't-1', name: 'sales-team', title: 'Sales' },
  { id: 't-2', name: 'finance-team', title: null },
];

function serverHas(saved: Record<string, unknown>, teamList: unknown = teams) {
  getMock.mockImplementation(async (url: string) => {
    if (url.endsWith('/parameter-definitions')) return { data: [ownerTeam] };
    if (url.endsWith('/configuration')) return { data: { workflow_id: 'uc_bulk_import', configuration: saved } };
    if (url === '/api/teams') return teamList === 'denied' ? { data: {}, error: 'Forbidden', status: 403 } : { data: teamList };
    return { data: null };
  });
}

function renderDialog(onOpenChange = vi.fn()) {
  render(
    <WorkflowConfigurationDialog open onOpenChange={onOpenChange} workflowId="uc_bulk_import" workflowName="UC Bulk Import" />,
  );
  return onOpenChange;
}

describe('WorkflowConfigurationDialog team parameter (#1640)', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows the saved team by its title', async () => {
    serverHas({ owner_team_id: 't-1' });
    renderDialog();

    expect(await screen.findByText('Sales')).toBeInTheDocument();
    expect(getMock).toHaveBeenCalledWith('/api/teams');
  });

  it('shows no team when none is saved', async () => {
    serverHas({ owner_team_id: null });
    renderDialog();

    expect(await screen.findByText('settings:workflowConfig.noTeam')).toBeInTheDocument();
  });

  it('keeps a saved team that no longer exists visible, so it can be cleared', async () => {
    serverHas({ owner_team_id: 'gone' });
    renderDialog();

    expect(await screen.findByText('settings:workflowConfig.unknownTeam:gone')).toBeInTheDocument();
  });

  it('says when the teams cannot be loaded, without calling the saved team unknown', async () => {
    serverHas({ owner_team_id: 't-1' }, 'denied');
    renderDialog();

    expect(await screen.findByText('settings:workflowConfig.teamsUnavailable')).toBeInTheDocument();
    expect(screen.getByText('t-1')).toBeInTheDocument();
    expect(screen.queryByText(/unknownTeam/)).not.toBeInTheDocument();
  });

  it('loads the teams again when it is opened again', async () => {
    serverHas({ owner_team_id: null });
    const { rerender } = render(
      <WorkflowConfigurationDialog open onOpenChange={vi.fn()} workflowId="uc_bulk_import" workflowName="UC Bulk Import" />,
    );
    await screen.findByText('settings:workflowConfig.noTeam');
    rerender(<WorkflowConfigurationDialog open={false} onOpenChange={vi.fn()} workflowId="uc_bulk_import" workflowName="UC Bulk Import" />);
    rerender(<WorkflowConfigurationDialog open onOpenChange={vi.fn()} workflowId="uc_bulk_import" workflowName="UC Bulk Import" />);

    await waitFor(() => expect(getMock.mock.calls.filter(([url]) => url === '/api/teams').length).toBe(2));
  });

  it('shows a warning of the save', async () => {
    serverHas({ owner_team_id: 't-1' });
    putMock.mockResolvedValue({ data: {
      workflow_id: 'uc_bulk_import', configuration: {},
      warnings: [{ code: 'job_arguments_not_updated', params: { arguments: ['--owner_team_id'] } }],
    } });
    const onOpenChange = renderDialog();

    await screen.findByText('Sales');
    fireEvent.click(screen.getByText('settings:workflowConfig.saveButton'));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      description: 'settings:workflowConfig.warnings.jobArgumentsNotUpdated:--owner_team_id',
    })));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it('saves and closes', async () => {
    serverHas({ owner_team_id: 't-1' });
    putMock.mockResolvedValue({ data: { workflow_id: 'uc_bulk_import', configuration: {} } });
    const onOpenChange = renderDialog();

    await screen.findByText('Sales');
    fireEvent.click(screen.getByText('settings:workflowConfig.saveButton'));

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    // Only the team matters here: the body may carry other fields too (e.g. the
    // search stack's optimistic `version`, #1095)
    expect(putMock).toHaveBeenCalledWith(
      '/api/jobs/workflows/uc_bulk_import/configuration',
      expect.objectContaining({
        configuration: expect.objectContaining({ owner_team_id: 't-1' }),
      }),
    );
  });

  it('shows a refused team and stays open', async () => {
    serverHas({ owner_team_id: 't-1' });
    putMock.mockResolvedValue({
      data: {}, error: "Team 't-1' of parameter 'owner_team_id' does not exist",
      errorCode: 'team_not_found', errorParams: { parameter: 'owner_team_id', team_id: 't-1' }, status: 400,
    });
    const onOpenChange = renderDialog();

    await screen.findByText('Sales');
    fireEvent.click(screen.getByText('settings:workflowConfig.saveButton'));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      description: 'settings:workflowConfig.errors.teamNotFound:t-1', variant: 'destructive',
    })));
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it('shows any other save error instead of a success', async () => {
    serverHas({ owner_team_id: null });
    putMock.mockResolvedValue({ data: {}, error: 'Failed to update configuration', status: 500 });
    const onOpenChange = renderDialog();

    await screen.findByText('settings:workflowConfig.noTeam');
    fireEvent.click(screen.getByText('settings:workflowConfig.saveButton'));

    await waitFor(() => expect(toast).toHaveBeenCalledWith(expect.objectContaining({
      description: 'Failed to update configuration', variant: 'destructive',
    })));
    expect(onOpenChange).not.toHaveBeenCalled();
  });
});
