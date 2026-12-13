"""The metric view routes return the concept links of the view and of each field (#1124)."""
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.errors import BadRequest, PermissionDenied, Unauthenticated
from databricks.sdk.service.catalog import TableType

from src.common.workspace_client import (
    get_obo_workspace_client as REAL_GET_OBO_WORKSPACE_CLIENT,
)
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.data_asset_reviews import DataAssetReviewRequestDb, ReviewedAssetDb
from src.db_models.semantic_links import EntitySemanticLinkDb

VIEW = 'main.sales.orders_mv'
NET_REVENUE = 'http://example.com/glossary#NetRevenue'
SPEC = """\
version: 1.1
source: main.sales.orders
dimensions:
  - name: Order Month
    expr: DATE_TRUNC('MONTH', order_date)
measures:
  - name: Total Revenue
    expr: SUM(amount)
"""


@pytest.fixture
def metric_view(mock_workspace_client):
    mock_workspace_client.tables.get.return_value = SimpleNamespace(
        table_type=TableType.METRIC_VIEW, view_definition=SPEC,
    )
    return mock_workspace_client


@pytest.fixture
def links(db_session):
    db_session.add_all([
        EntitySemanticLinkDb(entity_type='uc_column', entity_id=f'{VIEW}.Total Revenue',
                             iri=NET_REVENUE),
        EntitySemanticLinkDb(entity_type='uc_column', entity_id=f'{VIEW}.Gross Revenue',
                             iri=NET_REVENUE),
    ])
    db_session.flush()


@pytest.fixture
def asset(db_session):
    asset_type = AssetTypeDb(name=f'View-{uuid.uuid4().hex[:6]}', category='data')
    db_session.add(asset_type)
    db_session.flush()
    row = AssetDb(name='orders_mv', asset_type_id=asset_type.id, platform='databricks',
                  location=VIEW)
    db_session.add(row)
    db_session.flush()
    return row


def _assert_links(links):
    assert links['view_entity_id'] == VIEW
    measure = next(f for f in links['fields'] if f['name'] == 'Total Revenue')
    assert measure['kind'] == 'measure'
    assert measure['entity_id'] == f'{VIEW}.Total Revenue'
    assert [link['iri'] for link in measure['links']] == [NET_REVENUE]
    assert [f['name'] for f in links['removed_fields']] == ['Gross Revenue']


TOKEN = {'x-forwarded-access-token': 'user-token', 'X-Forwarded-Email': 'user@example.com'}


def _table(table_type, view_definition):
    return SimpleNamespace(table_type=table_type, view_definition=view_definition)


@pytest.fixture
def user_ws(monkeypatch):
    """The user's (OBO) workspace client, distinct from the app's mock_workspace_client."""
    from src.routes import assets_routes

    ws = MagicMock()
    ws.tables.get.return_value = _table(TableType.METRIC_VIEW, SPEC)
    calls = []

    def _obo(request, *args, **kwargs):
        calls.append(request.headers.get('x-forwarded-access-token'))
        return ws

    monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', _obo, raising=False)
    ws.obo_calls = calls
    return ws


class TestAssetMetricViewRoute:
    def test_reads_unity_catalog_as_the_user(
        self, client, asset, user_ws, mock_workspace_client, links
    ):
        # The app's client could read it too: it must not be the one asked
        mock_workspace_client.tables.get.return_value = _table(TableType.METRIC_VIEW, SPEC)

        response = client.post(f'/api/assets/{asset.id}/metric-view/check', headers=TOKEN)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body['definition'] == SPEC
        assert [d['name'] for d in body['metric_view']['dimensions']] == ['Order Month']
        _assert_links(body['links'])
        assert user_ws.obo_calls == ['user-token']
        user_ws.tables.get.assert_called_once_with(full_name=VIEW)
        mock_workspace_client.tables.get.assert_not_called()

    def test_without_the_user_token_it_refuses_and_reads_nothing(
        self, client, asset, user_ws, mock_workspace_client
    ):
        mock_workspace_client.tables.get.return_value = _table(TableType.METRIC_VIEW, SPEC)

        response = client.post(f'/api/assets/{asset.id}/metric-view/check')

        assert response.status_code == 403
        assert response.json()['detail']['code'] == 'user_token_required'
        assert user_ws.obo_calls == []
        mock_workspace_client.tables.get.assert_not_called()

    def test_a_user_client_that_fails_to_build_is_refused_without_its_text(
        self, client, asset, monkeypatch, mock_workspace_client
    ):
        from src.routes import assets_routes

        def _broken(request, *args, **kwargs):
            raise RuntimeError('secret host https://adb-1.example.com token dapi123')

        monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', _broken, raising=False)
        mock_workspace_client.tables.get.return_value = _table(TableType.METRIC_VIEW, SPEC)

        response = client.post(f'/api/assets/{asset.id}/metric-view/check', headers=TOKEN)

        assert response.status_code == 503
        assert response.json()['detail']['code'] == 'user_client_unavailable'
        assert 'dapi123' not in response.text and 'adb-1' not in response.text
        mock_workspace_client.tables.get.assert_not_called()

    def test_a_view_the_user_cannot_read_is_not_found(
        self, client, asset, user_ws, mock_workspace_client
    ):
        user_ws.tables.get.side_effect = PermissionDenied('no SELECT on the view')
        mock_workspace_client.tables.get.return_value = _table(TableType.METRIC_VIEW, SPEC)

        response = client.post(f'/api/assets/{asset.id}/metric-view/check', headers=TOKEN)

        assert response.status_code == 404
        assert response.json()['detail']['code'] == 'metric_view_not_found'
        assert 'no SELECT' not in response.text
        mock_workspace_client.tables.get.assert_not_called()

    def test_a_token_unity_catalog_refuses_answers_a_coded_401(self, client, asset, user_ws):
        user_ws.tables.get.side_effect = Unauthenticated('Token expired: dapi-secret')

        response = client.post(f'/api/assets/{asset.id}/metric-view/check', headers=TOKEN)

        assert response.status_code == 401
        assert response.json()['detail']['code'] == 'user_token_required'
        assert 'dapi-secret' not in response.text

    def test_a_name_unity_catalog_refuses_is_not_found(self, client, asset, user_ws):
        user_ws.tables.get.side_effect = BadRequest('INVALID_PARAMETER_VALUE: bad name')

        response = client.post(f'/api/assets/{asset.id}/metric-view/check', headers=TOKEN)

        assert response.status_code == 404
        assert response.json()['detail']['code'] == 'metric_view_not_found'
        assert 'INVALID_PARAMETER' not in response.text

    def test_a_plain_view_answers_a_coded_404(self, client, asset, user_ws):
        user_ws.tables.get.return_value = _table(TableType.VIEW, 'SELECT 1')

        response = client.post(f'/api/assets/{asset.id}/metric-view/check', headers=TOKEN)

        assert response.status_code == 404
        detail = response.json()['detail']
        assert detail['code'] == 'metric_view_not_found'
        assert detail['params'] == {'assetId': str(asset.id)}

    def test_unknown_asset_answers_a_coded_404(self, client, user_ws):
        response = client.get(f'/api/assets/{uuid.uuid4()}/metric-view', headers=TOKEN)

        assert response.status_code == 404
        assert response.json()['detail']['code'] == 'metric_view_not_found'


