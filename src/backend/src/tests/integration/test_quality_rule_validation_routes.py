"""Quality rules through the contract API (#1101): origin, coded refusals, and
``GET /api/data-contracts/{id}/quality-rules/validation`` (unknown rule names
and conflicts between sources).
"""
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.data_contracts import (
    DataContractDb,
    DataQualityCheckDb,
    SchemaObjectDb,
    SchemaPropertyDb,
)
from src.models.users import UserInfo


@pytest.fixture
def contract(db_session):
    """A draft contract with one table and a required and a nullable column."""
    db_session.connection().begin_nested()
    cid = str(uuid.uuid4())
    db_session.add(DataContractDb(id=cid, name=f'orders-{uuid.uuid4().hex[:6]}', version='1.0.0',
                                  status='draft', api_version='v3.1.0'))
    db_session.flush()
    obj = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=cid, name='orders')
    db_session.add(obj)
    db_session.flush()
    required = SchemaPropertyDb(id=str(uuid.uuid4()), object_id=obj.id, name='order_id', required=True)
    nullable = SchemaPropertyDb(id=str(uuid.uuid4()), object_id=obj.id, name='note', required=False)
    db_session.add_all([required, nullable])
    db_session.commit()
    return {'cid': cid, 'object_id': obj.id, 'required': required.id, 'nullable': nullable.id}


def _add(db_session, contract, **fields):
    check = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=contract['object_id'], **fields)
    db_session.add(check)
    db_session.commit()
    return check.id


def _validation(client, cid):
    response = client.get(f'/api/data-contracts/{cid}/quality-rules/validation')
    assert response.status_code == 200, response.text
    return response.json()


def test_unknown_rule_names_are_listed(client, db_session, contract):
    unknown = _add(db_session, contract, name='positive', type='library', rule='amount > 0')
    _add(db_session, contract, name='rows', type='library', metric='rowCount', must_be_gt='0')
    _add(db_session, contract, name='legacy', type='library', rule='notNull',
         property_id=contract['required'], metric='nullValues')

    body = _validation(client, contract['cid'])

    assert [(u['check_id'], u['rule'], u['status']) for u in body['unknown_rules']] == \
        [(unknown, 'amount > 0', 'unknown')]
    assert body['unknown_rules'][0]['schema_object'] == 'orders'


def test_conflicting_thresholds_on_one_column_are_listed_and_the_contract_wins(client, db_session, contract):
    mine = _add(db_session, contract, name='no nulls', type='library', metric='nullValues', must_be='0',
                property_id=contract['nullable'], origin='contract')
    theirs = _add(db_session, contract, name='few nulls', type='library', metric='nullValues',
                  must_be_le='5', property_id=contract['nullable'], origin='ontology')

    body = _validation(client, contract['cid'])

    threshold = [c for c in body['conflicts'] if c['kind'] == 'threshold']
    assert len(threshold) == 1
    assert {c['check_id'] for c in threshold[0]['checks']} == {mine, theirs}
    assert {c['origin'] for c in threshold[0]['checks']} == {'contract', 'ontology'}
    assert threshold[0]['winner_check_ids'] == [mine]
    assert threshold[0]['property'] == 'note'


def test_required_in_the_contract_and_nullable_in_the_ontology_is_listed(client, db_session, contract):
    _add(db_session, contract, name='sh nulls ok', type='library', metric='nullValues', must_be_le='10',
         property_id=contract['required'], origin='ontology')

    body = _validation(client, contract['cid'])

    (conflict,) = body['conflicts']
    assert conflict['kind'] == 'required_nullable'
    assert conflict['contract_required'] is True
    assert conflict['property'] == 'order_id'


def test_a_rule_saved_through_the_page_gets_the_contract_origin(client, contract):
    response = client.put(f"/api/data-contracts/{contract['cid']}", json={
        'qualityRules': [{'name': 'rows', 'type': 'library', 'metric': 'rowCount', 'must_be_gt': '0'}],
    })
    assert response.status_code == 200, response.text

    rules = client.get(f"/api/data-contracts/{contract['cid']}").json()['qualityRules']
    assert [(r['name'], r['origin'], r['metric'], r['rule_status']) for r in rules] == \
        [('rows', 'contract', 'rowCount', 'metric')]


