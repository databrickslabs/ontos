"""Unity Catalog asset digests of the manifest evidence (S3 of #997)."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.errors import NotFound, PermissionDenied

from src.common.manifest_assets import (
    UnityCatalogAssetDigester,
    compare_assets,
    physical_schema_digest,
    uc_full_name,
)


def _col(name, type_text='string', nullable=True, position=0):
    return SimpleNamespace(name=name, type_text=type_text, nullable=nullable, position=position)


def _info(table_id='t-1', version='7', columns=None, table_type='MANAGED', view=None,
          timestamp='1765800000000'):
    return SimpleNamespace(
        table_id=table_id, table_type=SimpleNamespace(value=table_type),
        properties={'delta.lastUpdateVersion': version, 'delta.lastCommitTimestamp': timestamp},
        delta_runtime_properties_kvpairs=None,
        columns=(columns if columns is not None
                 else [_col('id', 'bigint', False, 0), _col('x', position=1)]),
        view_definition=view)


def _digester(info=None, error=None):
    client = MagicMock()
    if error:
        client.tables.get.side_effect = error
    else:
        client.tables.get.return_value = info or _info()
    return UnityCatalogAssetDigester(lambda: client), client


def test_a_table_is_pinned_to_its_id_and_delta_version():
    digester, client = _digester()

    entry = digester.digest('orders', 'table', 'main.sales.orders')

    client.tables.get.assert_called_once_with('main.sales.orders', include_delta_metadata=True)
    assert entry['verifiable'] is True and entry['status'] == 'digested'
    assert entry['table_id'] == 't-1' and entry['table_type'] == 'MANAGED'
    assert entry['delta_last_update_version'] == 7
    assert entry['delta_last_commit_timestamp'] == '1765800000000'
    assert entry['schema_digest'].startswith('f1220')
    assert entry['contract_drift'] == 'not_evaluated'
    assert 'view_definition_digest' not in entry


def test_the_runtime_delta_properties_are_read_too():
    info = _info()
    info.properties = {}
    info.delta_runtime_properties_kvpairs = SimpleNamespace(
        delta_runtime_properties={'delta.lastUpdateVersion': '12'})

    entry = _digester(info)[0].digest('orders', 'table', 'main.sales.orders')

    assert entry['delta_last_update_version'] == 12


def test_a_view_definition_is_hashed():
    entry = _digester(_info(table_type='VIEW', view='SELECT 1'))[0].digest(
        'v', 'view', 'main.sales.v')

    assert entry['table_type'] == 'VIEW'
    assert entry['view_definition_digest'].startswith('f1220')


def test_the_schema_digest_follows_columns_not_row_order():
    a = [_col('id', 'bigint', False, 0), _col('x', position=1)]

    assert physical_schema_digest(a) == physical_schema_digest(list(reversed(a)))
    assert physical_schema_digest(a) != physical_schema_digest(
        [_col('id', 'bigint', False, 0), _col('x', 'int', position=1)])
    assert physical_schema_digest(a) != physical_schema_digest(
        [_col('id', 'bigint', True, 0), _col('x', position=1)])


@pytest.mark.parametrize('asset_type,identifier', [
    ('topic', 'orders.events'), ('table', 's3://bucket/orders'), ('table', 'sales.orders'),
    ('notebook', 'main.sales.nb'), ('table', ''), ('table', None),
])
def test_ports_that_are_not_unity_catalog_tables_are_kept_by_reference(asset_type, identifier):
    digester, client = _digester()

    entry = digester.digest('p', asset_type, identifier)

    assert entry['verifiable'] is False and entry['status'] == 'reference'
    client.tables.get.assert_not_called()


@pytest.mark.parametrize('error,reason', [
    (PermissionDenied('no'), 'permission_denied'),
    (NotFound('gone'), 'not_found'),
    (RuntimeError('boom'), 'lookup_failed'),
])
def test_a_failed_lookup_is_recorded_as_unavailable(error, reason):
    entry = _digester(error=error)[0].digest('orders', 'table', 'main.sales.orders')

    assert entry['status'] == 'unavailable' and entry['reason'] == reason
    assert entry['verifiable'] is False


def test_without_a_workspace_client_a_uc_asset_is_unavailable():
    entry = UnityCatalogAssetDigester().digest('orders', 'table', 'main.sales.orders')

    assert entry['reason'] == 'workspace_client_unavailable'


def test_the_full_name_accepts_backticks_and_rejects_partial_names():
    assert uc_full_name('`main`.sales.`orders`') == 'main.sales.orders'
    assert uc_full_name('main.sales') is None and uc_full_name('a..b') is None


def _sealed():
    return [UnityCatalogAssetDigester(lambda: MagicMock(**{
        'tables.get.return_value': _info()})).digest('orders', 'table', 'main.sales.orders')]


def _now(info=None, error=None):
    return lambda was: _digester(info, error)[0].digest(
        was['port'], was['asset_type'], was['asset_identifier'])


def test_an_untouched_table_has_no_drift():
    drift = compare_assets(_sealed(), _now())

    assert drift['data_drift'] == {'changed': False, 'assets': []}
    assert drift['schema_drift'] == {'changed': False, 'assets': []}


def test_a_new_commit_is_data_drift_only():
    drift = compare_assets(_sealed(), _now(_info(version='8', timestamp='1765900000000')))

    assert drift['data_drift']['assets'][0]['reason'] == 'data_changed'
    assert drift['schema_drift']['changed'] is False


def test_a_changed_column_is_schema_drift():
    changed = _info(version='8', columns=[_col('id', 'bigint', False, 0), _col('y', position=1)])

    drift = compare_assets(_sealed(), _now(changed))

    assert drift['schema_drift']['assets'][0]['reason'] == 'schema_changed'
    assert drift['data_drift']['changed'] is True


def test_a_recreated_table_is_reported_as_such():
    drift = compare_assets(_sealed(), _now(_info(table_id='t-2')))

    assert drift['data_drift']['assets'][0]['reason'] == 'table_recreated'


def test_a_table_that_cannot_be_read_now_is_unavailable_not_drifted():
    drift = compare_assets(_sealed(), _now(error=NotFound('gone')))

    assert drift['unavailable'][0]['reason'] == 'not_found'
    # Nothing could be compared: not "no drift"
    assert drift['data_drift']['changed'] is None and drift['schema_drift']['changed'] is None


def test_one_readable_table_is_still_compared_when_another_is_unavailable():
    sealed = _sealed() + [{**_sealed()[0], 'port': 'gone', 'asset_identifier': 'main.x.gone'}]
    readable = _now()

    def now(was):
        if was['port'] == 'gone':
            return _now(error=NotFound('gone'))(was)
        return readable(was)

    drift = compare_assets(sealed, now)

    assert drift['data_drift']['changed'] is False and len(drift['unavailable']) == 1


def test_nothing_digested_means_nothing_to_compare():
    sealed = [{'port': 'p', 'asset_identifier': 'x', 'status': 'reference'}]

    drift = compare_assets(sealed, _now())

    assert drift['data_drift']['changed'] is None and drift['schema_drift']['changed'] is None
