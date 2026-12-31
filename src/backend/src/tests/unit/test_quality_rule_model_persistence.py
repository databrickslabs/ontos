"""The quality rule model through import, storage, the API model and export (#1101).

ODCS v3.1.0 and v3.2.0 library rules carry ``metric`` and ``arguments``; Ontos
stored ``metric`` in the free-text ``rule`` column and dropped ``arguments``.
Rules also get an ``origin`` and a fingerprint.
"""
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import (
    DataContractDb,
    DataProfilingRunDb,
    DataQualityCheckDb,
    SuggestedQualityCheckDb,
)
from src.utils import quality_rule_model as qrm

VALID_VALUES = {'validValues': ['kg', 'lb', 'g']}
REFERENCE = {'referenceTable': 'main.ref.countries', 'referenceColumn': 'iso_code'}


def _manager():
    return DataContractsManager(data_dir=Path('/tmp'))


def _odcs(api_version, column_quality, object_quality=None):
    return {
        'apiVersion': api_version, 'kind': 'DataContract', 'id': str(uuid.uuid4()),
        'name': f'orders-{uuid.uuid4().hex[:6]}', 'version': '1.0.0', 'status': 'draft',
        'schema': [{
            'name': 'orders',
            'quality': object_quality or [],
            'properties': [{'name': 'unit', 'logicalType': 'string', 'quality': column_quality}],
        }],
    }


def _import_and_export(db_session, doc):
    manager = _manager()
    contract = manager.create_from_upload(db_session, doc, current_user='alice')
    db_session.commit()
    db_session.expire_all()
    exported = manager.build_odcs_from_db(db_session.get(DataContractDb, contract.id), db_session)
    return contract.id, exported


def _column_quality(doc):
    return doc['schema'][0]['properties'][0]['quality']


@pytest.mark.parametrize('api_version', ['v3.1.0', 'v3.2.0'])
@pytest.mark.parametrize('metric', qrm.ODCS_METRICS)
def test_a_rule_with_each_metric_round_trips_unchanged(db_session: Session, api_version, metric):
    rule = {'id': f'q-{metric}', 'name': f'{metric} check', 'type': 'library',
            'metric': metric, 'mustBe': 0, 'dimension': 'completeness', 'severity': 'error'}

    _, exported = _import_and_export(db_session, _odcs(api_version, [dict(rule)]))

    assert _column_quality(exported) == [rule]


@pytest.mark.parametrize('api_version', ['v3.1.0', 'v3.2.0'])
@pytest.mark.parametrize('arguments', [VALID_VALUES, REFERENCE], ids=['valid-values', 'reference'])
def test_a_rule_with_arguments_round_trips_unchanged(db_session: Session, api_version, arguments):
    rule = {'id': 'q-args', 'type': 'library', 'metric': 'invalidValues',
            'arguments': arguments, 'mustBe': 0}

    cid, exported = _import_and_export(db_session, _odcs(api_version, [dict(rule)]))

    assert _column_quality(exported) == [rule]
    row = db_session.query(DataQualityCheckDb).filter_by(stable_id='q-args').one()
    assert row.metric == 'invalidValues'
    assert json.loads(row.arguments) == arguments


def test_metric_is_stored_as_metric_not_as_the_rule(db_session: Session):
    _import_and_export(db_session, _odcs('v3.1.0', [{'id': 'q', 'type': 'library',
                                                      'metric': 'nullValues', 'mustBe': 0}]))
    row = db_session.query(DataQualityCheckDb).filter_by(stable_id='q').one()
    assert (row.metric, row.rule) == ('nullValues', None)


def test_a_legacy_v30_rule_keeps_its_name_and_gets_its_metric(db_session: Session):
    rule = {'id': 'q', 'type': 'library', 'rule': 'nullCheck', 'mustBe': 0}

    cid, exported = _import_and_export(db_session, _odcs('v3.0.2', [dict(rule)]))

    assert _column_quality(exported) == [rule]  # v3.0.x: as it came
    row = db_session.query(DataQualityCheckDb).filter_by(stable_id='q').one()
    assert (row.rule, row.metric) == ('nullCheck', 'nullValues')