def test_a_saved_rule_keeps_the_origin_and_arguments_it_was_read_with(client, contract):
    rule = {'name': 'units', 'type': 'library', 'metric': 'invalidValues', 'origin': 'ontology',
            'arguments': {'validValues': ['kg', 'lb']}, 'must_be': '0'}
    assert client.put(f"/api/data-contracts/{contract['cid']}", json={'qualityRules': [rule]}).status_code == 200
    (stored,) = client.get(f"/api/data-contracts/{contract['cid']}").json()['qualityRules']

    # the page sends back what it read (plus its edits)
    resend = {**stored, 'severity': 'warning'}
    assert client.put(f"/api/data-contracts/{contract['cid']}", json={'qualityRules': [resend]}).status_code == 200

    (again,) = client.get(f"/api/data-contracts/{contract['cid']}").json()['qualityRules']
    assert (again['origin'], again['arguments'], again['severity']) == \
        ('ontology', {'validValues': ['kg', 'lb']}, 'warning')
    assert again['fingerprint'] == stored['fingerprint']


def test_an_unknown_origin_is_refused_with_a_code(client, contract):
    response = client.put(f"/api/data-contracts/{contract['cid']}", json={
        'qualityRules': [{'name': 'rows', 'type': 'library', 'metric': 'rowCount', 'origin': 'robot'}],
    })
    assert response.status_code == 400
    assert response.json()['detail']['code'] == 'quality_rule_origin_invalid'


def test_the_validation_of_a_missing_contract_is_404(client):
    response = client.get(f'/api/data-contracts/{uuid.uuid4()}/quality-rules/validation')
    assert response.status_code == 404


def test_the_validation_needs_read_access_to_contracts(client, contract):
    async def _nobody():
        return UserInfo(username='nobody@example.com', email='nobody@example.com',
                        user='nobody@example.com', ip='127.0.0.1', groups=['no-such-group'])

    saved = app.dependency_overrides.get(get_user_details_from_sdk)
    app.dependency_overrides[get_user_details_from_sdk] = _nobody
    try:
        response = client.get(f"/api/data-contracts/{contract['cid']}/quality-rules/validation")
    finally:
        app.dependency_overrides[get_user_details_from_sdk] = saved
    assert response.status_code == 403


def test_a_schema_save_from_the_editor_keeps_the_rule_origin(client, db_session, contract):
    """The editor sends the schema without its checks; the recreated checks are
    taken from the stored contract and keep their origin."""
    _add(db_session, contract, name='sh', type='library', metric='nullValues', must_be='0',
         property_id=contract['required'], origin='ontology')

    response = client.put(f"/api/data-contracts/{contract['cid']}", json={
        'schema': [{'name': 'orders', 'properties': [
            {'name': 'order_id', 'logicalType': 'string', 'required': True},
            {'name': 'note', 'logicalType': 'string'},
        ]}],
    })
    assert response.status_code == 200, response.text

    rules = client.get(f"/api/data-contracts/{contract['cid']}").json()['qualityRules']
    assert [(r['name'], r['origin'], r['property']) for r in rules] == [('sh', 'ontology', 'order_id')]


def test_arguments_that_are_not_an_object_are_refused_with_a_code(client, contract):
    response = client.put(f"/api/data-contracts/{contract['cid']}", json={
        'qualityRules': [{'name': 'units', 'type': 'library', 'metric': 'invalidValues', 'arguments': ['kg']}],
    })
    assert response.status_code == 400
    assert response.json()['detail']['code'] == 'quality_rule_arguments_invalid'


def test_saving_the_list_the_page_read_keeps_each_rule_on_its_target_and_its_id(client, db_session, contract):
    """The page reads every rule of the contract (table and column rules) and
    saves the whole list back. Column rules stayed and came back as table rules
    too, so every save duplicated them."""
    column = _add(db_session, contract, name='no nulls', type='library', metric='nullValues', must_be='0',
                  property_id=contract['required'])
    table = _add(db_session, contract, name='rows', type='library', metric='rowCount', must_be_gt='0')
    url = f"/api/data-contracts/{contract['cid']}"

    read = client.get(url).json()['qualityRules']
    added = {'name': 'more rows', 'type': 'library', 'metric': 'rowCount', 'must_be_gt': '10'}
    assert client.put(url, json={'qualityRules': [*read, added]}).status_code == 200

    rules = client.get(url).json()['qualityRules']
    assert sorted((r['name'], r['schema_object'], r['property']) for r in rules) == [
        ('more rows', 'orders', None), ('no nulls', 'orders', 'order_id'), ('rows', 'orders', None)]
    ids = {r['name']: r['check_id'] for r in rules}
    assert (ids['no nulls'], ids['rows']) == (column, table)

    # deleting a column rule on the page deletes it
    kept = [r for r in rules if r['name'] != 'no nulls']
    assert client.put(url, json={'qualityRules': kept}).status_code == 200
    assert sorted(r['name'] for r in client.get(url).json()['qualityRules']) == ['more rows', 'rows']


