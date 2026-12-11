import { describe, it, expect, vi, beforeEach } from 'vitest';
import i18n from '@/i18n/config';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import AssetMetricViewCard, { mayBeMetricView } from './asset-metric-view-card';

const getMock = vi.fn();
const postMock = vi.fn();
const toastMock = vi.fn();
vi.mock('@/hooks/use-api', () => ({
    useApi: () => ({ get: getMock, post: postMock, delete: vi.fn() }),
}));
vi.mock('@/hooks/use-toast', () => ({
    useToast: () => ({ toast: toastMock }),
}));
vi.mock('@/stores/permissions-store', () => ({
    usePermissions: () => ({ hasPermission: () => false }),
}));

const VIEW = 'main.sales.orders_mv';
const metricView = {
    definition: 'version: 1.1\nsource: main.sales.orders\n',
    metric_view: {
        version: '1.1',
        source: 'main.sales.orders',
        joins: [],
        dimensions: [{ name: 'Order Month', expr: "DATE_TRUNC('MONTH', order_date)" }],
        measures: [{ name: 'Total Revenue', expr: 'SUM(amount)' }],
    },
    links: {
        view_entity_id: VIEW,
        view_links: [],
        fields: [
            { name: 'Order Month', kind: 'dimension', entity_id: `${VIEW}.Order Month`, links: [] },
            {
                name: 'Total Revenue', kind: 'measure', entity_id: `${VIEW}.Total Revenue`,
                links: [{
                    id: 'l1', entity_type: 'uc_column', entity_id: `${VIEW}.Total Revenue`,
                    iri: 'http://example.com/glossary#NetRevenue', label: 'Net Revenue',
                }],
            },
        ],
        removed_fields: [],
    },
};

describe('mayBeMetricView', () => {
    it('asks only for Databricks views and metric views', () => {
        expect(mayBeMetricView({ asset_type_name: 'View', platform: 'databricks' })).toBe(true);
        expect(mayBeMetricView({ asset_type_name: 'Metric View', platform: 'Databricks' }))
            .toBe(true);
        expect(mayBeMetricView({ asset_type_name: 'Table', platform: 'databricks' })).toBe(false);
        expect(mayBeMetricView({ asset_type_name: 'View', platform: 'snowflake' })).toBe(false);
        expect(mayBeMetricView({ asset_type_name: 'View', platform: null })).toBe(false);
    });
});

const MV = 'Metric View';
const getResolved = () => getMock.mock.results.length > 0;

