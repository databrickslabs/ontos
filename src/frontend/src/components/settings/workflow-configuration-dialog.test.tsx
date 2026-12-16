/**
 * The workflow configuration dialog reads useApi's answer instead of assuming a
 * resolved PUT is a save (#1095 review): useApi returns {error, errorCode} rather
 * than throwing, so a refused save (409 jobs_config_stale, 502 jobs_config_push_failed,
 * 400 cron errors) must show its coded message and keep the dialog open.
 */
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { renderWithProviders } from '@/test/utils';
import WorkflowConfigurationDialog from './workflow-configuration-dialog';

const mockGet = vi.fn();
const mockPut = vi.fn();
const mockToast = vi.fn();

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mockToast }) }));
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: mockGet, put: mockPut }) }));

const WF = 'search_index_reindex';
const DEFS_URL = `/api/jobs/workflows/${WF}/parameter-definitions`;
const CONFIG_URL = `/api/jobs/workflows/${WF}/configuration`;
const DEFS = [{ name: 'schedule_cron', type: 'string', default: '' }];

const SAVED = { data: { workflow_id: WF, configuration: { schedule_cron: '0 0 1 * * ?' }, version: 3 } };

function answerLoads(config: unknown = SAVED) {
  mockGet.mockImplementation(async (url: string) => {
    if (url === DEFS_URL) return { data: DEFS };
    if (url === CONFIG_URL) return config;
    throw new Error(`unexpected GET ${url}`);
  });
}

function renderDialog() {
  const onOpenChange = vi.fn();
  renderWithProviders(
    <WorkflowConfigurationDialog open onOpenChange={onOpenChange} workflowId={WF} workflowName="Reindex" />,
  );
  return onOpenChange;
}

const saveButton = () => screen.getByRole('button', { name: i18n.t('settings:workflowConfig.saveButton') });

describe('WorkflowConfigurationDialog save', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    answerLoads();
  });

  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('sends the version it read and closes with a success toast', async () => {
    mockPut.mockResolvedValue({ data: { workflow_id: WF, configuration: {} } });
    const onOpenChange = renderDialog();
    expect(await screen.findByDisplayValue('0 0 1 * * ?')).toBeInTheDocument();

    fireEvent.click(saveButton());

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(mockPut).toHaveBeenCalledWith(CONFIG_URL, {
      configuration: { schedule_cron: '0 0 1 * * ?' }, version: 3,
    });
    expect(mockToast).toHaveBeenCalledWith({
      title: i18n.t('common:status.success'),
      description: i18n.t('settings:workflowConfig.saveSuccess'),
    });
  });

  it.each([
    ['jobs_config_stale', 409],
    ['jobs_config_push_failed', 502],
    ['jobs_schedule_cron_invalid', 400],
    ['jobs_schedule_cron_too_frequent', 400],
    ['jobs_run_as_unavailable', 503],
  ])('a refused save (%s, %i) shows the coded message and stays open', async (code, status) => {
    mockPut.mockResolvedValue({ data: {}, error: 'server text', errorCode: code, status });
    const onOpenChange = renderDialog();
    await screen.findByDisplayValue('0 0 1 * * ?');

    fireEvent.click(saveButton());

    await waitFor(() => expect(mockToast).toHaveBeenCalled());
    expect(mockToast).toHaveBeenCalledWith({
      title: i18n.t('common:status.error'),
      description: i18n.t(`settings:workflowConfig.errorCodes.${code}`),
      variant: 'destructive',
    });
    expect(i18n.t(`settings:workflowConfig.errorCodes.${code}`)).not.toContain('errorCodes');
    expect(mockToast).not.toHaveBeenCalledWith(expect.objectContaining({
      description: i18n.t('settings:workflowConfig.saveSuccess'),
    }));
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(saveButton()).toBeEnabled(); // the edits stay, the admin can retry
  });

  it('shows the coded message in the UI language', async () => {
    await i18n.changeLanguage('de');
    mockPut.mockResolvedValue({ data: {}, error: 'server text', errorCode: 'jobs_config_stale', status: 409 });
    renderDialog();
    await screen.findByDisplayValue('0 0 1 * * ?');

    fireEvent.click(saveButton());

    await waitFor(() => expect(mockToast).toHaveBeenCalled());
    const description = mockToast.mock.calls[0][0].description;
    expect(description).toBe(i18n.t('settings:workflowConfig.errorCodes.jobs_config_stale', { lng: 'de' }));
    expect(description).not.toBe(i18n.t('settings:workflowConfig.errorCodes.jobs_config_stale', { lng: 'en' }));
  });

  it('an uncoded error shows the server text', async () => {
    mockPut.mockResolvedValue({ data: {}, error: 'Invalid workflow configuration', status: 400 });
    const onOpenChange = renderDialog();
    await screen.findByDisplayValue('0 0 1 * * ?');

    fireEvent.click(saveButton());

    await waitFor(() => expect(mockToast).toHaveBeenCalledWith({
      title: i18n.t('common:status.error'),
      description: 'Invalid workflow configuration',
      variant: 'destructive',
    }));
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it('a failed load of the saved configuration disables Save', async () => {
    answerLoads({ data: {}, error: 'boom', status: 500 });
    renderDialog();

    await waitFor(() => expect(mockToast).toHaveBeenCalledWith({
      title: i18n.t('common:status.error'),
      description: 'boom',
      variant: 'destructive',
    }));
    expect(saveButton()).toBeDisabled();
    expect(mockPut).not.toHaveBeenCalled();
  });
});
