"""POST /api/assets/{id}/downstream-use/refresh reads lineage and records Downstream Use."""
import uuid

import pytest

from src.db_models.assets import AssetDb, AssetTypeDb

MV = 'main.sales.orders_mv'


class _Runner:
    def rows(self, statement, parameters):
        return [{'read_name': MV, 'dashboard_id': 'd9'}]


@pytest.fixture
def view(db_session):
    asset_type = db_session.query(AssetTypeDb).filter_by(name='Metric View').first()
    if asset_type is None:
        asset_type = AssetTypeDb(name='Metric View', category='data')
        db_session.add(asset_type)
        db_session.flush()
    row = AssetDb(name=f'mv-{uuid.uuid4().hex[:6]}', asset_type_id=asset_type.id,
                  location=MV, platform='databricks')
    db_session.add(row)
    db_session.flush()
    return row


def test_a_refresh_stores_the_consumers_not_in_ontos(client, view, monkeypatch):
    from src.routes import assets_routes
    monkeypatch.setattr(assets_routes, 'app_lineage_runner', lambda: _Runner())

    response = client.post(f'/api/assets/{view.id}/downstream-use/refresh')

    assert response.status_code == 200, response.text
    assert response.json() == {'linked': 0, 'unresolved': 1}
    stored = client.get(f'/api/assets/{view.id}').json()['properties']['downstream_unresolved']
    assert stored['items'] == [{'kind': 'dashboard', 'id': 'd9'}]


def test_without_lineage_the_refresh_is_a_coded_503(client, view, monkeypatch):
    from src.routes import assets_routes
    monkeypatch.setattr(assets_routes, 'app_lineage_runner', lambda: None)

    response = client.post(f'/api/assets/{view.id}/downstream-use/refresh')

    assert response.status_code == 503
    assert response.json()['detail']['code'] == 'lineage_unavailable'
