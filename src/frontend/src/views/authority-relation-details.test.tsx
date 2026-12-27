/**
 * Authority Resolution details: the immutable notice for active and earlier
 * versions, the stale affirmation badge, and coded status-change errors.
 */
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { Routes, Route } from 'react-router-dom';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import i18n from '@/i18n/config';
import { renderWithRouter } from '@/test/utils';
import AuthorityRelationDetails from './authority-relation-details';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockDelete = vi.fn();
const mockToast = vi.fn();

vi.mock('@/hooks/use-api', () => ({
  useApi: () => ({ get: mockGet, post: mockPost, delete: mockDelete }),
}));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: mockToast }) }));
let mockWritable = true;
vi.mock('@/stores/permissions-store', async () => {
  const { FeatureAccessLevel } = await import('@/types/settings');
  return {
    usePermissions: () => ({
      hasPermission: (_feature: string, level: unknown) => mockWritable || level !== FeatureAccessLevel.READ_WRITE,
      isLoading: false,
    }),
  };
});
vi.mock('@/stores/user-store', () => ({
  useUserStore: () => ({ userInfo: { email: 'reader@example.com', groups: [] }, fetchUserInfo: vi.fn() }),
}));
vi.mock('@/components/comments', () => ({ CommentSidebar: () => null }));
vi.mock('@/components/common/ownership-panel', () => ({ OwnershipPanel: () => null }));
vi.mock('@/components/metadata/entity-metadata-panel', () => ({ default: () => null }));
vi.mock('@/components/common/maturity-inline', () => ({ MaturityInline: () => null }));
vi.mock('@/components/common/version-navigator', () => ({ default: () => null }));
vi.mock('@/components/authority-resolution/ar-concept-links', () => ({ default: () => null }));
vi.mock('@/components/authority-resolution/authority-relation-review', () => ({ default: () => null }));
vi.mock('@/components/authority-resolution/request-authority-action-dialog', () => ({ default: () => null }));
vi.mock('@/components/authority-resolution/create-authority-relation-dialog', () => ({ default: () => null }));

const RELATION_ID = 'ar-1';

const relation = {
  id: RELATION_ID,
  name: 'Discount approval',
  status: 'draft',
  version: '1.0.0',
  editable: false,
  dna_max_threshold: 0.3,
  dna_magnitude: 0.2,
  dna_direction: 'actual-exceeds-documented',
  dna_current: false,
  fully_affirmed: false,
  affirmations: [
    {
      id: 'aff-1', role: 'Owner', principal: 'alice@example.com', principal_type: 'user',
      required: true, affirmed: true, stale: true, is_approver: true, is_reviewer: false, sort_order: 0,
    },
  ],
  criteria: [],
  prerequisites: [],
  resource_refs: [],
  domains: [],
  tags: [],
  evidence_slice: null,
};

const tr = (key: string) => i18n.t(`authority-resolution:${key}`);

function renderDetails() {
  return renderWithRouter(
    <Routes>
      <Route path="/authority-resolution/:relationId" element={<AuthorityRelationDetails />} />
    </Routes>,
    { route: `/authority-resolution/${RELATION_ID}` },
  );
}

