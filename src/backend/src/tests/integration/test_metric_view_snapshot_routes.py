"""A Metric View asset renders from its snapshot (docs/decisions/asset-detail-renders-from-snapshot.md).

``GET /api/assets/{id}/metric-view`` and ``GET /api/assets/{id}`` return the
definition stored on the asset without reading Unity Catalog or writing anything;
``POST /api/assets/{id}/metric-view/check`` reads Unity Catalog and refreshes it.
"""
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.service.catalog import TableType

from src.common.metric_views import parse_metric_view_definition
from src.controller.metric_view_consistency_manager import build_stored_metric_view
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.metric_view_baselines import MetricViewBaselineDb
from src.models.assets import METRIC_VIEW_ASSET_TYPE, METRIC_VIEW_PROPERTY

VIEW = 'main.sales.orders_mv'
TOKEN = {'x-forwarded-access-token': 'user-token', 'X-Forwarded-Email': 'user@example.com'}
SPEC = """\
version: 1.1
source: main.sales.orders
joins:
  - name: product
    source: main.master.product
    on: source.sku = product.sku
dimensions:
  - name: Brand
    expr: product.brand
measures:
  - name: Units Sold
    expr: SUM(units_sold)
"""
EDITED = SPEC.replace('SUM(units_sold)', 'SUM(units)')


@pytest.fixture
def metric_view_type(db_session):
    asset_type = db_session.query(AssetTypeDb).filter_by(name=METRIC_VIEW_ASSET_TYPE).first()
    if asset_type is None:
        asset_type = AssetTypeDb(name=METRIC_VIEW_ASSET_TYPE, category='data')
        db_session.add(asset_type)
        db_session.flush()
    return asset_type


@pytest.fixture
def asset(db_session, metric_view_type):
    row = AssetDb(
        name='orders_mv', asset_type_id=metric_view_type.id, platform='databricks',
        location=VIEW,
        properties={
            'source_path': VIEW,
            METRIC_VIEW_PROPERTY: build_stored_metric_view(
                parse_metric_view_definition(SPEC), SPEC),
        },
    )
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def user_ws(monkeypatch):
    from src.routes import assets_routes

    ws = MagicMock()
    ws.tables.get.return_value = SimpleNamespace(
        table_type=TableType.METRIC_VIEW, view_definition=EDITED)
    monkeypatch.setattr(assets_routes, 'get_obo_workspace_client',
                        lambda request, *a, **kw: ws, raising=False)
    return ws


def test_the_snapshot_is_read_without_a_token_or_unity_catalog(
        client, db_session, asset, user_ws):
    response = client.get(f'/api/assets/{asset.id}/metric-view')

    assert response.status_code == 200, response.text
    body = response.json()
    assert body['definition'] == SPEC
    assert [m['name'] for m in body['metric_view']['measures']] == ['Units Sold']
    assert body['metric_view']['joins'][0]['name'] == 'product'
    assert body['synced_at'] is not None
    assert body['baseline'] is None and body['drift'] is None
    user_ws.tables.get.assert_not_called()
    # Nothing was written: no baseline recorded by a read
    assert db_session.query(MetricViewBaselineDb).count() == 0


def test_the_asset_carries_its_metric_view_snapshot(client, asset):
    response = client.get(f'/api/assets/{asset.id}')

    assert response.status_code == 200, response.text
    body = response.json()
    assert body['metric_view']['definition'] == SPEC
    assert body['metric_view']['spec']['source'] == 'main.sales.orders'
    # The internal property itself (with the fingerprints) stays hidden
    assert METRIC_VIEW_PROPERTY not in (body['properties'] or {})


def test_an_asset_without_a_definition_has_no_snapshot(client, db_session, metric_view_type):
    row = AssetDb(name=f'mv-{uuid.uuid4().hex[:6]}', asset_type_id=metric_view_type.id,
                  platform='databricks', location='main.sales.other_mv')
    db_session.add(row)
    db_session.flush()

    response = client.get(f'/api/assets/{row.id}/metric-view')

    assert response.status_code == 404
    assert response.json()['detail']['code'] == 'metric_view_not_found'


def test_the_check_reads_unity_catalog_and_refreshes_the_snapshot(
        client, db_session, asset, user_ws):
    response = client.post(f'/api/assets/{asset.id}/metric-view/check', headers=TOKEN)

    assert response.status_code == 200, response.text
    assert response.json()['definition'] == EDITED
    user_ws.tables.get.assert_called_once_with(full_name=VIEW)
    snapshot = client.get(f'/api/assets/{asset.id}/metric-view').json()
    assert snapshot['definition'] == EDITED
    assert snapshot['metric_view']['measures'][0]['expr'] == 'SUM(units)'
    # The check recorded the baseline, and the snapshot reports its result
    assert snapshot['drift']['state'] == 'in_sync'
