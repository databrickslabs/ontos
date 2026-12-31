"""search_metric_views and get_metric_view: matching, usage metadata, read rule, scope (#2107)."""
import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common.features import FeatureAccessLevel
from src.common.metric_views import is_time_dimension, parse_metric_view_definition
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.metric_view_context import MetricViewContextDb
from src.tools.base import ToolCaller, ToolContext, check_tool_permission
from src.tools.caller import mcp_api_key_caller, scope_allows, scope_read_levels
from src.tools.metric_views import GetMetricViewTool, SearchMetricViewsTool
from src.tools.registry import create_default_registry

SPEC = """\
version: 1.1
source: main.sales.orders
dimensions:
  - name: Order Month
    expr: DATE_TRUNC('MONTH', order_date)
  - name: Internal Segment
    expr: seg
    synonyms: [cohort]
measures:
  - name: Total Revenue
    expr: SUM(amount)
    display_name: Revenue
    synonyms: [turnover, sales]
    comment: Net revenue
"""
WRITER = ToolCaller(email='w@example.com', auth_path='test',
                    permissions={'assets': FeatureAccessLevel.READ_WRITE})
CONSUMER = ToolCaller(email='c@example.com', auth_path='test',
                      permissions={'assets': FeatureAccessLevel.READ_ONLY})


def _run(coro):
    return asyncio.run(coro)


def _ctx(db, caller, readable=()):
    search_manager = MagicMock()
    search_manager.readable_asset_ids.return_value = {str(i) for i in readable}
    return ToolContext(db=db, settings=MagicMock(), caller=caller, search_manager=search_manager)


def _type(db, name):
    row = db.query(AssetTypeDb).filter_by(name=name).first()
    if row is None:
        row = AssetTypeDb(name=name, category='semantic')
        db.add(row)
        db.flush()
    return row


