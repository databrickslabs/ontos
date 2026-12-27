"""Quality measurements per run through the API (#1102).

``POST /api/entities/{type}/{id}/quality-items`` with an ``external_run_id``:
201 for a new row, 200 (no new row) for a re-post of the run or a newer run of
the source; the summary keeps every source; a change that would give a run a
second row is a coded 409.
"""
import uuid

import pytest

from src.db_models.data_contracts import DataContractDb
from src.db_models.quality import QualityItemDb


@pytest.fixture
def contract_id(db_session):
    db_session.connection().begin_nested()
    cid = str(uuid.uuid4())
    db_session.add(DataContractDb(id=cid, name=f'runs-{uuid.uuid4().hex[:6]}', version='1.0.0', status='active'))
    db_session.commit()
    return cid


def _post(client, cid, **fields):
    body = {'entity_type': 'data_contract', 'entity_id': cid, 'dimension': 'completeness',
            'source': 'dqx', 'score_percent': 90.0, **fields}
    return client.post(f'/api/entities/data_contract/{cid}/quality-items', json=body)


def _count(db_session, cid):
    db_session.expire_all()
    count = db_session.query(QualityItemDb).filter_by(entity_id=cid).count()
    db_session.commit()
    return count


def test_a_run_posted_twice_is_one_row(client, db_session, contract_id):
    first = _post(client, contract_id, external_run_id='run-1', measured_at='2026-12-20T06:00:00Z')
    again = _post(client, contract_id, external_run_id='run-1', measured_at='2026-12-20T06:00:00Z')

    assert (first.status_code, again.status_code) == (201, 200), again.text
    assert again.json()['id'] == first.json()['id']
    assert _count(db_session, contract_id) == 1


def test_a_newer_run_updates_in_place(client, db_session, contract_id):
    first = _post(client, contract_id, external_run_id='run-1', measured_at='2026-12-20T06:00:00Z')
    newer = _post(client, contract_id, external_run_id='run-2', score_percent=95.0,
                  measured_at='2026-12-21T06:00:00Z')

    assert newer.status_code == 200, newer.text
    assert (newer.json()['id'], newer.json()['external_run_id'], newer.json()['score_percent']) == \
        (first.json()['id'], 'run-2', 95.0)
    assert _count(db_session, contract_id) == 1


def test_manual_items_are_still_appended(client, db_session, contract_id):
    assert [_post(client, contract_id, source='manual').status_code for _ in range(2)] == [201, 201]
    assert _count(db_session, contract_id) == 2


def test_the_summary_keeps_every_source(client, db_session, contract_id):
    _post(client, contract_id, source='dqx', score_percent=90.0, external_run_id='r',
          measured_at='2026-12-20T06:00:00Z')
    _post(client, contract_id, source='dbt', score_percent=70.0, external_run_id='r',
          measured_at='2026-12-20T07:00:00Z')

    summary = client.get(f'/api/entities/data_contract/{contract_id}/quality-items/summary').json()

    assert summary['by_source'] == {'dqx': 90.0, 'dbt': 70.0}
    assert summary['by_dimension'] == {'completeness': 80.0}


def test_a_second_row_of_a_run_is_a_coded_409(client, db_session, contract_id):
    _post(client, contract_id, external_run_id='run-1')
    other = _post(client, contract_id, external_run_id='run-1', dimension='accuracy').json()

    response = client.put(f'/api/quality-items/{other["id"]}', json={'dimension': 'completeness'})

    assert response.status_code == 409, response.text
    assert response.json()['detail']['code'] == 'quality_item_run_duplicate'


def test_a_run_id_is_not_empty(client, contract_id):
    assert _post(client, contract_id, external_run_id='').status_code == 422


# ── a run's results for the contract's rules ────────────────────────────────

@pytest.fixture
def rule_id(db_session, contract_id):
    from src.db_models.data_contracts import DataQualityCheckDb, SchemaObjectDb
    obj = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=contract_id, name='orders')
    db_session.add(obj)
    db_session.flush()
    rule = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, name='rows', type='library',
                              metric='rowCount', must_be_gt='0', dimension='coverage')
    db_session.add(rule)
    db_session.commit()
    return rule.id


def _results(client, cid, results, run_id='run-1'):
    return client.post(f'/api/data-contracts/{cid}/quality-results', json={
        'source': 'dqx', 'external_run_id': run_id, 'measured_at': '2026-12-20T06:00:00Z', 'results': results})


def test_a_run_of_results_answers_201_then_200(client, db_session, contract_id, rule_id):
    first = _results(client, contract_id, [{'check_id': rule_id, 'score_percent': 90.0}])
    again = _results(client, contract_id, [{'check_id': rule_id, 'score_percent': 90.0}])
    newer = _results(client, contract_id, [{'check_id': rule_id, 'score_percent': 95.0}], run_id='run-2')

    assert (first.status_code, again.status_code, newer.status_code) == (201, 200, 200), newer.text
    assert again.json()[0]['id'] == first.json()[0]['id'] == newer.json()[0]['id']
    assert _count(db_session, contract_id) == 1


def test_a_run_with_two_results_for_one_rule_is_a_coded_400(client, db_session, contract_id, rule_id):
    response = _results(client, contract_id, [{'check_id': rule_id, 'score_percent': 90.0},
                                              {'check_id': rule_id, 'score_percent': 10.0}])

    assert response.status_code == 400, response.text
    assert response.json()['detail']['code'] == 'quality_result_check_duplicate'
    assert response.json()['detail']['params'] == {'first': 1, 'second': 2}
    assert _count(db_session, contract_id) == 0