def test_a_legacy_rule_goes_out_as_its_metric_from_v31_on(db_session: Session):
    # what the rule form and the demo data store: a free-text name, no metric
    _, exported = _import_and_export(db_session, _odcs('v3.1.0', [
        {'id': 'q', 'type': 'library', 'rule': 'notNull', 'mustBe': 0}]))
    (rule,) = _column_quality(exported)
    assert rule['metric'] == 'nullValues' and 'rule' not in rule


def test_imported_rules_have_the_contract_origin(db_session: Session):
    _import_and_export(db_session, _odcs('v3.1.0', [{'id': 'q', 'type': 'library',
                                                      'metric': 'rowCount', 'mustBeGreaterThan': 0}]))
    row = db_session.query(DataQualityCheckDb).filter_by(stable_id='q').one()
    assert row.origin == 'contract'


def test_the_api_model_carries_metric_arguments_origin_status_and_fingerprint(db_session: Session):
    manager = _manager()
    contract = manager.create_from_upload(db_session, _odcs('v3.1.0', [
        {'id': 'q-args', 'type': 'library', 'metric': 'invalidValues', 'arguments': VALID_VALUES, 'mustBe': 0},
        {'id': 'q-legacy', 'type': 'library', 'rule': 'unique', 'mustBe': 0},
        {'id': 'q-unknown', 'type': 'library', 'rule': 'amount is positive'},
        {'id': 'q-enum', 'type': 'library', 'rule': 'enumValues', 'mustBe': 'a,b'},
    ]), current_user='alice')
    db_session.commit()

    api = manager._build_contract_api_model(db_session, db_session.get(DataContractDb, contract.id))

    rules = {r.rule or r.metric: r for r in api.quality_rules}
    assert rules['invalidValues'].arguments == VALID_VALUES
    assert rules['invalidValues'].rule_status == 'metric'
    assert (rules['unique'].metric, rules['unique'].rule_status) == ('duplicateValues', 'alias')
    assert rules['amount is positive'].rule_status == 'unknown'
    assert (rules['enumValues'].metric, rules['enumValues'].rule_status) == (None, 'legacy')
    assert all(r.origin == 'contract' for r in api.quality_rules)
    assert all(r.fingerprint and len(r.fingerprint) == 64 for r in api.quality_rules)
    assert {r.schema_object for r in api.quality_rules} == {'orders'}
    assert {r.property for r in api.quality_rules} == {'unit'}


def test_an_accepted_suggestion_keeps_the_suggestion_origin(db_session: Session):
    manager = _manager()
    contract = manager.create_from_upload(db_session, _odcs('v3.1.0', []), current_user='alice')
    db_session.commit()
    run = DataProfilingRunDb(id=str(uuid.uuid4()), contract_id=contract.id, source='dqx',
                             status='completed')
    suggestion = SuggestedQualityCheckDb(
        id=str(uuid.uuid4()), profile_run_id=run.id, contract_id=contract.id, source='dqx',
        schema_name='orders', property_name='unit', status='pending', name='is_not_null',
        type='library', rule='unit IS NOT NULL', dimension='completeness', severity='error')
    db_session.add_all([run, suggestion])
    db_session.commit()

    manager.accept_suggestions(db_session, contract.id, [suggestion.id], bump_version=None,
                               current_user='alice', audit_manager=None)

    row = db_session.query(DataQualityCheckDb).filter_by(name='is_not_null').one()
    assert row.origin == 'suggestion'
    assert row.metric == 'nullValues'  # the DQX function name, through the alias table


def test_a_new_version_keeps_the_origin_metric_and_arguments(db_session: Session):
    manager = _manager()
    contract = manager.create_from_upload(db_session, _odcs('v3.1.0', [
        {'id': 'q', 'type': 'library', 'metric': 'invalidValues', 'arguments': REFERENCE, 'mustBe': 0}]),
        current_user='alice')
    db_session.commit()
    row = db_session.query(DataQualityCheckDb).filter_by(stable_id='q').one()
    row.origin = 'ontology'
    db_session.commit()

    new = manager.clone_contract_for_new_version(
        db=db_session, contract_id=contract.id, new_version='1.1.0',
        change_summary='next', current_user='alice')

    copy = (db_session.query(DataQualityCheckDb).join(DataQualityCheckDb.schema_object)
            .filter_by(contract_id=new.id).one())
    assert (copy.origin, copy.metric, json.loads(copy.arguments)) == ('ontology', 'invalidValues', REFERENCE)
