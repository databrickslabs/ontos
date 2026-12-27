import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// The real English texts, so a missing key fails the test instead of showing its default.
import english from '@/i18n/locales/en/semantic-models.json';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, defaultValue?: unknown, options?: Record<string, unknown>) => {
      const path = key.replace(/^semantic-models:/, '').split('.');
      let found: unknown = english;
      for (const part of path) found = (found as Record<string, unknown> | undefined)?.[part];
      const fallback = typeof defaultValue === 'string' ? defaultValue : key;
      const text = typeof found === 'string' ? found : fallback;
      const values = (typeof defaultValue === 'object' ? defaultValue : options) as
        Record<string, unknown> | undefined;
      return values ? text.replace(/{{(\w+)}}/g, (_, k) => String(values[k] ?? '')) : text;
    },
    i18n: { language: 'en', changeLanguage: vi.fn() },
  }),
}));

const get = vi.fn();
const post = vi.fn();
const del = vi.fn();
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get, post, delete: del }) }));
const toast = vi.fn();
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

import { ConceptAlignmentPanel } from './concept-alignment-panel';

// While loading, a sample row stands in (ContentSkeleton): wait for the real one.
const loaded = () => screen.findByText('Customer (FIBO)');

const IRI = 'http://mine/Customer';
const TARGET = 'http://fibo/Customer';

const signals = [
  { name: 'label', score: 1, weight: 0.35, informative: true, detail: "'Customer' ~ 'Customer'" },
  {
    name: 'synonym',
    score: null,
    weight: 0.2,
    informative: false,
    detail: '',
    reason_code: 'no_synonyms',
  },
  {
    name: 'parent',
    score: null,
    weight: 0.15,
    informative: false,
    detail: '',
    reason_code: 'no_parents',
  },
  { name: 'definition', score: 0.8, weight: 0.15, informative: true, detail: 'shared words: buys' },
  {
    name: 'embedding',
    score: null,
    weight: 0.15,
    informative: false,
    detail: '',
    reason_code: 'no_embedding',
  },
];

function suggestion(overrides: Record<string, unknown> = {}) {
  return {
    source_iri: IRI,
    target_iri: TARGET,
    target_label: 'Customer (FIBO)',
    target_definition: 'A party that buys goods',
    target_collection: 'FIBO',
    target_origin: 'collection',
    link_type: 'skos:closeMatch',
    score: 0.92,
    evidence_coverage: 0.5,
    rank_score: 0.69,
    low_evidence: false,
    signals,
    demotions: [],
    rationale: '',
    ...overrides,
  };
}

function response(overrides: Record<string, unknown> = {}) {
  return {
    data: {
      concept_iri: IRI,
      concept_label: 'Customer',
      suggestions: [suggestion()],
      accepted: [],
      rejected_count: 0,
      run: {
        embedding_used: false,
        embedding_skipped: 'embeddings_unavailable',
        candidates_considered: 10,
      },
      ...overrides,
    },
    error: null,
  };
}

