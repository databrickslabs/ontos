"""``/api/maturity-scorecard/assets`` and its CSV export, through the API (#1510 slice 1)."""
import uuid
from datetime import datetime, timezone

import pytest

from src.controller.assets_manager import AssetsManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.maturity import MaturitySnapshotDb
from src.repositories.maturity_repository import maturity_repo
from src.common import asset_access

URL = '/api/maturity-scorecard/assets'
EXPORT = URL + '/export'
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def estate(db_session):
    kind = db_session.query(AssetTypeDb).filter_by(name='Table').first()
    if kind is None:
        kind = AssetTypeDb(name='Table', category='data')
        db_session.add(kind)
    maturity_repo.create(db_session, name='One', level_order=1, entity_type='Asset')
    db_session.flush()
    rows = {}
    for name, location, level in [('a', 'cat.s1.a', 1), ('b', 'cat.s1.b', None),
                                  ('c', 'cat.s2.c', None)]:
        row = AssetDb(name=name, asset_type_id=kind.id, platform='databricks',
                      location=location, status='active')
        db_session.add(row)
        db_session.flush()
        rows[name] = row
        if name != 'c':
            db_session.add(MaturitySnapshotDb(
                entity_type='Asset', entity_id=str(row.id), achieved_level_order=level,
                total_levels=1, evaluated_at=NOW))
    db_session.flush()
    return rows


def test_admin_reads_coverage_and_breakdown(client, estate):
    res = client.get(URL, params={'group_by': 'schema'})

    assert res.status_code == 200, res.text
    body = res.json()
    assert (body['total'], body['evaluated'], body['never_evaluated']) == (3, 2, 1)
    assert (body['below_first_level'], body['at_or_above_first_level']) == (1, 1)
    assert body['levels'] == [{'level_order': 1, 'name': 'One', 'color': None, 'count': 1}]
    assert {g['key']: g['total'] for g in body['groups']} == {'cat.s1': 2, 'cat.s2': 1}
    assert body['group_total'] == 2


def test_filters_narrow_the_numbers(client, estate):
    res = client.get(URL, params={'catalog': 'cat', 'schema': 's2'})

    assert res.json()['total'] == 1
    assert res.json()['never_evaluated'] == 1


def test_a_bad_filter_gets_a_coded_400(client, estate):
    for params in [{'schema': 's1'}, {'group_by': 'owner'}, {'asset_type': 'dashboard'}]:
        res = client.get(URL, params=params)
        assert res.status_code == 400, res.text
        assert res.json()['detail']['code'] == 'maturity_scorecard_param_invalid'


def test_a_user_without_the_assets_feature_counts_only_their_readable_assets(
        client, estate, monkeypatch):
    monkeypatch.setattr(asset_access, 'user_has_assets_feature', lambda *a, **k: False)
    monkeypatch.setattr(asset_access, 'get_data_products_manager', lambda request: object())
    monkeypatch.setattr(AssetsManager, 'resolve_accessible_asset_ids',
                        lambda self, db, **kw: [estate['a'].id])

    res = client.get(URL)

    assert res.json()['total'] == 1
    assert res.json()['at_or_above_first_level'] == 1


def test_a_scoped_user_without_a_products_manager_sees_nothing(client, estate, monkeypatch):
    monkeypatch.setattr(asset_access, 'user_has_assets_feature', lambda *a, **k: False)
    monkeypatch.setattr(asset_access, 'get_data_products_manager', lambda request: None)

    assert client.get(URL).json()['total'] == 0


def test_the_export_is_the_breakdown_as_csv_with_the_same_filters(client, estate):
    res = client.get(EXPORT, params={'group_by': 'catalog', 'schema': 's1', 'catalog': 'cat'})

    assert res.status_code == 200, res.text
    assert res.headers['content-type'].startswith('text/csv')
    assert 'attachment' in res.headers['content-disposition']
    lines = res.text.strip().split('\r\n')
    assert lines[0].startswith('group_by,key,label,total,')
    assert lines[1] == 'catalog,cat,cat,2,0,1,1,1,50.0'


def test_the_export_follows_the_read_rule(client, estate, monkeypatch):
    monkeypatch.setattr(asset_access, 'user_has_assets_feature', lambda *a, **k: False)
    monkeypatch.setattr(asset_access, 'get_data_products_manager', lambda request: None)

    res = client.get(EXPORT, params={'group_by': 'catalog'})

    assert res.text.strip().split('\r\n')[1:] == []


def test_export_kinds(client, estate):
    res = client.get(EXPORT, params={'kind': 'work-list'})
    assert res.status_code == 400
    assert res.json()['detail']['code'] == 'maturity_scorecard_export_kind_unsupported'
    res = client.get(EXPORT, params={'kind': 'nope'})
    assert res.json()['detail']['code'] == 'maturity_scorecard_param_invalid'
