/**
 * A policy can inherit from several parents (an ODRL import or the API sets them). The form edits
 * the first one; the others must be sent back as they were, or their inherited prohibitions drop out.
 */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import AccessEntityFormDialog from './access-entity-form-dialog';

// Stable references: the dialog's effects depend on these hooks' results, so fresh objects per render loop forever.
const api = vi.hoisted(() => ({
  get: vi.fn(async () => ({ data: [] }) as any),
  post: vi.fn(async () => ({ data: {} }) as any),
  put: vi.fn(async (_url: string, _body: Record<string, unknown>) => ({ data: { id: 'p-1' } }) as any),
  toast: vi.fn(),
  fetchUserProjects: vi.fn(),
  teams: [] as unknown[],
  projects: { availableProjects: [] as unknown[], fetchUserProjects: null as unknown },
  collections: { audiences: [] as unknown[], assetCollections: [] as unknown[] },
}));
api.projects.fetchUserProjects = api.fetchUserProjects;

vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: api.get, post: api.post, put: api.put }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: api.toast }) }));
vi.mock('@/hooks/use-teams', () => ({ useTeams: () => ({ teams: api.teams }) }));
vi.mock('@/stores/project-store', () => ({ useProjectContext: () => api.projects }));
vi.mock('@/hooks/use-access-policies', () => ({
  useOdrlProfile: () => null,
  useAccessCollections: () => api.collections,
}));

const PARENT_A = 'urn:ontos:policy:parent-a';
const PARENT_B = 'urn:ontos:policy:parent-b';

function draftWithTwoParents() {
  return {
    id: 'p-1',
    uid: 'urn:ontos:policy:child',
    name: 'Child policy',
    description: null,
    status: 'draft',
    editable: true,
    version: '1.0.0',
    policy_type: 'Set',
    conflict: 'prohibit',
    inherit_from: [PARENT_A, PARENT_B],
    rules: {},
    domains: [],
    tags: [],
  } as any;
}

function renderEdit() {
  render(
    <AccessEntityFormDialog kind="policy" open onOpenChange={() => {}} entity={draftWithTwoParents()} onSaved={() => {}} />,
  );
}

async function savedInheritFrom(): Promise<string[]> {
  await waitFor(() => expect(api.put).toHaveBeenCalled());
  return api.put.mock.calls[0][1].inherit_from as string[];
}

describe('AccessEntityFormDialog: parent policies', () => {
  it('keeps both parents when a policy with two parents is edited and saved', async () => {
    renderEdit();
    fireEvent.change(screen.getByLabelText(/name/i), { target: { value: 'Renamed child' } });
    fireEvent.click(screen.getByRole('button', { name: /save/i }));
    expect(await savedInheritFrom()).toEqual([PARENT_A, PARENT_B]);
  });

  it('changing the first parent keeps the second one', async () => {
    renderEdit();
    const NEW_PARENT = 'urn:ontos:policy:parent-c';
    fireEvent.change(screen.getByLabelText(/inherit/i), { target: { value: NEW_PARENT } });
    fireEvent.click(screen.getByRole('button', { name: /save/i }));
    expect(await savedInheritFrom()).toEqual([NEW_PARENT, PARENT_B]);
  });
});