def test_a_list_without_targets_still_replaces_only_the_table_rules(client, db_session, contract):
    _add(db_session, contract, name='no nulls', type='library', metric='nullValues', must_be='0',
         property_id=contract['required'])
    url = f"/api/data-contracts/{contract['cid']}"
    assert client.put(url, json={'qualityRules': [
        {'name': 'rows', 'type': 'library', 'metric': 'rowCount', 'must_be_gt': '0'}]}).status_code == 200
    assert sorted((r['name'], r['property']) for r in client.get(url).json()['qualityRules']) == [
        ('no nulls', 'order_id'), ('rows', None)]


def test_deleting_the_last_rule_on_the_page_deletes_column_rules_too(client, db_session, contract):
    _add(db_session, contract, name='no nulls', type='library', metric='nullValues', must_be='0',
         property_id=contract['required'])
    url = f"/api/data-contracts/{contract['cid']}"
    assert client.put(url, json={'qualityRules': []}).status_code == 200
    assert client.get(url).json()['qualityRules'] == []


def test_a_page_save_keeps_the_stable_id_and_not_between_operators(client, db_session, contract):
    _add(db_session, contract, name='range', type='library', metric='invalidValues', stable_id='q-range',
         must_not_between_min='5', must_not_between_max='9', property_id=contract['required'])
    url = f"/api/data-contracts/{contract['cid']}"
    read = client.get(url).json()['qualityRules']
    assert client.put(url, json={'qualityRules': read}).status_code == 200
    row = db_session.query(DataQualityCheckDb).filter_by(name='range').one()
    db_session.refresh(row)
    assert (row.stable_id, row.must_not_between_min, row.must_not_between_max) == ('q-range', '5', '9')


def test_an_editor_save_of_a_v30_contract_keeps_metric_legacy_name_and_arguments(client, db_session, contract):
    db_session.get(DataContractDb, contract['cid']).api_version = 'v3.0.2'
    db_session.commit()
    _add(db_session, contract, name='units', type='library', rule='unique', metric='invalidValues',
         arguments='{"validValues": ["kg"]}', property_id=contract['required'], origin='ontology')
    response = client.put(f"/api/data-contracts/{contract['cid']}", json={
        'schema': [{'name': 'orders', 'properties': [
            {'name': 'order_id', 'logicalType': 'string', 'required': True},
            {'name': 'note', 'logicalType': 'string'},
        ]}],
    })
    assert response.status_code == 200, response.text
    (rule,) = client.get(f"/api/data-contracts/{contract['cid']}").json()['qualityRules']
    assert (rule['metric'], rule['rule'], rule['arguments'], rule['origin']) == \
        ('invalidValues', 'unique', {'validValues': ['kg']}, 'ontology')


# ── rules DQX can't run (#2235) ─────────────────────────────────────────────

def test_rules_dqx_cannot_run_are_listed_with_the_code_of_the_reason(client, db_session, contract):
    _add(db_session, contract, name='rows', type='library', metric='rowCount', must_be_gt='0')
    _add(db_session, contract, name='no nulls', type='library', metric='nullValues', must_be='0',
         property_id=contract['required'])
    text = _add(db_session, contract, name='be nice', type='text', description='be nice')
    legacy = _add(db_session, contract, name='sides', type='library', rule='enumValues', must_be='BUY,SELL',
                  property_id=contract['nullable'])
    no_threshold = _add(db_session, contract, name='unique', type='library', rule='unique',
                        metric='duplicateValues', property_id=contract['required'])
    unknown = _add(db_session, contract, name='positive', type='library', rule='amount > 0', must_be='0')

    body = _validation(client, contract['cid'])

    listed = {(x['check_id'], x['code'], x['property']) for x in body['not_executable']}
    assert listed == {
        (text, 'dqx_rule_text', None),
        (legacy, 'dqx_metric_legacy', 'note'),
        (no_threshold, 'dqx_threshold_missing', 'order_id'),
    }
    # an unknown name is listed once, under unknown_rules
    assert [u['check_id'] for u in body['unknown_rules']] == [unknown]
    by_id = {x['check_id']: x for x in body['not_executable']}
    assert by_id[legacy]['params'] == {'rule': 'enumValues'}
    assert by_id[legacy]['schema_object'] == 'orders'
    assert by_id[legacy]['name'] == 'sides'


def test_a_contract_whose_rules_all_run_lists_none(client, db_session, contract):
    _add(db_session, contract, name='rows', type='library', metric='rowCount', must_be_ge='1')
    assert _validation(client, contract['cid'])['not_executable'] == []
