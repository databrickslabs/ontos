"""The KPI consistency worklist routes (#1263, phase 2).

Runs, the worklist, one decision and a batch. Definitions are returned only for views the
user can read in Unity Catalog (asked as the user); a deprecation also needs write access
to assets.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.errors import PermissionDenied
from databricks.sdk.service.catalog import TableType

from src.common.metric_views import parse_metric_view_definition
from src.controller.metric_view_consistency_manager import store_metric_view
from src.db_models.assets import AssetDb, AssetTypeDb
from src.models.assets import METRIC_VIEW_ASSET_TYPE

GROSS_VIEW, NET_VIEW = 'main.sales.revenue_gross', 'main.sales.revenue_net'
TOKEN = {'x-forwarded-access-token': 'user-token', 'X-Forwarded-Email': 'user@example.com'}
BASE = '/api/semantic-overlap'


def _yaml(expr):
    return ("version: 1.1\nsource: main.sales.orders\nmeasures:\n"
            f"  - name: Revenue\n    expr: {expr}\n")


@pytest.fixture
def views(db_session):
    asset_type = db_session.query(AssetTypeDb).filter_by(name=METRIC_VIEW_ASSET_TYPE).first()
    if asset_type is None:
        asset_type = AssetTypeDb(name=METRIC_VIEW_ASSET_TYPE, category='data')
        db_session.add(asset_type)
        db_session.flush()
    for fqn, expr in ((GROSS_VIEW, 'SUM(gross_amount)'), (NET_VIEW, 'SUM(amount - refunds)')):
        asset = AssetDb(name=fqn.rsplit('.', 1)[-1], asset_type_id=asset_type.id,
                        platform='databricks', location=fqn)
        db_session.add(asset)
        db_session.flush()
        store_metric_view(db_session, asset, parse_metric_view_definition(_yaml(expr)))
    db_session.commit()


@pytest.fixture
def user_ws(monkeypatch):
    """The user's client: reads the gross view, is refused the net one."""
    from src.routes import assets_routes

    ws = MagicMock()

    def _get(full_name=None, **kwargs):
        if full_name == NET_VIEW:
            raise PermissionDenied('no access')
        return SimpleNamespace(table_type=TableType.METRIC_VIEW, view_definition='')

    ws.tables.get.side_effect = _get
    monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', lambda r, *a, **k: ws,
                        raising=False)
    return ws


def _run(client):
    response = client.post(f'{BASE}/runs', json={}, headers=TOKEN)
    assert response.status_code == 201, response.text
    return response.json()


def _candidates(client, **params):
    response = client.get(f'{BASE}/candidates', params=params, headers=TOKEN)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_run_fills_the_worklist_and_hides_what_the_user_cannot_read(
        client, views, user_ws):
    run = _run(client)
    assert run['status'] == 'completed' and run['stats']['new'] == 1

    page = _candidates(client)

    assert page['total'] == 1 and page['counts_by_status']['pending'] == 1
    [item] = page['items']
    assert item['verdict'] == 'conflict'
    assert item['differences'] is None
    sides = {item['a']['measure']['view']: item['a'], item['b']['measure']['view']: item['b']}
    assert sides[GROSS_VIEW]['definition']['expression'] == 'sum(gross_amount)'
    assert sides[NET_VIEW]['definition'] is None
    assert sides[NET_VIEW]['measure']['asset_name'] == 'revenue_net'
    assert 'refunds' not in str(page)
    assert page['last_run']['id'] == run['id']
    assert client.get(f"{BASE}/runs/{run['id']}", headers=TOKEN).json()['status'] == 'completed'
    assert client.get(f'{BASE}/runs', headers=TOKEN).json()[0]['id'] == run['id']


def test_a_decision_is_kept_and_a_repeat_conflicts(client, views, user_ws):
    _run(client)
    [item] = _candidates(client)['items']
    url = f"{BASE}/candidates/{item['id']}/decision"

    missing = client.post(url, json={'action': 'mark_distinct'}, headers=TOKEN)
    assert missing.status_code == 422
    assert missing.json()['detail']['code'] == 'overlap_decision_invalid'

    done = client.post(url, json={'action': 'mark_distinct', 'reason_code': 'regional_variant'},
                       headers=TOKEN)
    assert done.status_code == 200, done.text
    assert done.json()['status'] == 'distinct'
    assert _candidates(client, status='distinct')['total'] == 1
    assert _candidates(client, status='pending')['total'] == 0

    again = client.post(url, json={'action': 'dismiss'}, headers=TOKEN)
    assert again.status_code == 409
    assert again.json()['detail']['code'] == 'overlap_decision_not_allowed'
    assert _run(client)['stats']['suppressed'] == 1
    assert client.get(f"{BASE}/candidates/{item['id']}", headers=TOKEN).json()['status'] == (
        'distinct')


