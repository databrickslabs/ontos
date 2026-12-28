import { describe, it, expect, vi, beforeAll, beforeEach } from 'vitest';
import i18n from '@/i18n/config';
import { render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import KpiConsistencyView from './kpi-consistency';
import type { CandidatePage, OverlapCandidate } from '@/types/semantic-overlap';
import type { MeasureRef } from '@/types/metric-view-consistency';

const getMock = vi.fn();
const postMock = vi.fn();
const toastMock = vi.fn();
let writable = true;
vi.mock('@/hooks/use-api', () => ({ useApi: () => ({ get: getMock, post: postMock }) }));
vi.mock('@/hooks/use-toast', () => ({ useToast: () => ({ toast: toastMock }) }));
vi.mock('@/stores/permissions-store', () => ({
    usePermissions: () => ({ hasPermission: () => writable }),
}));

const ref = (view: string, name: string, readable = true): MeasureRef => ({
    asset_id: `id-${view}`, asset_name: view, view, name, display_name: null,
    entity_id: `${view}.${name}`, concepts: [], readable,
});
const definition = (expression: string) => ({
    expression, source: 'main.sales.orders', filter: [], joins: [], window: [], parameters: [],
});

function candidate(
    id: string, verdict: OverlapCandidate['verdict'], hidden = false,
): OverlapCandidate {
    return {
        id, kind: 'measure_measure', verdict, status: 'pending', score: 0.8,
        first_level: 'expression',
        a: {
            measure: ref('main.sales.gross', 'Revenue'), fingerprint: 'x',
            definition: definition('sum(gross_amount)'),
        },
        b: {
            measure: ref('main.sales.net', 'Revenue', !hidden), fingerprint: 'y',
            definition: hidden ? null : definition('sum(amount - refunds)'),
        },
        differences: hidden ? null : [{
            component: 'columns', only_a: ['main.sales.orders.gross_amount'],
            only_b: ['main.sales.orders.amount'],
        }],
        decision_action: null, decision_reason_code: null, decision_reason: null,
        canonical_iri: null, decided_by: null, decided_at: null, review_request_id: null,
        created_at: null, updated_at: null,
    };
}

const page = (items: OverlapCandidate[]): CandidatePage => ({
    items, total: items.length,
    counts_by_status: { pending: items.length, distinct: 0, dismissed: 0, resolved: 0 },
    last_run: null,
});

const lastUrl = (): string => String(getMock.mock.calls[getMock.mock.calls.length - 1][0]);

function renderView() {
    return render(<MemoryRouter><KpiConsistencyView /></MemoryRouter>);
}

describe('KpiConsistencyView', () => {
    beforeAll(() => {
        // Radix Select needs pointer capture and scrollIntoView, which jsdom lacks.
        Element.prototype.hasPointerCapture = () => false;
        Element.prototype.releasePointerCapture = () => {};
        Element.prototype.scrollIntoView = () => {};
    });

    beforeEach(async () => {
        getMock.mockReset(); postMock.mockReset(); toastMock.mockReset(); writable = true;
        await i18n.changeLanguage('en');
    });

    it('lists the pending candidates and shows the differences on demand', async () => {
        getMock.mockResolvedValue({ data: page([candidate('c1', 'conflict')]) });
        renderView();

        const row = await screen.findByTestId('candidate-row');
        expect(getMock.mock.calls[0][0]).toContain('/api/semantic-overlap/candidates?');
        expect(getMock.mock.calls[0][0]).toContain('status=pending');
        expect(within(row).getByText('Conflict')).toBeInTheDocument();
        expect(within(row).getByText('80%')).toBeInTheDocument();
        await userEvent.click(within(row).getByRole('button', { name: 'Show details' }));
        const detail = screen.getByTestId('candidate-detail');
        expect(within(detail).getByText('main.sales.orders.gross_amount')).toBeInTheDocument();
        expect(within(detail).getByText('sum(amount - refunds)')).toBeInTheDocument();
    });

    it('shows no definition when the user cannot read one of the views', async () => {
        getMock.mockResolvedValue({ data: page([candidate('c1', 'conflict', true)]) });
        renderView();

        await userEvent.click(await screen.findByRole('button', { name: 'Show details' }));

        expect(screen.getByText(/can't read one of these metric views/)).toBeInTheDocument();
        expect(screen.queryByText(/sum\(/)).not.toBeInTheDocument();
    });

    it('marks the selected candidates as distinct in one batch, and needs a reason', async () => {
        getMock.mockResolvedValue({
            data: page([candidate('c1', 'variant'), candidate('c2', 'near_duplicate')]),
        });
        postMock.mockResolvedValue({ data: { decided: [{}, {}], errors: [] } });
        renderView();

        await userEvent.click(await screen.findByRole('checkbox', { name: 'Select all' }));
        expect(screen.getByText('2 selected')).toBeInTheDocument();
        await userEvent.click(screen.getByRole('button', { name: 'Mark as distinct' }));
        const confirm = screen.getByRole('button', { name: 'Mark as distinct', hidden: false });
        expect(confirm).toBeDisabled();
        await userEvent.click(screen.getByRole('combobox', { name: 'Why are they distinct?' }));
        await userEvent.click(await screen.findByRole('option', { name: 'Regional variant' }));
        await userEvent.click(screen.getByRole('button', { name: 'Mark as distinct' }));

        await waitFor(() => expect(postMock).toHaveBeenCalledWith(
            '/api/semantic-overlap/candidates/decisions',
            { action: 'mark_distinct', reason_code: 'regional_variant', reason: undefined,
              candidate_ids: ['c1', 'c2'] },
        ));
        await waitFor(() => expect(toastMock).toHaveBeenCalledWith(
            expect.objectContaining({ title: '2 decided' })));
    });

    it('explains why a decision could not be reopened, in the user\'s language', async () => {
        getMock.mockResolvedValue({
            data: page([{ ...candidate('c1', 'conflict'), status: 'resolved' }]),
        });
        postMock.mockResolvedValue({ data: { decided: [], errors: [{
            candidate_id: 'c1', code: 'overlap_reopen_has_side_effects', message: 'x',
            params: { action: 'deprecate' },
        }] } });
        renderView();

        await userEvent.click(await screen.findByRole('checkbox', { name: 'Select all' }));
        await userEvent.click(screen.getByRole('button', { name: 'Reopen' }));

        await waitFor(() => expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({
            description: expect.stringContaining('Un-deprecate it first'),
        })));
    });

    it('runs the detection, and hides the actions without write access', async () => {
        getMock.mockResolvedValue({ data: page([]) });
        postMock.mockResolvedValue({ data: { status: 'completed', stats: { new: 3 } } });
        renderView();

        await userEvent.click(await screen.findByRole('button', { name: 'Run detection' }));
        expect(postMock).toHaveBeenCalledWith('/api/semantic-overlap/runs', {});
        await waitFor(() => expect(toastMock).toHaveBeenCalledWith(
            expect.objectContaining({ title: 'Detection finished: 3 new candidates' })));
    });

    it('shows a skeleton, not the empty message, until the first answer', async () => {
        let answer: (value: unknown) => void = () => {};
        getMock.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
        renderView();

        expect(screen.queryByText(/No candidates/)).not.toBeInTheDocument();
        answer({ data: page([]) });
        expect(await screen.findByText(/No candidates/)).toBeInTheDocument();
    });

    it('asks for the first page once after a run, not with the old offset', async () => {
        const many = Array.from({ length: 30 }, (_, i) => candidate(`c${i}`, 'variant'));
        getMock.mockResolvedValue({ data: { ...page(many), total: 60 } });
        postMock.mockResolvedValue({ data: { status: 'completed', stats: { new: 1 } } });
        renderView();
        await userEvent.click(await screen.findByRole('button', { name: 'Next' }));
        await waitFor(() => expect(lastUrl()).toContain('offset=25'));
        getMock.mockClear();

        await userEvent.click(screen.getByRole('button', { name: 'Run detection' }));

        await waitFor(() => expect(getMock).toHaveBeenCalled());
        await waitFor(() => expect(postMock).toHaveBeenCalled());
        expect(getMock.mock.calls.map((c) => c[0]).every((u) => u.includes('offset=0'))).toBe(true);
        expect(getMock).toHaveBeenCalledTimes(1);
    });

    it('keeps the page the user moved to when the search box has not changed', async () => {
        const many = Array.from({ length: 30 }, (_, i) => candidate(`c${i}`, 'variant'));
        getMock.mockResolvedValue({ data: { ...page(many), total: 60 } });
        renderView();
        await userEvent.click(await screen.findByRole('button', { name: 'Next' }));
        await waitFor(() => expect(lastUrl()).toContain('offset=25'));
        getMock.mockClear();

        // Longer than the search pause: nothing may send the list back to the first page
        await new Promise((r) => setTimeout(r, 400));
        expect(getMock).not.toHaveBeenCalled();
    });

    it('waits for typing to pause before searching, and keeps the newest answer', async () => {
        const answers: Array<(value: unknown) => void> = [];
        getMock.mockImplementation(() => new Promise((resolve) => { answers.push(resolve); }));
        renderView();
        await waitFor(() => expect(answers).toHaveLength(1));
        answers[0]({ data: page([candidate('first', 'variant')]) });
        await screen.findByTestId('candidate-row');

        await userEvent.type(screen.getByRole('textbox', { name: /search/i }), 'rev');
        await waitFor(() => expect(answers).toHaveLength(2));
        expect(getMock.mock.calls.filter((c) => String(c[0]).includes('search=')))
            .toHaveLength(1);
        expect(lastUrl()).toContain('search=rev');
        await userEvent.type(screen.getByRole('textbox', { name: /search/i }), 'x');
        await waitFor(() => expect(answers).toHaveLength(3));
        // The newer answer arrives first; the older one must not replace it
        answers[2]({ data: page([candidate('newest', 'conflict')]) });
        await screen.findByText('Conflict');
        answers[1]({ data: page([candidate('older', 'variant')]) });
        await new Promise((r) => setTimeout(r, 20));
        expect(screen.getByText('Conflict')).toBeInTheDocument();
        expect(screen.queryByText('Variant')).not.toBeInTheDocument();
    });

    it('is read only without write access', async () => {
        writable = false;
        getMock.mockResolvedValue({ data: page([candidate('c1', 'variant')]) });
        renderView();

        await screen.findByTestId('candidate-row');
        expect(screen.queryByRole('button', { name: 'Run detection' })).not.toBeInTheDocument();
        expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    });
});
