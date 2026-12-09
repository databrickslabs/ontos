/**
 * Requestable workflows in the Request dialogs: the list is loaded for the
 * entity type while the dialog is open, and Run starts the workflow on the
 * entity and reports how the run ended.
 */
import { renderHook, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderWithProviders } from '@/test/utils';
import {
  RequestableWorkflowRunButton,
  useRequestableWorkflows,
  workflowIdOfRequestValue,
} from './requestable-workflows';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockToast = vi.fn();
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: mockGet, post: mockPost }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mockToast }) }));

const EXPORT = { id: 'wf-1', name: 'Export to Collibra', description: 'Uploads the contract' };

describe('requestable workflows', () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockPost.mockReset();
    mockToast.mockReset();
  });

  it('loads the workflows for the entity type only while open', async () => {
    mockGet.mockResolvedValue({ data: [EXPORT] });
    const { result, rerender } = renderHook(({ open }) => useRequestableWorkflows('data_product', open), {
      initialProps: { open: false },
    });
    expect(mockGet).not.toHaveBeenCalled();

    rerender({ open: true });

    await waitFor(() => expect(result.current).toEqual([EXPORT]));
    expect(mockGet).toHaveBeenCalledWith('/api/workflows/requestable?entity_type=data_product');
  });

  it('tells workflow items from request types', () => {
    expect(workflowIdOfRequestValue('workflow:wf-1')).toBe('wf-1');
    expect(workflowIdOfRequestValue('review')).toBeNull();
  });

  it('runs the workflow on the entity and closes on success', async () => {
    mockPost.mockResolvedValue({ data: { id: 'ex-1', status: 'succeeded' } });
    const onDone = vi.fn();
    renderWithProviders(
      <RequestableWorkflowRunButton workflow={EXPORT} entityType="data_contract" entityId="c-1" onDone={onDone} />,
    );

    fireEvent.click(screen.getByRole('button'));

    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(mockPost).toHaveBeenCalledWith('/api/workflows/wf-1/request?entity_type=data_contract&entity_id=c-1', {});
  });

  it('stays open and says so when the run fails', async () => {
    mockPost.mockResolvedValue({ data: { id: 'ex-1', status: 'failed' } });
    const onDone = vi.fn();
    renderWithProviders(
      <RequestableWorkflowRunButton workflow={EXPORT} entityType="data_product" entityId="p-1" onDone={onDone} />,
    );

    fireEvent.click(screen.getByRole('button'));

    await waitFor(() => expect(mockToast).toHaveBeenCalledWith(expect.objectContaining({ variant: 'destructive' })));
    expect(onDone).not.toHaveBeenCalled();
  });
});
