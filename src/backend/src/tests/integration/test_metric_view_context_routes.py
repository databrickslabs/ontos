"""Usage metadata and AI context of metric views: the routes (#2107)."""
import uuid

import pytest

from src.common.metric_views import parse_metric_view_definition
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.audit_log import AuditLogDb
from src.db_models.metric_view_context import MetricViewContextDb
from src.tests.integration.test_metric_view_change_request_workflow import _as

VIEW = 'main.sales.orders_mv'
SPEC = """\
version: 1.1
source: main.sales.orders
dimensions:
  - name: Order Month
    expr: DATE_TRUNC('MONTH', order_date)
  - name: Region
    expr: region
measures:
  - name: Churn Rate
    expr: AVG(churned)
    synonyms: [attrition]
"""
READERS, WRITERS = 'mvc-readers', 'mvc-writers'


def _asset_type(db_session, name):
    row = db_session.query(AssetTypeDb).filter_by(name=name).first()
    if row is None:
        row = AssetTypeDb(name=name, category='semantic')
        db_session.add(row)
        db_session.flush()
    return row


def _make_asset(db_session, spec=SPEC, type_name='Metric View'):
    row = AssetDb(
        name=f'orders_mv_{uuid.uuid4().hex[:6]}', platform='databricks', location=VIEW,
        asset_type_id=_asset_type(db_session, type_name).id,
        properties={'metric_view': {'spec': parse_metric_view_definition(spec)}} if spec else None,
    )
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def asset(db_session):
    return _make_asset(db_session)


def _url(asset, tail='context'):
    return f'/api/assets/{asset.id}/metric-view/{tail}'


def _field(client, asset, name, body, method='put'):
    url = _url(asset, 'context/field')
    if method == 'delete':
        return client.delete(url, params={'name': name})
    return client.put(url, params={'name': name}, json=body)


def _role(client, group, level):
    role = client.post('/api/settings/roles', json={
        'name': f'{group} {uuid.uuid4().hex[:6]}', 'description': 'test',
        'assigned_groups': [group], 'feature_permissions': {'assets': level},
    })
    assert role.status_code == 201, role.text


def test_a_writer_sets_usage_and_ai_context_of_a_measure_and_a_dimension(client, asset):
    measure = _field(client, asset, 'Churn Rate', {
        'usage': {'desired_direction': 'lower_is_better', 'default_aggregation': 'avg',
                  'hidden': False},
        'ai_context': {'instructions': 'Exclude test accounts.',
                       'examples': [{'question': 'Churn last quarter?', 'sql': 'SELECT 1'}]},
    })
    assert measure.status_code == 200, measure.text
    dimension = _field(client, asset, 'Order Month',
                       {'usage': {'default_time_granularity': 'month', 'hidden': True}})
    assert dimension.status_code == 200, dimension.text

    body = client.get(_url(asset)).json()
    churn = next(f for f in body['fields'] if f['name'] == 'Churn Rate')
    assert churn['kind'] == 'measure'
    assert churn['usage']['desired_direction'] == 'lower_is_better'
    assert churn['ai_context']['examples'] == [
        {'question': 'Churn last quarter?', 'sql': 'SELECT 1'}]
    month = next(f for f in body['fields'] if f['name'] == 'Order Month')
    assert month['time_dimension'] is True
    assert month['usage']['default_time_granularity'] == 'month' and month['usage']['hidden']


def test_the_view_ai_context_is_stored(client, asset):
    response = client.put(_url(asset, 'context/view'), json={
        'ai_context': {'instructions': 'Use for retention questions.',
                       'examples': [{'question': 'Retention by region?'}]}})

    assert response.status_code == 200, response.text
    assert response.json()['ai_context']['instructions'] == 'Use for retention questions.'


@pytest.mark.parametrize('usage', [
    {'desired_direction': 'up'}, {'default_aggregation': 'median'},
    {'default_time_granularity': 'hour'},
])
def test_values_outside_the_enumerations_are_refused(client, asset, usage):
    assert _field(client, asset, 'Churn Rate', {'usage': usage}).status_code == 422


@pytest.mark.parametrize('name', ['Churn Rate', 'Region'])
def test_a_time_granularity_needs_a_time_dimension(client, asset, name):
    response = _field(client, asset, name, {'usage': {'default_time_granularity': 'day'}})

    assert response.status_code == 422
    assert response.json()['detail']['code'] == 'metric_view_time_granularity_not_allowed'


@pytest.mark.parametrize('ai_context', [
    {'instructions': 'x' * 4001},
    {'examples': [{'question': 'q'}] * 21},
    {'examples': [{'question': ' '}]},
    {'examples': [{'question': 'q', 'sql': 's' * 4001}]},
])
def test_text_and_list_sizes_are_bounded(client, asset, ai_context):
    assert _field(client, asset, 'Churn Rate', {'ai_context': ai_context}).status_code == 422


def test_an_unknown_field_is_not_found(client, asset):
    response = _field(client, asset, 'Nope', {'usage': {'hidden': True}})

    assert response.status_code == 404
    assert response.json()['detail']['code'] == 'metric_view_field_not_found'


def test_a_view_without_a_stored_definition_takes_no_field_metadata(client, db_session):
    asset = _make_asset(db_session, spec=None)

    response = _field(client, asset, 'Churn Rate', {'usage': {'hidden': True}})

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'metric_view_spec_unavailable'
    assert client.get(_url(asset)).json()['definition_available'] is False


