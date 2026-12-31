"""``/api/maturity-scorecard/assets`` and its CSV export, through the API (#1510 slice 1)."""
import uuid
from datetime import datetime, timezone

import pytest

from src.controller.assets_manager import AssetsManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.maturity import MaturitySnapshotDb
from src.repositories.maturity_repository import maturity_repo
from src.common import asset_access
from src.controller import maturity_scorecard as _scorecard

@pytest.fixture(autouse=True)
def _fresh_read_cache():
    _scorecard._read_cache.clear()
    yield
    _scorecard._read_cache.clear()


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


class TestScorecardVisibleToUcReaders:
    """A stored snapshot counts only for a user whose own UC read of its table succeeds
    now, the rule of the per-asset history (#2112 review)."""

    @pytest.fixture
    def tokens(self, monkeypatch):
        """A workspace client per user token: A reads every table, B only cat.s1.a."""
        from unittest.mock import MagicMock

        from databricks.sdk.errors import PermissionDenied
        from src.common import workspace_client as workspace_client_module

        def reader(*readable):
            ws = MagicMock()

            def get(full_name):
                if full_name not in readable:
                    raise PermissionDenied(f'no SELECT on {full_name}')
                return MagicMock()

            ws.tables.get.side_effect = get
            return ws

        clients = {'token-a': reader('cat.s1.a', 'cat.s1.b', 'cat.s2.c'),
                   'token-b': reader('cat.s1.a'), 'token-c': reader()}

        def obo(request, *args, **kwargs):
            return clients[request.headers['x-forwarded-access-token']]

        monkeypatch.setattr(workspace_client_module, 'get_obo_workspace_client', obo)
        return clients

    @staticmethod
    def _as(token):
        # The test user is the same for every token: start each request without cache
        _scorecard._read_cache.clear()
        return {'x-forwarded-access-token': token}

    def test_a_second_load_within_the_ttl_reads_no_table_again(self, client, estate, tokens):
        headers = self._as('token-b')
        client.get(URL, headers=headers)
        reads = tokens['token-b'].tables.get.call_count

        again = client.get(URL, headers=headers, params={'group_by': 'schema'})
        export = client.get(EXPORT, headers=headers)

        assert reads == 2  # a and b have a snapshot; c has none
        assert tokens['token-b'].tables.get.call_count == reads
        assert again.json()['evaluated'] == 1 and export.status_code == 200

    def test_the_app_client_answers_are_not_reused_with_the_user_token(
            self, client, estate, tokens, monkeypatch):
        from src.common import workspace_client as workspace_client_module

        # Without a token the app's client stands in and reads every table; the user reads none
        def obo(request, *args, **kwargs):
            token = request.headers.get('x-forwarded-access-token')
            return tokens['token-c'] if token else tokens['token-a']

        monkeypatch.setattr(workspace_client_module, 'get_obo_workspace_client', obo)
        _scorecard._read_cache.clear()

        as_app = client.get(URL).json()
        as_user = client.get(URL, headers={'x-forwarded-access-token': 'token-c'}).json()

        assert as_app['evaluated'] == 2
        assert as_user['evaluated'] == 0
        assert tokens['token-c'].tables.get.call_count == 2

    def test_a_reader_of_every_table_sees_every_level(self, client, estate, tokens):
        body = client.get(URL, headers=self._as('token-a')).json()

        assert (body['total'], body['evaluated']) == (3, 2)
        assert (body['below_first_level'], body['at_or_above_first_level']) == (1, 1)

    def test_a_reader_of_some_tables_counts_only_those_snapshots(self, client, estate, tokens):
        res = client.get(URL, headers=self._as('token-b'), params={'group_by': 'schema'})

        body = res.json()
        # b's snapshot is hidden: it counts as never evaluated, not as below the first level
        assert (body['total'], body['evaluated'], body['never_evaluated']) == (3, 1, 2)
        assert (body['below_first_level'], body['at_or_above_first_level']) == (0, 1)
        assert {g['key']: g['evaluated'] for g in body['groups']} == {'cat.s1': 1, 'cat.s2': 0}

    def test_a_reader_of_no_table_gets_no_level(self, client, estate, tokens):
        body = client.get(URL, headers=self._as('token-c')).json()

        assert (body['total'], body['evaluated']) == (3, 0)
        assert body['at_or_above_first_level'] == 0
        assert [lv['count'] for lv in body['levels']] == [0]

    def test_the_export_follows_the_same_rule(self, client, estate, tokens):
        res = client.get(EXPORT, headers=self._as('token-b'), params={'group_by': 'catalog'})

        assert res.text.strip().split('\r\n')[1] == 'catalog,cat,cat,3,2,0,1,1,33.3'

    def test_the_gates_of_unreadable_assets_are_left_out(self, client, estate, tokens, db_session):
        gates = ('[{"level_order": 2, "level_name": "Two", "policy_id": "p", '
                 '"policy_name": "Docs", "required": true, "passed": false}]')
        maturity_repo.create(db_session, name='Two', level_order=2, entity_type='Asset')
        for row in db_session.query(MaturitySnapshotDb).all():
            row.gate_results_json = gates
        db_session.flush()

        def failing(token):
            body = client.get(URL, headers=self._as(token)).json()
            return [g['failing_assets'] for g in body['top_failing_gates']]

        assert failing('token-a') == [2]
        assert failing('token-b') == [1]
        assert failing('token-c') == []

    def test_a_uc_lookup_error_fails_closed(self, client, estate, tokens):
        tokens['token-a'].tables.get.side_effect = RuntimeError('UC is down')

        body = client.get(URL, headers=self._as('token-a')).json()

        assert (body['total'], body['evaluated']) == (3, 0)
        assert client.get(EXPORT, headers=self._as('token-a')).status_code == 200

    def test_no_client_for_the_user_fails_closed(self, client, estate, monkeypatch):
        from src.common import workspace_client as workspace_client_module

        def broken(*args, **kwargs):
            raise RuntimeError('client could not be built')

        monkeypatch.setattr(workspace_client_module, 'get_obo_workspace_client', broken)

        body = client.get(URL).json()

        assert (body['total'], body['evaluated']) == (3, 0)