@pytest.fixture
def review_user_client(client, metric_view):
    """The user's client for the review routes, which take it with Depends.

    The integration conftest swaps the module attributes only, so the route would
    still call the real helper and, without ENV=LOCAL, need a real user token.
    """
    overrides = client.app.dependency_overrides
    overrides[REAL_GET_OBO_WORKSPACE_CLIENT] = lambda: metric_view
    yield metric_view
    overrides.pop(REAL_GET_OBO_WORKSPACE_CLIENT, None)


class TestReviewMetricViewRoute:
    def test_the_review_definition_carries_the_links(
        self, client, db_session, review_user_client, links
    ):
        request_id, asset_id = str(uuid.uuid4()), str(uuid.uuid4())
        db_session.add(DataAssetReviewRequestDb(
            id=request_id, requester_email='a@example.com', reviewer_email='b@example.com',
        ))
        db_session.flush()
        db_session.add(ReviewedAssetDb(
            id=asset_id, review_request_id=request_id, asset_fqn=VIEW, asset_type='metric',
        ))
        db_session.flush()

        response = client.get(
            f'/api/data-asset-reviews/{request_id}/assets/{asset_id}/metric-view',
            headers=TOKEN,
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert [m['name'] for m in body['metric_view']['measures']] == ['Total Revenue']
        _assert_links(body['links'])


class TestMetricViewLinksNeedSemanticModels:
    """The concept links of the metric view route need Read-only on ``semantic-models``
    (the level of the semantic-links GET routes); without it they are left out."""

    @pytest.fixture
    def act_as(self, client, mock_test_user):
        from src.app import app
        from src.models.settings import AppRoleCreate

        manager = app.state.settings_manager

        def _act_as(name, levels):
            role = manager.get_app_role_by_name(name) or manager.create_app_role(
                AppRoleCreate(name=name, feature_permissions=levels))
            manager.set_applied_role_override_for_user(
                mock_test_user.email, str(role.id), caller_is_admin=True)

        yield _act_as
        manager.set_applied_role_override_for_user(mock_test_user.email, None)

    def test_without_semantic_models_the_links_are_left_out(
        self, client, act_as, asset, user_ws, links
    ):
        from src.common.features import FeatureAccessLevel

        act_as('Metric view without concepts', {'assets': FeatureAccessLevel.ADMIN})

        response = client.post(f'/api/assets/{asset.id}/metric-view/check', headers=TOKEN)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body['definition'] == SPEC
        assert body['links'] == {'view_entity_id': VIEW, 'view_links': [], 'fields': [],
                                 'removed_fields': []}
        assert NET_REVENUE not in response.text

    def test_with_read_only_on_semantic_models_the_links_are_returned(
        self, client, act_as, asset, user_ws, links
    ):
        from src.common.features import FeatureAccessLevel

        act_as('Metric view concepts reader', {
            'assets': FeatureAccessLevel.ADMIN, 'semantic-models': FeatureAccessLevel.READ_ONLY})

        response = client.post(f'/api/assets/{asset.id}/metric-view/check', headers=TOKEN)

        assert response.status_code == 200, response.text
        _assert_links(response.json()['links'])