def test_an_asset_that_is_not_a_metric_view_is_not_found(client, db_session):
    asset = _make_asset(db_session, type_name='Table')

    for response in (client.get(_url(asset)),
                     client.put(_url(asset, 'context/view'), json={'ai_context': {}})):
        assert response.status_code == 404
        assert response.json()['detail']['code'] == 'metric_view_asset_not_found'


def test_a_field_removed_from_the_definition_is_reported_orphaned_not_moved(
    client, db_session, asset
):
    assert _field(client, asset, 'Churn Rate',
                  {'usage': {'desired_direction': 'lower_is_better'}}).status_code == 200
    # The definition is read again with the measure renamed
    renamed = SPEC.replace('Churn Rate', 'Attrition Rate')
    asset.properties = {'metric_view': {'spec': parse_metric_view_definition(renamed)}}
    db_session.flush()

    body = client.get(_url(asset)).json()

    attrition = next(f for f in body['fields'] if f['name'] == 'Attrition Rate')
    assert attrition['usage']['desired_direction'] is None
    assert [f['name'] for f in body['orphaned']] == ['Churn Rate']
    assert body['orphaned'][0]['usage']['desired_direction'] == 'lower_is_better'

    removed = _field(client, asset, 'Churn Rate', {}, method='delete')
    assert removed.status_code == 200 and removed.json()['orphaned'] == []


def test_an_empty_write_clears_the_metadata(client, db_session, asset):
    _field(client, asset, 'Region', {'usage': {'hidden': True}})
    assert db_session.query(MetricViewContextDb).filter_by(asset_id=asset.id).count() == 1

    assert _field(client, asset, 'Region', {}).status_code == 200

    assert db_session.query(MetricViewContextDb).filter_by(asset_id=asset.id).count() == 0


def test_a_change_is_written_to_the_audit_log(client, db_session, asset):
    _field(client, asset, 'Region', {'usage': {'hidden': True}})

    entry = db_session.query(AuditLogDb).filter_by(action='UPDATE_METRIC_VIEW_CONTEXT').one()
    assert entry.success is True
    assert entry.feature == 'assets'


def test_a_read_only_user_reads_but_cannot_edit(client, asset):
    _role(client, READERS, 'Read-only')
    _as('reader@example.com', [READERS])

    for response in (_field(client, asset, 'Region', {'usage': {'hidden': True}}),
                     client.put(_url(asset, 'context/view'), json={'ai_context': {}}),
                     _field(client, asset, 'Region', {}, method='delete')):
        assert response.status_code == 403, response.text


@pytest.mark.parametrize('linked, status_code', [(True, 200), (False, 403)])
def test_a_reader_gets_the_context_only_of_an_asset_linked_to_a_product(
    client, asset, monkeypatch, linked, status_code
):
    from src.controller.assets_manager import AssetsManager
    monkeypatch.setattr(AssetsManager, 'is_asset_accessible', lambda self, *a, **k: linked)
    _role(client, READERS, 'Read-only')
    _as('reader@example.com', [READERS])

    response = client.get(_url(asset))

    assert response.status_code == status_code, response.text
    if linked:
        assert response.json()['asset_id'] == str(asset.id)


def test_a_case_only_rename_updates_the_row_instead_of_adding_one(client, db_session, asset):
    assert _field(client, asset, 'Churn Rate', {'usage': {'hidden': True}}).status_code == 200
    asset.properties = {'metric_view': {
        'spec': parse_metric_view_definition(SPEC.replace('Churn Rate', 'churn rate'))}}
    db_session.flush()

    response = _field(client, asset, 'churn rate',
                      {'usage': {'desired_direction': 'lower_is_better'}})

    assert response.status_code == 200, response.text
    rows = db_session.query(MetricViewContextDb).filter_by(asset_id=asset.id).all()
    assert [r.field_name for r in rows] == ['churn rate']
    assert rows[0].desired_direction == 'lower_is_better' and not rows[0].hidden
    assert response.json()['orphaned'] == []


def test_a_writer_who_fails_the_asset_read_rule_changes_nothing(
    client, db_session, asset, monkeypatch
):
    _role(client, WRITERS, 'Read/Write')
    _as('writer@example.com', [WRITERS])
    assert _field(client, asset, 'Region', {'usage': {'hidden': True}}).status_code == 200
    # The read rule refuses this asset (as for a user whose read check fails closed)
    monkeypatch.setattr('src.routes.assets_routes._ensure_asset_readable',
                        _deny_read)
    get = client.get(_url(asset))
    before = db_session.query(MetricViewContextDb).filter_by(asset_id=asset.id).count()

    for response in (client.put(_url(asset, 'context/view'),
                                json={'ai_context': {'instructions': 'x'}}),
                     _field(client, asset, 'Churn Rate', {'usage': {'hidden': True}}),
                     _field(client, asset, 'Region', {}, method='delete')):
        assert response.status_code == get.status_code == 403, response.text
    db_session.expire_all()
    rows = db_session.query(MetricViewContextDb).filter_by(asset_id=asset.id).all()
    assert len(rows) == before == 1 and rows[0].field_name == 'Region' and rows[0].hidden


def _deny_read(request, db, current_user, manager, asset_id):
    from fastapi import HTTPException
    raise HTTPException(status_code=403, detail='Asset is not readable.')
