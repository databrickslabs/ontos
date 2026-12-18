import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import i18n from '@/i18n/config';
import WorkflowConfigurationDialog from '@/components/settings/workflow-configuration-dialog';

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get, put }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

describe('template policy through the existing workflow string editor', () => {
  it('loads, edits, and saves both exact admin JSON keys as strings with the read version', async () => {
    get.mockImplementation(async (url: string) =>
      url.endsWith('/parameter-definitions')
        ? {
            data: ['knowledge_default_fields', 'knowledge_templates'].map((name) => ({
              name,
              type: 'string',
              default: '{}',
            })),
          }
        : {
            data: {
              version: 4,
              configuration: { knowledge_default_fields: '{}', knowledge_templates: '{}' },
            },
          }
    );
    put.mockResolvedValue({ data: {} });
    const close = vi.fn();
    render(
      <WorkflowConfigurationDialog
        open
        workflowId="knowledge_page_sync"
        workflowName="Knowledge Page Sync"
        onOpenChange={close}
      />
    );
    const defaults = await screen.findByLabelText('knowledge_default_fields');
    const recipes = screen.getByLabelText('knowledge_templates');
    const fields = JSON.stringify({ display_name: { source: 'asset.name' } });
    const templates = JSON.stringify({
      overview: { fields: { description: { source: 'asset.description' } } },
    });
    fireEvent.change(defaults, { target: { value: fields } });
    fireEvent.change(recipes, { target: { value: templates } });
    fireEvent.click(
      screen.getByRole('button', { name: i18n.t('settings:workflowConfig.saveButton') })
    );
    await waitFor(() => expect(close).toHaveBeenCalledWith(false));
    expect(put).toHaveBeenCalledWith('/api/jobs/workflows/knowledge_page_sync/configuration', {
      version: 4,
      configuration: { knowledge_default_fields: fields, knowledge_templates: templates },
    });
  });
});