describe('ConceptAlignmentPanel', () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
    del.mockReset();
    toast.mockReset();
  });

  it('lists a suggestion with its type, score and evidence coverage', async () => {
    get.mockResolvedValue(response());
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    await loaded();
    const row = screen.getByTestId('concept-alignment-suggestion');
    expect(within(row).getByText('Customer (FIBO)')).toBeInTheDocument();
    expect(within(row).getByText(/Score 92%/)).toBeInTheDocument();
    expect(within(row).getByText(/Evidence 50%/)).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith(
      `/api/concept-alignments/concept?iri=${encodeURIComponent(IRI)}`
    );
    expect(screen.getByText(/embeddings are not available/)).toBeInTheDocument();
  });

  it('shows the per-signal evidence and marks the signals that do not apply', async () => {
    get.mockResolvedValue(response());
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    await loaded();
    expect(screen.queryByTestId('concept-alignment-evidence')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /Evidence/ }));
    const evidence = screen.getByTestId('concept-alignment-evidence');
    expect(within(evidence).getByText('100%', { exact: false })).toBeInTheDocument();
    expect(
      within(evidence).getByText('Not informative: neither concept has synonyms')
    ).toBeInTheDocument();
    expect(
      within(evidence).getByText('Not informative: no embedding available')
    ).toBeInTheDocument();
  });

  it('flags a thin-evidence score instead of showing it as strong', async () => {
    get.mockResolvedValue(
      response({
        suggestions: [suggestion({ score: 1, evidence_coverage: 0.35, low_evidence: true })],
      })
    );
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    expect(await screen.findByTestId('concept-alignment-thin')).toHaveTextContent(
      'only 35% of the signals apply'
    );
  });

  it('shows why a same-name pair was demoted', async () => {
    get.mockResolvedValue(
      response({
        suggestions: [
          suggestion({ demotions: [{ code: 'same_name_different_definition', detail: '' }] }),
        ],
      })
    );
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    expect(await screen.findByTestId('concept-alignment-demotion')).toHaveTextContent(
      'Same name, different definition'
    );
  });

  it('labels a bundled ontology target', async () => {
    get.mockResolvedValue(
      response({
        suggestions: [suggestion({ target_origin: 'bundled', target_collection: 'schema-org' })],
      })
    );
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    expect(await screen.findByText('Bundled ontology')).toBeInTheDocument();
  });

  it('accepts with the proposed type and reloads', async () => {
    get.mockResolvedValue(response());
    post.mockResolvedValue({ data: {}, error: null });
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    await loaded();
    await userEvent.click(screen.getByRole('button', { name: 'Accept' }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/api/concept-alignments/accept', {
        source_iri: IRI,
        target_iri: TARGET,
        link_type: 'skos:closeMatch',
      })
    );
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    expect(toast).toHaveBeenCalledWith(expect.objectContaining({ title: 'Alignment saved' }));
  });

  it('rejects the pair', async () => {
    get.mockResolvedValue(response());
    post.mockResolvedValue({ data: {}, error: null });
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    await loaded();
    await userEvent.click(screen.getByRole('button', { name: 'Reject' }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/api/concept-alignments/reject', {
        source_iri: IRI,
        target_iri: TARGET,
      })
    );
  });

  it('translates a coded error from the server', async () => {
    get.mockResolvedValue(response());
    post.mockResolvedValue({ data: {}, error: 'raw english', errorCode: 'already_accepted' });
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    await loaded();
    await userEvent.click(screen.getByRole('button', { name: 'Accept' }));
    await waitFor(() =>
      expect(toast).toHaveBeenCalledWith(
        expect.objectContaining({
          variant: 'destructive',
          description: 'This pair was accepted: remove the link first',
        })
      )
    );
  });

  it('offers no decision buttons without write access', async () => {
    get.mockResolvedValue(response());
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide={false} />);
    await loaded();
    expect(screen.queryByRole('button', { name: 'Accept' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Reject' })).not.toBeInTheDocument();
  });

  it('lists accepted links, takes one back, and resets rejections', async () => {
    get.mockResolvedValue(
      response({
        suggestions: [],
        rejected_count: 2,
        accepted: [
          {
            id: 'a1',
            source_iri: IRI,
            target_iri: TARGET,
            target_label: 'Customer (FIBO)',
            decision: 'accepted',
            link_type: 'skos:exactMatch',
          },
        ],
      })
    );
    del.mockResolvedValue({ data: {}, error: null });
    post.mockResolvedValue({ data: {}, error: null });
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    const accepted = await screen.findByTestId('concept-alignment-accepted');
    expect(within(accepted).getByText('Exact match')).toBeInTheDocument();
    expect(screen.getByTestId('concept-alignment-empty')).toBeInTheDocument();

    await userEvent.click(within(accepted).getByRole('button', { name: 'Remove link' }));
    await waitFor(() =>
      expect(del).toHaveBeenCalledWith(
        '/api/concept-alignments/accepted?' +
          new URLSearchParams({ source_iri: IRI, target_iri: TARGET })
      )
    );

    expect(screen.getByText('2 rejected, not suggested again')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /Reset/ }));
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/api/concept-alignments/reset-rejections', {
        concept_iri: IRI,
      })
    );
  });

  it('reads a link made from the other end as seen from this concept', async () => {
    const OTHER = 'http://fibo/CustomerAccount';
    get.mockResolvedValue(
      response({
        suggestions: [],
        accepted: [
          {
            // made from OTHER: OTHER skos:broadMatch IRI, so IRI is the broader end
            id: 'a2',
            source_iri: OTHER,
            target_iri: IRI,
            target_label: 'CustomerAccount',
            decision: 'accepted',
            link_type: 'skos:broadMatch',
          },
        ],
      })
    );
    const open = vi.fn();
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide onOpenConcept={open} />);
    const accepted = await screen.findByTestId('concept-alignment-accepted');
    expect(within(accepted).getByText('Narrow match')).toBeInTheDocument();
    expect(within(accepted).queryByText('Broad match')).not.toBeInTheDocument();
    await userEvent.click(within(accepted).getByText('CustomerAccount'));
    expect(open).toHaveBeenCalledWith(OTHER);
  });

  it('flags a link whose concept is no longer loaded and still lets it be removed', async () => {
    get.mockResolvedValue(
      response({
        suggestions: [],
        accepted: [
          {
            id: 'a3',
            source_iri: IRI,
            target_iri: TARGET,
            target_label: null,
            concept_missing: true,
            decision: 'accepted',
            link_type: 'skos:closeMatch',
          },
        ],
      })
    );
    del.mockResolvedValue({ data: {}, error: null });
    const open = vi.fn();
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide onOpenConcept={open} />);
    const missing = await screen.findByTestId('concept-alignment-missing');
    expect(missing).toHaveTextContent('Concept no longer loaded');
    await userEvent.click(missing);
    expect(open).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Remove link' })).toBeEnabled();
  });

  it('says so when the suggestions cannot be loaded', async () => {
    get.mockResolvedValue({ data: {}, error: 'boom' });
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide />);
    expect(await screen.findByText('Alignment suggestions are unavailable.')).toBeInTheDocument();
  });

  it('opens the target concept', async () => {
    get.mockResolvedValue(response());
    const open = vi.fn();
    render(<ConceptAlignmentPanel conceptIri={IRI} canDecide onOpenConcept={open} />);
    await userEvent.click(await screen.findByText('Customer (FIBO)'));
    expect(open).toHaveBeenCalledWith(TARGET);
  });
});