describe('AuthorityRelationDetails', () => {
  const serveRelation = (value: unknown) => {
    mockGet.mockImplementation(async (url: string) => {
      if (url.endsWith(`/relations/${RELATION_ID}`)) return { data: value };
      if (url.includes('review-tracking')) return { data: { relation_id: RELATION_ID, reviews: [], workflows: [] } };
      return { data: [] };
    });
  };

  beforeEach(() => {
    mockWritable = true;
    serveRelation(relation);
    mockPost.mockResolvedValue({ data: {} });
  });

  afterEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage('en');
  });

  it('shows the immutable notice and the New Version action for a non-editable AR', async () => {
    renderDetails();

    expect(await screen.findByText(tr('editor.immutableNotice'))).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: tr('details.buttonNewVersion') }).length).toBeGreaterThan(0);
  });

  it('shows where a copied check came from, read-only', async () => {
    serveRelation({
      ...relation,
      editable: true,
      criteria: [{
        id: 'c1', name: 'Cap', rule: 'ASSERT obj.value <= 1', failure_message: null,
        direction: 'neutral', weight: 1, dimension: 'people', order: 0, enabled: true,
        copied_from: { kind: 'compliance', label: 'Discount cap' },
      }],
    });
    renderDetails();

    expect(await screen.findByText(tr('criteria.provenance.copiedFromCompliance').replace('{{label}}', 'Discount cap'))).toBeInTheDocument();
  });

  it('shows an editable AR without the notice', async () => {
    serveRelation({ ...relation, editable: true });
    renderDetails();

    await screen.findByText('Discount approval');
    expect(screen.queryByText(tr('editor.immutableNotice'))).toBeNull();
  });

  it('marks a stale affirmation as affirmed on an earlier draft and asks for a fresh affirm', async () => {
    renderDetails();

    expect(await screen.findByText(tr('details.affirmedEarlierDraft'))).toBeInTheDocument();
    expect(screen.queryByText(tr('details.affirmed'))).toBeNull();
    expect(screen.getByRole('button', { name: tr('details.buttonAffirm') })).toBeInTheDocument();
  });

  it('shows the DNA value measured on an earlier draft with a recompute hint', async () => {
    renderDetails();

    expect(await screen.findByText(tr('details.dnaStale'))).toBeInTheDocument();
  });

  it('shows the evidence slice and the effective ADM schema', async () => {
    serveRelation({
      ...relation,
      editable: true,
      evidence_slice: { action_codes: ['approve', 'escalate'], object_refs: [], domain_scope: true, window_days: 90, sample_size: 500 },
      adm_schema: 'demo.arf_adm',
      adm_schema_override: null,
    });
    renderDetails();

    expect(await screen.findByText('demo.arf_adm')).toBeInTheDocument();
    expect(screen.getByText('escalate')).toBeInTheDocument();
    expect(screen.getByText(tr('details.evidenceAllObjects'))).toBeInTheDocument();
  });

  it('says which functions an approver is missing for level four', async () => {
    serveRelation({
      ...relation,
      editable: true,
      missing_affirmation_functions: ['technical', 'governance'],
    });
    renderDetails();

    expect(await screen.findByText(i18n.t('authority-resolution:details.missingFunctions', {
      functions: `${tr('details.functionNames.technical')}, ${tr('details.functionNames.governance')}`,
    }))).toBeInTheDocument();
  });

  it('marks a run measured before ADM evidence as a legacy magnitude-only result', async () => {
    serveRelation({ ...relation, editable: true, dna_dimensions: { people: 0.15, policy: 0.2 } });
    renderDetails();

    expect(await screen.findByText(tr('dna.legacyNote'))).toBeInTheDocument();
  });

  it('shows the sample by observation status, what was left out and the structural score for a DNA run', async () => {
    mockGet.mockImplementation(async (url: string) => {
      if (url.endsWith(`/relations/${RELATION_ID}`)) return { data: { ...relation, editable: true } };
      if (url.includes('dna-runs')) return { data: [{
        id: 'run-1', status: 'succeeded', magnitude: 0.2, direction: 'positive', sampled_count: 4, divergent_count: 1,
        instruments: ['decision_log'],
        disclosure: {
          sampled: 4,
          observation_status: { REPORTED: 2, CORROBORATED: 1, DISPUTED: 1, UNRECORDED: 0 },
          excluded: { not_contributing: 7, out_of_scope: 0 },
          skipped_by_checks: { missing_operand: 1, unknown_actor_rows: 1, fact_gap_rows: 0 },
        },
        structural: { score: 0.4, missing: ['object', 'evidence_slice'], items: [] },
      }] };
      if (url.includes('review-tracking')) return { data: { relation_id: RELATION_ID, reviews: [], workflows: [] } };
      return { data: [] };
    });
    renderDetails();

    expect(await screen.findByText(i18n.t('authority-resolution:details.dnaDisclosure.sample',
      { statuses: 'REPORTED 2, CORROBORATED 1, DISPUTED 1, UNRECORDED 0' }))).toBeInTheDocument();
    expect(await screen.findByText(i18n.t('authority-resolution:details.dnaDisclosure.excluded',
      { notContributing: 7, outOfScope: 0 }))).toBeInTheDocument();
    expect(await screen.findByText(i18n.t('authority-resolution:details.dnaDisclosure.skipped',
      { missingOperand: 1, unknownActor: 1, factGaps: 0 }))).toBeInTheDocument();
    expect(await screen.findByText(i18n.t('authority-resolution:details.dnaStructural',
      { score: '0.40', missing: 'a governed object, an evidence slice' }))).toBeInTheDocument();
  });

  it('maps a coded status conflict on activate to the translated reason', async () => {
    mockPost.mockResolvedValue({
      data: {}, error: 'Affirmations are stale', errorCode: 'authority_status_conflict',
      errorParams: { reason: 'affirmations_stale' }, status: 409,
    });
    renderDetails();

    fireEvent.click(await screen.findByRole('button', { name: tr('details.buttonActivate') }));

    await waitFor(() => expect(mockToast).toHaveBeenCalled());
    expect(mockToast).toHaveBeenCalledWith(expect.objectContaining({
      description: tr('errors.statusConflict.affirmations_stale'),
      variant: 'destructive',
    }));
  });

  it('lets a read-only user open Test, with the signer locked to themselves (#1780)', async () => {
    mockWritable = false;
    renderDetails();
    const test = await screen.findByRole('button', { name: tr('details.buttonTest') });
    expect(screen.queryByRole('button', { name: tr('common:actions.edit') })).toBeNull();
    fireEvent.click(test);
    const signer = await screen.findByDisplayValue('reader@example.com');
    expect((signer as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByText(tr('details.testSignerLockedNote'))).toBeTruthy();
  });

  it('keeps the signer editable for a Read-write user', async () => {
    renderDetails();
    fireEvent.click(await screen.findByRole('button', { name: tr('details.buttonTest') }));
    const signer = await screen.findByPlaceholderText('rsm-east@example.com');
    expect((signer as HTMLInputElement).disabled).toBe(false);
  });

  it('labels a REST-recorded decision with its translated source, not the raw key', async () => {
    mockGet.mockImplementation(async (url: string) => {
      if (url.endsWith(`/relations/${RELATION_ID}`)) return { data: relation };
      if (url.endsWith('/decisions')) return { data: [{
        id: 'dec-1', source: 'rest', verdict: 'approved', actor_identity: 'alice@example.com',
        action: 'approve', object_id: 'po-1', reason: null, created_at: null,
      }] };
      if (url.includes('review-tracking')) return { data: { relation_id: RELATION_ID, reviews: [], workflows: [] } };
      return { data: [] };
    });
    renderDetails();

    expect(await screen.findByText(tr('decisionSource.rest'))).toBeInTheDocument();
    expect(tr('decisionSource.rest')).toBe('REST');
    expect(screen.queryByText('rest')).toBeNull();
  });
});