describe('AssetMetricViewCard', () => {
    beforeEach(() => {
        getMock.mockReset();
        postMock.mockReset();
        toastMock.mockReset();
        vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ ok: false })));
    });

    it.each([MV, 'View'])('shows the fields and their concepts on a %s asset', async (type) => {
        getMock.mockResolvedValue({ data: metricView });
        render(<AssetMetricViewCard assetId="a1" assetTypeName={type} />);

        expect(await screen.findByText('Total Revenue')).toBeInTheDocument();
        expect(getMock).toHaveBeenCalledWith('/api/assets/a1/metric-view');
        expect(screen.getByText('Metric view')).toBeInTheDocument();
        expect(screen.getByText('Net Revenue')).toBeInTheDocument();
    });

    it('lists the same and similar definitions of its measures once loaded', async () => {
        const consistency = {
            concept_iri: null, asset_id: 'a1', verdict: null, groups: [], unresolved: [],
            threshold: 0.75,
            measures: [{
                error: null,
                measure: {
                    asset_id: 'a1', asset_name: 'orders_mv', view: VIEW, name: 'Total Revenue',
                    display_name: null, entity_id: `${VIEW}.Total Revenue`, concepts: [],
                    readable: true,
                },
                matches: [{
                    verdict: 'duplicate', first_level: null, score: 1, differences: [],
                    measure: {
                        asset_id: 'a2', asset_name: 'copy_mv', view: 'dev.sales.copy_mv',
                        name: 'Total Revenue', display_name: null,
                        entity_id: 'dev.sales.copy_mv.Total Revenue', concepts: [],
                        readable: true,
                    },
                }],
            }],
        };
        getMock.mockImplementation(async (url: string) => (
            url === '/api/assets/a1/metric-view' ? { data: metricView } : { data: consistency }
        ));
        render(
            <MemoryRouter><AssetMetricViewCard assetId="a1" assetTypeName={MV} /></MemoryRouter>,
        );

        expect(await screen.findByText('Same or similar definitions')).toBeInTheDocument();
        expect(getMock.mock.calls.map(([url]) => url)).toEqual([
            '/api/assets/a1/metric-view', '/api/metric-views/consistency?asset_id=a1',
            '/api/assets/a1/metric-view/change-requests',
        ]);
        expect(screen.getByText('Duplicate')).toBeInTheDocument();
    });

    it('shows the drift and refresh state the route returns', async () => {
        getMock.mockResolvedValue({
            data: {
                ...metricView,
                baseline: { digest: 'abc', recorded_at: '2026-10-30T10:00:00Z' },
                drift: { state: 'drifted', current_digest: 'def' },
                refresh: { status: 'succeeded', schedule: 'EVERY 6 HOURS' },
            },
        });
        render(<AssetMetricViewCard assetId="a1" assetTypeName={MV} />);

        expect(await screen.findByText('Changed since the baseline')).toBeInTheDocument();
        expect(screen.getByText('Succeeded')).toBeInTheDocument();
        expect(screen.getByText('Total Revenue')).toBeInTheDocument();
    });

    it('shows no drift state when the route returns none', async () => {
        getMock.mockResolvedValue({ data: metricView });
        render(<AssetMetricViewCard assetId="a1" assetTypeName={MV} />);

        expect(await screen.findByText('Total Revenue')).toBeInTheDocument();
        expect(screen.queryByTestId('metric-view-status')).toBeNull();
    });

    it.each([MV, 'View'])('renders nothing when a %s asset is not a metric view', async (type) => {
        getMock.mockResolvedValue({
            data: {},
            error: 'This asset is not a Unity Catalog metric view.',
            errorCode: 'metric_view_not_found',
        });
        const { container } = render(<AssetMetricViewCard assetId="a1" assetTypeName={type} />);

        await waitFor(() => expect(getResolved()).toBe(true));
        await waitFor(() => expect(container).toBeEmptyDOMElement());
    });

    it('shows when the snapshot was read from Unity Catalog, without a check for readers',
        async () => {
            getMock.mockResolvedValue({ data: { ...metricView, synced_at: '2026-12-01T10:00:00Z' } });
            render(<AssetMetricViewCard assetId="a1" assetTypeName={MV} />);

            expect(await screen.findByTestId('metric-view-synced-at')).toHaveTextContent(/^As of /);
            expect(screen.queryByText('Check against Unity Catalog')).toBeNull();
        });

    it('checks the definition against Unity Catalog for writers and shows the result',
        async () => {
            getMock.mockResolvedValue({ data: metricView });
            postMock.mockResolvedValue({
                data: { ...metricView, drift: { state: 'drifted', current_digest: 'def' } },
            });
            render(<AssetMetricViewCard assetId="a1" assetTypeName={MV} canCheck />);

            fireEvent.click(await screen.findByText('Check against Unity Catalog'));

            expect(await screen.findByText('Changed since the baseline')).toBeInTheDocument();
            expect(postMock).toHaveBeenCalledWith('/api/assets/a1/metric-view/check', {});
        });

    it('says the sign-in is needed when a check has no user token, keeping the snapshot',
        async () => {
            getMock.mockResolvedValue({ data: metricView });
            postMock.mockResolvedValue({
                data: {}, error: 'no token', errorCode: 'user_token_required',
            });
            render(<AssetMetricViewCard assetId="a1" assetTypeName={MV} canCheck />);

            fireEvent.click(await screen.findByText('Check against Unity Catalog'));

            await waitFor(() => expect(toastMock).toHaveBeenCalledWith(expect.objectContaining({
                description: expect.stringMatching(/read from Unity Catalog with your own access/),
                variant: 'destructive',
            })));
            expect(screen.getByText('Total Revenue')).toBeInTheDocument();
        });

    it('says when the definition of a Metric View asset could not be loaded, translated',
        async () => {
            getMock.mockResolvedValue({ data: {}, error: 'boom', errorCode: 'internal_error' });
            await i18n.changeLanguage('pt');
            try {
                render(<AssetMetricViewCard assetId="a1" assetTypeName={MV} />);

                expect(await screen.findByText(
                    'Não foi possível carregar a definição da metric view.',
                )).toBeInTheDocument();
            } finally {
                await i18n.changeLanguage('en');
            }
        });

    it.each([
        ['user_token_required', "Reading Unity Catalog needs the user's Databricks token."],
        ['user_client_unavailable', 'The user client could not be created.'],
        ['internal_error', 'boom'],
    ])('stays silent on a plain View asset when the answer is %s', async (code, error) => {
        getMock.mockResolvedValue({ data: {}, error, errorCode: code });
        const { container } = render(<AssetMetricViewCard assetId="a1" assetTypeName="View" />);

        expect(container).toBeEmptyDOMElement(); // nothing while loading either
        await waitFor(() => expect(getResolved()).toBe(true));
        await new Promise((r) => setTimeout(r, 0));
        expect(container).toBeEmptyDOMElement();
        expect(screen.queryByText('Metric view')).toBeNull();
    });

    it('shows the loading state on a Metric View asset only', () => {
        getMock.mockReturnValue(new Promise(() => {}));
        render(<AssetMetricViewCard assetId="a1" assetTypeName={MV} />);

        expect(screen.getByLabelText('Loading the metric view')).toBeInTheDocument();
    });

    it('lets writers read a Metric View that has no stored definition yet', async () => {
        getMock.mockResolvedValue({ data: {}, error: 'none', errorCode: 'metric_view_not_found' });
        postMock.mockResolvedValue({ data: metricView });
        render(<AssetMetricViewCard assetId="a1" assetTypeName={MV} canCheck />);

        expect(await screen.findByTestId('metric-view-not-read')).toBeInTheDocument();
        fireEvent.click(screen.getByText('Check against Unity Catalog'));

        expect(await screen.findByText('Total Revenue')).toBeInTheDocument();
    });
});
