/**
 * Submitting a Generation Run for review: when nobody but the requester could review
 * it (``metadata_generation_no_reviewer``), the dialog says so in the user's language.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SubmitReviewDialog from './submit-review-dialog';

const api = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('@/hooks/use-api', () => ({ useApi: () => api }));
vi.mock('@/components/common/principal-picker', () => ({ PrincipalPicker: () => null }));

const renderDialog = (onSubmitted = vi.fn()) =>
  render(
    <SubmitReviewDialog runId="run-1" count={3} isOpen onOpenChange={vi.fn()} onSubmitted={onSubmitted} />,
  );

describe('SubmitReviewDialog', () => {
  beforeEach(() => api.post.mockReset());

  it('submits without a reviewer: the server picks one', async () => {
    const onSubmitted = vi.fn();
    api.post.mockResolvedValue({
      data: { run_id: 'run-1', review_request_id: 'rev-1', reviewer_email: 'dora@example.com', suggestion_count: 3 },
    });
    renderDialog(onSubmitted);

    await userEvent.click(screen.getByRole('button', { name: 'Submit' }));

    expect(api.post).toHaveBeenCalledWith('/api/metadata-generation/runs/run-1/review', {
      reviewer_email: null, notes: null,
    });
    expect(onSubmitted).toHaveBeenCalled();
  });

  it('shows the translated message when nobody else could review the run', async () => {
    api.post.mockResolvedValue({
      data: {}, error: 'server text', errorCode: 'metadata_generation_no_reviewer', status: 409,
    });
    renderDialog();

    await userEvent.click(screen.getByRole('button', { name: 'Submit' }));

    expect(
      await screen.findByText(/No domain owner, Data Steward or admin other than you was found/),
    ).toBeInTheDocument();
    expect(screen.queryByText('server text')).not.toBeInTheDocument();
  });

  it('shows the server message for any other refusal', async () => {
    api.post.mockResolvedValue({ data: {}, error: "You can't review your own Generation Run", status: 409 });
    renderDialog();

    await userEvent.click(screen.getByRole('button', { name: 'Submit' }));

    expect(await screen.findByText("You can't review your own Generation Run")).toBeInTheDocument();
  });
});
