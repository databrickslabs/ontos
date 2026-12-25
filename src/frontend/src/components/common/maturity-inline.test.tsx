import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { MaturityInline } from './maturity-inline';

vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: vi.fn() }) }));

const report = {
  entity_type: 'AuthorityRelation',
  entity_id: 'ar-1',
  achieved_level_name: 'Defined',
  achieved_level_order: 2,
  total_levels: 4,
  levels: [],
  gates_passed: 1,
  gates_total: 2,
};

describe('MaturityInline re-evaluate action', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => report })));
  });

  it('hides the re-evaluate button when canEvaluate is false (Read-only callers)', async () => {
    render(<MaturityInline entityType="AuthorityRelation" entityId="ar-1" compact canEvaluate={false} />);
    await waitFor(() => expect(screen.getByText('Defined')).toBeTruthy());
    expect(document.querySelector('button[title]')).toBeNull();
  });

  it('shows the re-evaluate button by default', async () => {
    render(<MaturityInline entityType="AuthorityRelation" entityId="ar-1" compact />);
    await waitFor(() => expect(screen.getByText('Defined')).toBeTruthy());
    expect(document.querySelector('button[title]')).not.toBeNull();
  });
});