def test_a_batch_reports_what_failed(client, views, user_ws):
    _run(client)
    [item] = _candidates(client)['items']

    response = client.post(f'{BASE}/candidates/decisions', headers=TOKEN, json={
        'action': 'dismiss', 'candidate_ids': [item['id'], '00000000-0000-0000-0000-000000000000'],
    })

    assert response.status_code == 200, response.text
    body = response.json()
    assert [c['status'] for c in body['decided']] == ['dismissed']
    assert [e['code'] for e in body['errors']] == ['overlap_candidate_not_found']


def test_unknown_candidates_and_runs_are_404(client, views, user_ws):
    missing = '00000000-0000-0000-0000-000000000000'
    assert client.get(f'{BASE}/candidates/{missing}', headers=TOKEN).status_code == 404
    assert client.get(f'{BASE}/runs/{missing}', headers=TOKEN).status_code == 404


def test_deprecating_needs_write_access_to_assets(client, views, user_ws, mock_test_user):
    _run(client)
    [item] = _candidates(client)['items']
    mock_test_user.groups = []

    response = client.post(f"{BASE}/candidates/{item['id']}/decision",
                           json={'action': 'deprecate', 'target': 'a'}, headers=TOKEN)

    assert response.status_code == 403


def test_every_route_needs_semantic_models_access(client, views, user_ws, mock_test_user):
    mock_test_user.groups = []

    assert client.get(f'{BASE}/candidates', headers=TOKEN).status_code == 403
    assert client.post(f'{BASE}/runs', json={}, headers=TOKEN).status_code == 403


@pytest.mark.parametrize('single', [True, False])
def test_decisions_run_off_the_event_loop(client, views, user_ws, monkeypatch, single):
    import asyncio

    from src.controller.semantic_overlap_manager import SemanticOverlapManager

    _run(client)
    [item] = _candidates(client)['items']
    seen = {}
    real = SemanticOverlapManager.decide_batch if not single else SemanticOverlapManager.decide

    def spy(self, *args, **kwargs):
        try:
            asyncio.get_running_loop()
            seen['on_loop'] = True
        except RuntimeError:
            seen['on_loop'] = False
        return real(self, *args, **kwargs)

    monkeypatch.setattr(SemanticOverlapManager, 'decide' if single else 'decide_batch', spy)

    if single:
        response = client.post(f"{BASE}/candidates/{item['id']}/decision",
                               json={'action': 'dismiss'}, headers=TOKEN)
    else:
        response = client.post(f'{BASE}/candidates/decisions', headers=TOKEN, json={
            'action': 'dismiss', 'candidate_ids': [item['id']]})

    assert response.status_code == 200, response.text
    assert seen == {'on_loop': False}


def test_a_run_of_one_asset_needs_a_real_asset_id(client, views, user_ws, db_session):
    gross = db_session.query(AssetDb).filter_by(location=GROSS_VIEW).one()

    assert client.post(f'{BASE}/runs', json={'asset_id': 'nope'}, headers=TOKEN
                       ).status_code == 422
    missing = client.post(f'{BASE}/runs', headers=TOKEN,
                          json={'asset_id': '00000000-0000-0000-0000-000000000000'})
    assert missing.status_code == 404
    assert missing.json()['detail']['code'] == 'metric_view_asset_not_found'
    upper = client.post(f'{BASE}/runs', json={'asset_id': str(gross.id).upper()}, headers=TOKEN)
    assert upper.status_code == 201, upper.text
    assert upper.json()['scope'] == {'asset_id': str(gross.id)}
    assert upper.json()['stats']['new'] == 1


def test_the_search_text_is_not_a_pattern(client, views, user_ws):
    _run(client)

    assert _candidates(client, search='%')['total'] == 0
    assert _candidates(client, search='revenue_net')['total'] == 1
    assert _candidates(client, search='revenueXnet')['total'] == 0


def test_a_503_of_the_assets_manager_stays_a_503(client, views, user_ws, monkeypatch):
    from fastapi import HTTPException

    from src.routes import assets_routes

    def unavailable(request):
        raise HTTPException(status_code=503, detail='Assets manager not available')

    monkeypatch.setattr(assets_routes, 'get_assets_manager', unavailable)

    assert client.post(f'{BASE}/runs', json={}, headers=TOKEN).status_code == 503
    assert client.get(f'{BASE}/candidates', headers=TOKEN).status_code == 503
    assert client.post(f'{BASE}/candidates/decisions', headers=TOKEN, json={
        'action': 'dismiss', 'candidate_ids': ['x']}).status_code == 503
