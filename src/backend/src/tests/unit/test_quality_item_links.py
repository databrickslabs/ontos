"""Quality measurements linked to the rule and the column that produced them (#898).

``quality_items`` get a nullable ``check_id`` (the rule, ``data_contract_quality_checks``)
and ``property_id`` (the column). A measurement for a column rule gets its column
from the rule; links must belong to the measured entity; a run's results become one
measurement per rule; links survive the contract saves that recreate rules and
columns.
"""
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.common.api_errors import CodedValueError
from src.controller.data_contracts_manager import DataContractsManager
from src.controller.quality_manager import QualityManager
from src.db_models.data_contracts import (
    DataContractDb,
    DataQualityCheckDb,
    SchemaObjectDb,
    SchemaPropertyDb,
)
from src.db_models.data_products import DataProductDb, OutputPortDb
from src.db_models.quality import QualityItemDb
from src.models.data_contracts_api import DataContractUpdate
from src.models.quality import CheckResult, QualityItemCreate


@pytest.fixture
def contract(db_session):
    cid = str(uuid.uuid4())
    db_session.add(DataContractDb(id=cid, name=f'orders-{uuid.uuid4().hex[:6]}', version='1.0.0',
                                  status='draft', api_version='v3.1.0'))
    db_session.flush()
    obj = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=cid, name='orders')
    db_session.add(obj)
    db_session.flush()
    col = SchemaPropertyDb(id=str(uuid.uuid4()), object_id=obj.id, name='order_id', required=True,
                           logical_type='string')
    db_session.add(col)
    db_session.flush()
    column_rule = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, property_id=col.id,
                                     name='no nulls', type='library', metric='nullValues', must_be='0',
                                     dimension='completeness')
    table_rule = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, name='rows', type='library',
                                    metric='rowCount', must_be_gt='0', dimension='coverage')
    db_session.add_all([column_rule, table_rule])
    db_session.commit()
    return {'cid': cid, 'object_id': obj.id, 'property_id': col.id,
            'column_rule': column_rule.id, 'table_rule': table_rule.id}


def _item(entity_id, entity_type='data_contract', **links):
    return QualityItemCreate(entity_id=entity_id, entity_type=entity_type, dimension='completeness',
                             source='dqx', score_percent=99.0, **links)


def _manager():
    return QualityManager()


def test_a_measurement_of_a_column_rule_gets_the_rule_and_its_column(db_session, contract):
    item = _manager().create(db_session, data=_item(contract['cid'], check_id=contract['column_rule']),
                             user_email='a@x')
    assert (item.check_id, item.property_id) == (contract['column_rule'], contract['property_id'])
    assert item.check_fingerprint and len(item.check_fingerprint) == 64
    assert (item.check_name, item.property_name) == ('no nulls', 'order_id')


def test_a_measurement_of_a_table_rule_has_no_column(db_session, contract):
    item = _manager().create(db_session, data=_item(contract['cid'], check_id=contract['table_rule']),
                             user_email='a@x')
    assert (item.check_id, item.property_id) == (contract['table_rule'], None)


def test_a_measurement_of_a_column_without_a_rule(db_session, contract):
    item = _manager().create(db_session, data=_item(contract['cid'], property_id=contract['property_id']),
                             user_email='a@x')
    assert (item.check_id, item.property_id) == (None, contract['property_id'])


def test_measurements_without_links_still_work(db_session, contract):
    item = _manager().create(db_session, data=_item(contract['cid']), user_email='a@x')
    assert (item.check_id, item.property_id, item.check_fingerprint) == (None, None, None)


@pytest.mark.parametrize('links,code', [
    ({'check_id': 'no-such-rule'}, 'quality_item_check_not_found'),
    ({'property_id': 'no-such-column'}, 'quality_item_property_not_found'),
])
def test_links_to_nothing_are_refused_with_a_code(db_session, contract, links, code):
    with pytest.raises(CodedValueError) as err:
        _manager().create(db_session, data=_item(contract['cid'], **links), user_email='a@x')
    assert err.value.code == code


def test_a_column_that_is_not_the_rule_column_is_refused(db_session, contract):
    with pytest.raises(CodedValueError) as err:
        _manager().create(db_session, data=_item(contract['cid'], check_id=contract['table_rule'],
                                                 property_id=contract['property_id']), user_email='a@x')
    assert err.value.code == 'quality_item_property_mismatch'


def test_a_rule_of_another_contract_is_refused(db_session, contract):
    other = str(uuid.uuid4())
    db_session.add(DataContractDb(id=other, name='other', version='1.0.0', status='draft'))
    db_session.commit()
    with pytest.raises(CodedValueError) as err:
        _manager().create(db_session, data=_item(other, check_id=contract['column_rule']), user_email='a@x')
    assert err.value.code == 'quality_item_link_other_entity'


def test_a_product_measures_the_rules_of_its_contracts(db_session, contract):
    pid = str(uuid.uuid4())
    db_session.add(DataProductDb(id=pid, name='p', version='1.0.0', status='draft'))
    db_session.flush()
    db_session.add(OutputPortDb(id=str(uuid.uuid4()), product_id=pid, name='out', version='1.0.0',
                                contract_id=contract['cid']))
    db_session.commit()
    item = _manager().create(db_session, data=_item(pid, 'data_product', check_id=contract['column_rule']),
                             user_email='a@x')
    assert item.property_id == contract['property_id']


