/**
 * Accepting or removing an alignment in the Suggested alignments panel adds or
 * removes a SKOS link of this concept: the relations and neighbourhood panels
 * reload their neighbours instead of showing the old links until a reload.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

const get = vi.fn();
vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get, post: vi.fn(), put: vi.fn(), delete: vi.fn() }),
}));
vi.mock('@/stores/permissions-store', async (orig) => {
  const actual = await orig<Record<string, unknown>>();
  return { ...actual, usePermissions: () => ({ hasPermission: () => true }) };
});

// Heavy child panels fetch their own data; they are irrelevant here.
const { Stub } = vi.hoisted(() => ({ Stub: () => null }));
vi.mock('@/components/semantic/concept-relations-panel', () => ({
  default: ({ refreshNonce }: { refreshNonce?: number }) => (
    <div data-testid="relations-nonce">{String(refreshNonce ?? 'none')}</div>
  ),
}));
vi.mock('@/components/semantic/linked-objects-panel', () => ({ default: Stub }));
vi.mock('@/components/semantic/concept-alignment-panel', () => ({
  ConceptAlignmentPanel: ({ onChanged }: { onChanged?: () => void }) => (
    <button type="button" data-testid="alignment-changed" onClick={() => onChanged?.()}>
      changed
    </button>
  ),
}));
vi.mock('@/components/semantic/concept-neighborhood-graph', () => ({ default: Stub }));
vi.mock('@/components/knowledge/concept-editor-dialog', () => ({ ConceptEditorDialog: Stub }));
vi.mock('@/components/common/ownership-panel', () => ({ OwnershipPanel: Stub }));
vi.mock('@/components/metadata/entity-metadata-panel', () => ({ default: Stub }));
vi.mock('@/components/semantic/publish-version-dialog', () => ({ PublishVersionDialog: Stub }));
vi.mock('@/components/semantic/version-history-panel', () => ({ VersionHistoryPanel: Stub }));
vi.mock('@/components/semantic/deprecate-concept-dialog', () => ({ DeprecateConceptDialog: Stub }));
vi.mock('@/components/semantic/turtle-serialization-panel', () => ({
  TurtleSerializationPanel: Stub,
}));
vi.mock('@/components/workflows/approval-wizard-dialog', () => ({ default: Stub }));
vi.mock('@/components/concepts/request-concept-action-dialog', () => ({
  RequestConceptActionDialog: Stub,
}));
vi.mock('@/components/comments', () => ({ CommentSidebar: Stub }));
vi.mock('@/components/semantic/status-progress-bar', () => ({
  StatusProgressBar: ({ status }: { status: string }) => (
    <div data-testid="concept-status">{status}</div>
  ),
}));

import ConceptDetailView from './concept-detail';

const IRI = 'http://example.org/concepts/Customer';
const CONCEPT_URL = `/api/semantic-models/concepts/by-iri?iri=${encodeURIComponent(IRI)}`;

function renderPage() {
  return render(
    <MemoryRouter initialEntries={[`/concepts/${encodeURIComponent(IRI)}`]}>
      <Routes>
        <Route path="/concepts/*" element={<ConceptDetailView />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('ConceptDetailView after an alignment change', () => {
  beforeEach(() => {
    get.mockImplementation(async (url: string) => {
      if (url === CONCEPT_URL) {
        return {
          data: {
            concept: {
              iri: IRI,
              label: 'Customer',
              concept_type: 'concept',
              status: 'draft',
              labels: {},
              comments: {},
              parent_concepts: [],
              child_concepts: [],
            },
          },
        };
      }
      return { data: {} };
    });
  });

  it('reloads the relations panel when an alignment is accepted or removed', async () => {
    renderPage();
    expect(await screen.findByTestId('relations-nonce')).toHaveTextContent('0');
    fireEvent.click(screen.getByTestId('alignment-changed'));
    await waitFor(() => expect(screen.getByTestId('relations-nonce')).toHaveTextContent('1'));
    fireEvent.click(screen.getByTestId('alignment-changed'));
    await waitFor(() => expect(screen.getByTestId('relations-nonce')).toHaveTextContent('2'));
  });
});