def _asset(db, name, location, spec=SPEC, type_name='Metric View', description=None):
    row = AssetDb(
        name=name, platform='databricks', location=location, description=description,
        asset_type_id=_type(db, type_name).id,
        properties={'metric_view': {'spec': parse_metric_view_definition(spec),
                                    'stored_at': '2026-12-01T00:00:00+00:00'}} if spec else None,
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def view(db_session):
    return _asset(db_session, 'orders_mv', 'main.sales.orders_mv')


@pytest.fixture
def context(db_session, view):
    db_session.add_all([
        MetricViewContextDb(asset_id=view.id, field_name='Total Revenue',
                            desired_direction='higher_is_better', default_aggregation='sum'),
        MetricViewContextDb(asset_id=view.id, field_name='Internal Segment', hidden=True),
        MetricViewContextDb(asset_id=view.id, field_name='Old Measure', instructions='gone'),
        MetricViewContextDb(asset_id=view.id, field_name='', instructions='Exclude tests.',
                            examples=[{'question': 'Revenue by month?'}]),
    ])
    db_session.flush()


class TestSearch:
    def test_finds_a_view_by_a_field_synonym(self, db_session, view):
        result = _run(SearchMetricViewsTool().execute(_ctx(db_session, WRITER), query='turnover'))

        assert result.success
        [row] = result.data['metric_views']
        assert row['id'] == str(view.id) and row['matched_fields'] == ['Total Revenue']

    def test_matches_name_comment_and_lists_all_for_a_star(self, db_session, view):
        _asset(db_session, 'plain', 'main.sales.plain', spec=None)
        tool, ctx = SearchMetricViewsTool(), _ctx(db_session, WRITER)

        assert _run(tool.execute(ctx, query='net'))\
            .data['metric_views'][0]['name'] == 'orders_mv'
        assert _run(tool.execute(ctx, query='*')).data['total_found'] == 2

    def test_a_hidden_field_is_not_matched(self, db_session, view, context):
        result = _run(SearchMetricViewsTool().execute(_ctx(db_session, WRITER), query='cohort'))

        assert result.data['metric_views'] == []

    def test_other_asset_types_are_not_listed(self, db_session, view):
        _asset(db_session, 'orders_tbl', 'main.sales.orders_tbl', type_name='Table')

        result = _run(SearchMetricViewsTool().execute(_ctx(db_session, WRITER), query='orders'))

        assert [r['name'] for r in result.data['metric_views']] == ['orders_mv']

    def test_paginates_and_projects_fields(self, db_session, view):
        for i in range(3):
            _asset(db_session, f'extra_{i}', f'main.sales.extra_{i}')

        result = _run(SearchMetricViewsTool().execute(
            _ctx(db_session, WRITER), query='*', limit=2, offset=2, fields=['name']))

        assert result.data['total_found'] == 4 and result.data['returned'] == 2
        assert result.data['has_more'] is False
        assert all(set(r) == {'id', 'name'} for r in result.data['metric_views'])

    def test_an_unknown_field_is_refused_with_a_code(self, db_session):
        result = _run(SearchMetricViewsTool().execute(
            _ctx(db_session, WRITER), query='x', fields=['nope']))

        assert not result.success and result.error_code == 'invalid_arguments'

    def test_a_caller_reads_only_the_assets_the_read_rule_allows(self, db_session, view):
        other = _asset(db_session, 'other_mv', 'main.sales.other_mv')

        result = _run(SearchMetricViewsTool().execute(
            _ctx(db_session, CONSUMER, readable=[other.id]), query='*'))

        assert [r['name'] for r in result.data['metric_views']] == ['other_mv']

    def test_reports_whether_metadata_is_set(self, db_session, view, context):
        [row] = _run(SearchMetricViewsTool().execute(
            _ctx(db_session, WRITER), query='orders')).data['metric_views']

        assert row['has_usage_metadata'] and row['has_ai_context']


    def test_a_field_that_left_the_definition_does_not_count(self, db_session, view):
        db_session.add_all([
            MetricViewContextDb(asset_id=view.id, field_name='Old Measure', hidden=True,
                                instructions='gone'),
        ])
        db_session.flush()

        [row] = _run(SearchMetricViewsTool().execute(
            _ctx(db_session, WRITER), query='orders')).data['metric_views']

        assert not row['has_usage_metadata'] and not row['has_ai_context']


class TestGet:
    def test_returns_the_definition_with_usage_and_ai_context(self, db_session, view, context):
        result = _run(GetMetricViewTool().execute(_ctx(db_session, WRITER), id=str(view.id)))

        assert result.success, result.error
        data = result.data
        assert data['ai_context']['instructions'] == 'Exclude tests.'
        measure = data['definition']['measures'][0]
        assert measure['display_name'] == 'Revenue' and measure['synonyms'] == ['turnover', 'sales']
        assert measure['usage']['desired_direction'] == 'higher_is_better'
        assert measure['usage']['default_aggregation'] == 'sum'
        assert data['orphaned_fields'] == ['Old Measure']
        assert data['definition_stored_at'] == '2026-12-01T00:00:00+00:00'

    def test_leaves_hidden_fields_out_unless_asked(self, db_session, view, context):
        tool, ctx = GetMetricViewTool(), _ctx(db_session, WRITER)

        default = _run(tool.execute(ctx, fqn='MAIN.sales.orders_mv')).data
        asked = _run(tool.execute(ctx, id=str(view.id), include_hidden=True)).data

        names = lambda d: [f['name'] for f in d['definition']['dimensions']]  # noqa: E731
        assert names(default) == ['Order Month'] and default['hidden_fields_omitted'] == 1
        assert names(asked) == ['Order Month', 'Internal Segment']

    def test_a_view_without_a_stored_definition_has_none(self, db_session):
        bare = _asset(db_session, 'bare', 'main.sales.bare', spec=None)

        data = _run(GetMetricViewTool().execute(_ctx(db_session, WRITER), id=str(bare.id))).data

        assert data['definition'] is None

    @pytest.mark.parametrize('ref', [
        {'id': str(uuid.uuid4())}, {'id': 'not-a-uuid'}, {'fqn': 'main.sales.nope'},
    ])
    def test_a_missing_view_is_not_found(self, db_session, view, ref):
        result = _run(GetMetricViewTool().execute(_ctx(db_session, WRITER), **ref))

        assert not result.success and result.error_code == 'metric_view_not_found'

    def test_an_unreadable_view_is_answered_like_a_missing_one(self, db_session, view):
        missing = _run(GetMetricViewTool().execute(
            _ctx(db_session, CONSUMER), id=str(uuid.uuid4())))
        hidden = _run(GetMetricViewTool().execute(_ctx(db_session, CONSUMER), id=str(view.id)))

        assert (hidden.error_code, hidden.success) == (missing.error_code, missing.success)
        assert hidden.error == f"Metric view '{view.id}' not found"
        assert hidden.denied_reason == 'not_readable'
        assert 'orders_mv' not in str(hidden.to_dict())

    def test_a_readable_view_is_returned_to_a_consumer(self, db_session, view):
        result = _run(GetMetricViewTool().execute(
            _ctx(db_session, CONSUMER, readable=[view.id]), id=str(view.id)))

        assert result.success

    def test_an_asset_that_is_not_a_metric_view_is_not_found(self, db_session):
        table = _asset(db_session, 't', 'main.sales.t', type_name='Table')

        result = _run(GetMetricViewTool().execute(_ctx(db_session, WRITER), id=str(table.id)))

        assert result.error_code == 'metric_view_not_found'

    def test_needs_an_id_or_a_name(self, db_session):
        result = _run(GetMetricViewTool().execute(_ctx(db_session, WRITER)))

        assert result.error_code == 'invalid_arguments'


class TestRegistration:
    def test_both_tools_are_registered_with_a_read_scope(self):
        registry = create_default_registry()
        for name in ('search_metric_views', 'get_metric_view'):
            tool = registry.get(name)
            assert tool is not None and tool.required_scope == 'assets:read'
            assert check_tool_permission(tool, MagicMock(caller=None)) is None

    def test_a_token_without_the_scope_does_not_get_them(self):
        search, get = SearchMetricViewsTool(), GetMetricViewTool()

        assert not scope_allows(get.required_scope, get.alternative_scopes, ['data-products:read'])
        assert scope_allows(get.required_scope, get.alternative_scopes, ['assets:read'])
        assert scope_allows(search.required_scope, search.alternative_scopes, ['search:read'])


class TestAssetsScope:
    def test_the_assets_scope_gives_read_only_on_assets(self):
        assert scope_read_levels(['assets:read'])['assets'] == FeatureAccessLevel.READ_ONLY

    def test_an_assets_read_key_reads_the_views_the_read_rule_allows(self, db_session, view):
        key = mcp_api_key_caller(SimpleNamespace(scopes=['assets:read']))

        found = _run(GetMetricViewTool().execute(_ctx(db_session, key, readable=[view.id]),
                                                 id=str(view.id)))
        hidden = _run(GetMetricViewTool().execute(_ctx(db_session, key), id=str(view.id)))

        assert found.success is True and found.data['fqn'] == 'main.sales.orders_mv'
        assert hidden.success is False

    def test_a_token_dialog_scope_names_it(self):
        text = (Path(__file__).resolve().parents[4] / 'frontend/src/types/mcp-token.ts').read_text()
        assert "value: 'assets:read'" in text


@pytest.mark.parametrize('expr, expected', [
    ("DATE_TRUNC('MONTH', order_date)", True), ('order_date', True), ('o.created_at', True),
    ('CAST(x AS DATE)', True), ('region', False), ('SUM(amount)', False), ('updated', False),
    ('TRUNC(amount, 2)', False), ('SUM(x) AS date', False), ('x::date', True),
    ('CAST(created AS TIMESTAMP)', True),
])
def test_time_dimension_heuristic(expr, expected):
    assert is_time_dimension({'name': 'x', 'expr': expr}) is expected