def test_assets_and_domains_take_no_rule_links(db_session, contract):
    with pytest.raises(CodedValueError) as err:
        _manager().create(db_session, data=_item(str(uuid.uuid4()), 'asset', check_id=contract['column_rule']),
                          user_email='a@x')
    assert err.value.code == 'quality_item_link_not_supported'


def test_an_update_checks_the_links_too(db_session, contract):
    from src.models.quality import QualityItemUpdate
    item = _manager().create(db_session, data=_item(contract['cid']), user_email='a@x')
    updated = _manager().update(db_session, id=str(item.id),
                                data=QualityItemUpdate(check_id=contract['column_rule']), user_email='a@x')
    assert updated.property_id == contract['property_id']
    with pytest.raises(CodedValueError):
        _manager().update(db_session, id=str(item.id), data=QualityItemUpdate(check_id='nope'), user_email='a@x')


def test_a_property_level_dqx_run_yields_measurements_with_rule_and_column(db_session, contract):
    measured = datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc)
    items = _manager().record_check_results(
        db_session, contract_id=contract['cid'], source='dqx', measured_at=measured,
        results=[CheckResult(check_id=contract['column_rule'], checks_passed=990, checks_total=1000),
                 CheckResult(check_id=contract['table_rule'], passed=True)],
        user_email='job@x')

    by_rule = {i.check_id: i for i in items}
    column = by_rule[contract['column_rule']]
    assert column.check_id is not None and column.property_id == contract['property_id']
    assert (column.dimension, column.source, column.score_percent) == ('completeness', 'dqx', 99.0)
    assert column.measured_at.replace(tzinfo=None) == measured.replace(tzinfo=None)  # SQLite drops the zone
    assert by_rule[contract['table_rule']].score_percent == 100.0
    assert by_rule[contract['table_rule']].dimension == 'coverage'


def test_a_run_result_can_name_its_rule_by_fingerprint(db_session, contract):
    fingerprint = _manager().create(
        db_session, data=_item(contract['cid'], check_id=contract['column_rule']),
        user_email='a@x').check_fingerprint
    (item,) = _manager().record_check_results(
        db_session, contract_id=contract['cid'], source='dqx', measured_at=None,
        results=[CheckResult(fingerprint=fingerprint, passed=False)], user_email='job@x')
    assert (item.check_id, item.score_percent) == (contract['column_rule'], 0.0)


def test_a_run_result_for_an_unknown_rule_is_refused(db_session, contract):
    with pytest.raises(CodedValueError) as err:
        _manager().record_check_results(
            db_session, contract_id=contract['cid'], source='dqx', measured_at=None,
            results=[CheckResult(check_id='nope', passed=True)], user_email='job@x')
    assert err.value.code == 'quality_item_check_not_found'


def _links(db_session):
    db_session.expire_all()
    return [(i.check_id, i.property_id) for i in db_session.query(QualityItemDb).all()]


def _current(db_session, cid):
    check = (db_session.query(DataQualityCheckDb).join(SchemaObjectDb, DataQualityCheckDb.object_id == SchemaObjectDb.id)
             .filter(SchemaObjectDb.contract_id == cid, DataQualityCheckDb.name == 'no nulls').one())
    return check.id, check.property_id


def test_links_survive_an_editor_schema_save_that_recreates_rules_and_columns(db_session, contract):
    _manager().create(db_session, data=_item(contract['cid'], check_id=contract['column_rule']), user_email='a@x')
    _manager().create(db_session, data=_item(contract['cid'], property_id=contract['property_id']), user_email='a@x')

    DataContractsManager(data_dir=Path('/tmp')).update_contract_with_relations(
        db_session, contract['cid'], DataContractUpdate(schema=[{
            'name': 'orders', 'properties': [{'name': 'order_id', 'logicalType': 'string', 'required': True}],
        }]), current_user='a@x')

    check_id, property_id = _current(db_session, contract['cid'])
    assert property_id != contract['property_id']  # the editor recreated the column
    assert sorted(_links(db_session), key=str) == sorted([(check_id, property_id), (None, property_id)], key=str)


def test_links_survive_a_page_save_of_the_rule_list(db_session, contract):
    manager = DataContractsManager(data_dir=Path('/tmp'))
    _manager().create(db_session, data=_item(contract['cid'], check_id=contract['column_rule']), user_email='a@x')
    rules = manager._build_contract_api_model(db_session, db_session.get(DataContractDb, contract['cid'])).quality_rules

    manager.update_contract_with_relations(
        db_session, contract['cid'],
        DataContractUpdate(qualityRules=[r.model_dump() for r in rules]), current_user='a@x')

    assert _links(db_session) == [(contract['column_rule'], contract['property_id'])]


def test_a_deleted_rule_leaves_the_measurement_without_a_rule(db_session, contract):
    manager = DataContractsManager(data_dir=Path('/tmp'))
    _manager().create(db_session, data=_item(contract['cid'], check_id=contract['column_rule']), user_email='a@x')
    rules = manager._build_contract_api_model(db_session, db_session.get(DataContractDb, contract['cid'])).quality_rules

    manager.update_contract_with_relations(
        db_session, contract['cid'],
        DataContractUpdate(qualityRules=[r.model_dump() for r in rules if r.name != 'no nulls']),
        current_user='a@x')

    # the measurement stays (history); its column still exists
    assert _links(db_session) == [(None, contract['property_id'])]
