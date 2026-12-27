"""Running a contract's authored quality rules end to end (#2236).

* ``POST /api/data-contracts/{id}/quality-runs`` starts the Data Quality Checks
  job for the contract (write access to contracts, as profiling; readers 403) and
  refuses with codes: no rule DQX can run, a run in progress, no job, the job not
  enabled, the job not started;
* in the job, ``execute_run`` runs the translated rules with an executor, writes
  one result per rule and one measurement per rule (linked to the rule and its
  column, ``external_run_id`` = the job run id); the same job run again changes
  nothing; on the schedule a run per contract is created once;
* ``GET .../quality-runs`` ends a run whose job run failed, was cancelled or
  deleted (as profiling runs, #72).

The executor is a fake: DQX itself runs in the job (see ``test_dq_executor``).
"""
import dataclasses
import uuid
from datetime import timedelta

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.common.timestamps import utc_now
from src.controller import quality_check_runs as runs
from src.controller.dq_executor import RuleOutcome
from src.db_models.data_contracts import (
    DataContractDb,
    DataQualityCheckDb,
    SchemaObjectDb,
    SchemaPropertyDb,
)
from src.db_models.data_quality_checks import DataQualityCheckResultDb, DataQualityCheckRunDb
from src.db_models.quality import QualityItemDb
from src.db_models.workflow_installations import WorkflowInstallationDb
from src.models.users import UserInfo


class FakeJobs:
    """JobsManager: run_job answers a job run id; get_job_status a state per run."""

    def __init__(self, fail_start=False):
        self.started = []
        self.states = {}
        self.fail_start = fail_start

    def run_job(self, job_id, job_name=None, job_parameters=None, workflow_id=None):
        if self.fail_start:
            raise ValueError('default auth: cannot configure default credentials')
        self.started.append({'job_id': job_id, 'workflow_id': workflow_id, 'params': dict(job_parameters or {})})
        return 900 + len(self.started)

    def get_job_status(self, run_id, raise_errors=False):
        state = self.states.get(int(run_id), ('RUNNING', None))
        if isinstance(state, Exception):
            raise state
        return {'run_id': run_id, 'life_cycle_state': state[0], 'result_state': state[1]}


class FakeExecutor:
    """Fails the rules named in ``failing`` on 2 of 10 rows."""

    source = 'dqx'

    def __init__(self, failing=()):
        self.failing = set(failing)
        self.tables = []

    def run_table(self, table, rules):
        self.tables.append((table, sorted(r.check_id for r in rules)))
        return [RuleOutcome(check_id=r.check_id, fingerprint=r.fingerprint, table=table, kind='rule',
                            total_rows=10, failed_rows=2 if r.check_id in self.failing else 0) for r in rules]


@pytest.fixture
def jobs():
    fake = FakeJobs()
    saved = getattr(app.state, 'jobs_manager', None)
    app.state.jobs_manager = fake
    yield fake
    app.state.jobs_manager = saved


@pytest.fixture
def contract(db_session):
    """An active contract, table ``orders`` (main.sales.orders) with a column
    ``order_id`` (physical ``id``): two rules DQX can run, one text rule."""
    db_session.connection().begin_nested()
    cid = str(uuid.uuid4())
    db_session.add(DataContractDb(id=cid, name=f'runs-{uuid.uuid4().hex[:6]}', version='1.0.0',
                                  status='active', api_version='v3.1.0'))
    db_session.flush()
    obj = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=cid, name='orders', physical_name='main.sales.orders')
    db_session.add(obj)
    db_session.flush()
    prop = SchemaPropertyDb(id=str(uuid.uuid4()), object_id=obj.id, name='order_id', physical_name='id',
                            required=True)
    db_session.add(prop)
    db_session.flush()
    nulls = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, property_id=prop.id, name='no nulls',
                               type='library', metric='nullValues', must_be='0', dimension='completeness')
    rows = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, name='rows', type='library',
                              metric='rowCount', must_be_ge='1')
    text = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, name='be nice', type='text',
                              description='be nice')
    db_session.add_all([nulls, rows, text])
    db_session.add(WorkflowInstallationDb(id=str(uuid.uuid4()), workflow_id=runs.WORKFLOW_ID,
                                          name='Data Quality Checks', job_id=4242, status='installed'))
    db_session.commit()
    return {'cid': cid, 'object_id': obj.id, 'property_id': prop.id, 'nulls': nulls.id, 'rows': rows.id,
            'text': text.id}


def _as(groups):
    async def user():
        return UserInfo(username='someone@example.com', email='someone@example.com',
                        user='someone@example.com', ip='127.0.0.1', groups=groups)
    return user


def _start(client, cid):
    return client.post(f'/api/data-contracts/{cid}/quality-runs')


def _runs(client, cid):
    response = client.get(f'/api/data-contracts/{cid}/quality-runs')
    assert response.status_code == 200, response.text
    return response.json()


def _code(response):
    return response.json()['detail']['code']


# ── starting a run ──────────────────────────────────────────────────────────

def test_run_checks_starts_the_job_for_the_contract(client, db_session, contract, jobs):
    response = _start(client, contract['cid'])

    assert response.status_code == 200, response.text
    run = response.json()
    assert (run['status'], run['source'], run['job_run_id']) == ('running', 'dqx', '901')
    [started] = jobs.started
    assert started['job_id'] == 4242 and started['workflow_id'] == 'data_quality_checks'
    assert started['params'] == {'contract_id': contract['cid'], 'quality_run_id': run['id']}
    assert _runs(client, contract['cid'])[0]['id'] == run['id']


def test_a_reader_cannot_start_a_run_but_sees_the_runs(client, db_session, contract, jobs):
    saved = app.dependency_overrides.get(get_user_details_from_sdk)
    app.dependency_overrides[get_user_details_from_sdk] = _as(['data-consumers'])
    try:
        refused = _start(client, contract['cid'])
        listed = client.get(f"/api/data-contracts/{contract['cid']}/quality-runs")
    finally:
        app.dependency_overrides[get_user_details_from_sdk] = saved
    assert refused.status_code == 403
    assert listed.status_code == 200
    assert jobs.started == []


def test_without_read_access_to_contracts_the_runs_are_403(client, contract, jobs):
    saved = app.dependency_overrides.get(get_user_details_from_sdk)
    app.dependency_overrides[get_user_details_from_sdk] = _as(['no-such-group'])
    try:
        assert client.get(f"/api/data-contracts/{contract['cid']}/quality-runs").status_code == 403
    finally:
        app.dependency_overrides[get_user_details_from_sdk] = saved


def test_a_missing_contract_is_404(client, jobs):
    assert _start(client, str(uuid.uuid4())).status_code == 404


def test_a_second_run_while_one_is_in_progress_is_refused(client, contract, jobs):
    assert _start(client, contract['cid']).status_code == 200
    second = _start(client, contract['cid'])
    assert (second.status_code, _code(second)) == (409, 'quality_run_in_progress')
    assert len(jobs.started) == 1


def test_a_run_whose_job_run_ended_does_not_block_the_next(client, contract, jobs):
    first = _start(client, contract['cid']).json()
    jobs.states[int(first['job_run_id'])] = ('TERMINATED', 'SUCCESS')
    assert _start(client, contract['cid']).status_code == 200


def test_a_contract_without_rules_dqx_can_run_is_refused(client, db_session, contract, jobs):
    db_session.query(DataQualityCheckDb).filter(
        DataQualityCheckDb.id.in_([contract['nulls'], contract['rows']])).delete(synchronize_session=False)
    db_session.commit()
    response = _start(client, contract['cid'])
    assert (response.status_code, _code(response)) == (400, 'quality_run_no_executable_rules')
    assert response.json()['detail']['params'] == {'rules': 1}


def test_without_jobs_the_run_is_refused(client, contract):
    saved = getattr(app.state, 'jobs_manager', None)
    app.state.jobs_manager = None
    try:
        response = _start(client, contract['cid'])
    finally:
        app.state.jobs_manager = saved
    assert (response.status_code, _code(response)) == (503, 'quality_run_jobs_unavailable')


def test_a_job_that_is_not_enabled_is_refused(client, db_session, contract, jobs):
    db_session.query(WorkflowInstallationDb).filter_by(workflow_id=runs.WORKFLOW_ID).delete()
    db_session.commit()
    response = _start(client, contract['cid'])
    assert (response.status_code, _code(response)) == (409, 'quality_run_job_not_enabled')


def test_a_job_that_cannot_start_fails_the_run(client, db_session, contract, jobs):
    jobs.fail_start = True
    response = _start(client, contract['cid'])
    assert (response.status_code, _code(response)) == (502, 'quality_run_job_start_failed')
    [run] = _runs(client, contract['cid'])
    assert (run['status'], run['error_code']) == ('failed', 'quality_start_failed')


def test_a_job_run_id_that_another_run_has_fails_the_new_run(client, db_session, contract, jobs):
    first = _start(client, contract['cid']).json()
    jobs.states[int(first['job_run_id'])] = ('TERMINATED', 'SUCCESS')
    jobs.started.clear()  # the next start gets the same job run id
    response = _start(client, contract['cid'])
    assert (response.status_code, _code(response)) == (502, 'quality_run_job_start_failed')
    latest = _runs(client, contract['cid'])[0]
    assert (latest['status'], latest['error_code'], latest['job_run_id']) == ('failed', 'quality_start_failed', None)


# ── the job run's state ends the run (#72) ──────────────────────────────────

@pytest.mark.parametrize('state,status,code', [
    (('TERMINATED', 'FAILED'), 'failed', 'quality_job_failed'),
    (('TERMINATED', 'CANCELED'), 'failed', 'quality_job_canceled'),
    (('INTERNAL_ERROR', None), 'failed', 'quality_job_failed'),
    (('TERMINATED', 'SUCCESS'), 'succeeded', None),
    (('RUNNING', None), 'running', None),
])
def test_the_job_runs_end_ends_the_run(client, contract, jobs, state, status, code):
    run = _start(client, contract['cid']).json()
    jobs.states[int(run['job_run_id'])] = state
    [listed] = _runs(client, contract['cid'])
    assert (listed['status'], listed['error_code']) == (status, code)


def test_a_deleted_job_run_ends_the_run_after_a_day(client, db_session, contract, jobs):
    from databricks.sdk.errors import NotFound
    run = _start(client, contract['cid']).json()
    jobs.states[int(run['job_run_id'])] = NotFound('Run 901 does not exist')
    assert _runs(client, contract['cid'])[0]['status'] == 'running'  # not yet: it may not be visible yet

    db_session.query(DataQualityCheckRunDb).filter_by(id=run['id']).update(
        {'started_at': utc_now() - timedelta(hours=25)})
    db_session.commit()
    [listed] = _runs(client, contract['cid'])
    assert (listed['status'], listed['error_code']) == ('failed', 'quality_run_lost')


def test_a_job_run_that_cannot_be_read_for_a_moment_changes_nothing(client, contract, jobs):
    run = _start(client, contract['cid']).json()
    jobs.states[int(run['job_run_id'])] = ConnectionError('throttled')
    assert _runs(client, contract['cid'])[0]['status'] == 'running'


# ── in the job ──────────────────────────────────────────────────────────────

def _measurements(db_session, cid):
    db_session.expire_all()
    rows = db_session.query(QualityItemDb).filter_by(entity_type='data_contract', entity_id=cid).all()
    db_session.commit()
    return rows


def _results(db_session, run_id):
    db_session.expire_all()
    rows = db_session.query(DataQualityCheckResultDb).filter_by(run_id=run_id).all()
    db_session.commit()
    return rows


def test_the_job_runs_the_authored_rules_and_records_one_measurement_per_rule(client, db_session, contract, jobs):
    started = _start(client, contract['cid']).json()
    executor = FakeExecutor(failing={contract['nulls']})

    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=executor,
                           job_run_id=started['job_run_id'], run_id=started['id'])

    assert executor.tables == [('main.sales.orders', sorted([contract['nulls'], contract['rows']]))]
    assert (run.status, run.checks_passed, run.checks_failed, run.score) == ('succeeded', 1, 1, 50.0)
    results = {r.check_id: r for r in _results(db_session, run.id)}
    assert set(results) == {contract['nulls'], contract['rows']}
    assert (results[contract['nulls']].passed, results[contract['nulls']].violations_count,
            results[contract['nulls']].column_name) == (False, 2, 'order_id')
    assert results[contract['rows']].passed is True

    items = {i.check_id: i for i in _measurements(db_session, contract['cid'])}
    assert set(items) == {contract['nulls'], contract['rows']}
    nulls = items[contract['nulls']]
    assert (nulls.source, nulls.score_percent, nulls.checks_passed, nulls.checks_total) == ('dqx', 80.0, 8, 10)
    assert (nulls.property_id, nulls.external_run_id, nulls.dimension) == (
        contract['property_id'], started['job_run_id'], 'completeness')
    assert items[contract['rows']].property_id is None  # a table rule has no column
    assert items[contract['rows']].dimension == 'completeness'  # rowCount's, the rule has none
    assert all(i.check_fingerprint for i in items.values())
    # the job wrote the end; the app keeps it
    jobs.states[int(started['job_run_id'])] = ('TERMINATED', 'SUCCESS')
    assert _runs(client, contract['cid'])[0]['status'] == 'succeeded'


def test_the_same_job_run_again_changes_nothing(client, db_session, contract, jobs):
    started = _start(client, contract['cid']).json()
    runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(),
                     job_run_id=started['job_run_id'], run_id=started['id'])
    before = ({(i.id, i.score_percent) for i in _measurements(db_session, contract['cid'])},
              {r.id for r in _results(db_session, started['id'])})

    again = FakeExecutor(failing={contract['nulls'], contract['rows']})
    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=again,
                           job_run_id=started['job_run_id'], run_id=started['id'])

    assert again.tables == []  # nothing ran
    assert (run.status, run.checks_failed) == ('succeeded', 0)
    assert ({(i.id, i.score_percent) for i in _measurements(db_session, contract['cid'])},
            {r.id for r in _results(db_session, started['id'])}) == before


def test_on_the_schedule_a_job_run_gives_a_contract_one_run(db_session, contract):
    first = runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(), job_run_id='77')
    again = runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(), job_run_id='77')

    assert first.id == again.id
    db_session.expire_all()
    assert db_session.query(DataQualityCheckRunDb).filter_by(contract_id=contract['cid']).count() == 1
    assert len(_measurements(db_session, contract['cid'])) == 2
    assert (first.source, first.external_run_id, first.triggered_by) == ('dqx', '77', runs.JOB_USER)


def test_a_repair_of_a_run_that_broke_on_the_way_replaces_its_partial_results(db_session, contract):
    run = DataQualityCheckRunDb(id=str(uuid.uuid4()), contract_id=contract['cid'], status='running',
                                source='dqx', external_run_id='88', started_at=utc_now())
    db_session.add(run)
    db_session.add(DataQualityCheckResultDb(id=str(uuid.uuid4()), run_id=run.id, contract_id=contract['cid'],
                                            object_name='main.sales.orders', check_type='rule', passed=False,
                                            check_id=contract['nulls']))
    db_session.commit()

    runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(), job_run_id='88')

    results = _results(db_session, run.id)
    assert sorted(r.check_id for r in results) == sorted([contract['nulls'], contract['rows']])
    assert all(r.passed for r in results)


def test_a_table_without_a_physical_name_gives_its_rules_an_error_and_no_measurement(db_session, contract):
    db_session.query(SchemaObjectDb).filter_by(id=contract['object_id']).update({'physical_name': None})
    db_session.commit()
    executor = FakeExecutor()

    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=executor, job_run_id='5')

    assert executor.tables == []
    assert (run.status, run.checks_passed, run.checks_failed) == ('succeeded', 0, 2)
    assert {r.message.split(':')[0] for r in _results(db_session, run.id)} == {'dq_table_unreadable'}
    assert _measurements(db_session, contract['cid']) == []


def test_a_partial_physical_name_takes_the_default_catalog_and_schema(db_session, contract):
    db_session.query(SchemaObjectDb).filter_by(id=contract['object_id']).update({'physical_name': 'orders'})
    db_session.commit()
    executor = FakeExecutor()
    runs.execute_run(db_session, contract_id=contract['cid'], executor=executor, job_run_id='6',
                     default_catalog='main', default_schema='dq')
    assert executor.tables[0][0] == 'main.dq.orders'


def test_an_executor_error_fails_the_run_with_a_code(db_session, contract):
    class Broken(FakeExecutor):
        def run_table(self, table, rules):
            raise RuntimeError('spark went away')

    with pytest.raises(RuntimeError):
        runs.execute_run(db_session, contract_id=contract['cid'], executor=Broken(), job_run_id='9')
    db_session.expire_all()
    run = db_session.query(DataQualityCheckRunDb).filter_by(contract_id=contract['cid']).one()
    assert (run.status, run.error_code) == ('failed', 'quality_run_failed')
    assert 'spark went away' in run.error_message


def test_on_the_schedule_a_contract_without_rules_dqx_can_run_gets_no_run(db_session, contract):
    db_session.query(DataQualityCheckDb).filter(
        DataQualityCheckDb.id.in_([contract['nulls'], contract['rows']])).delete(synchronize_session=False)
    db_session.commit()
    assert runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(), job_run_id='3') is None
    db_session.expire_all()
    assert db_session.query(DataQualityCheckRunDb).filter_by(contract_id=contract['cid']).count() == 0


def test_contracts_in_scope_are_those_of_the_statuses_with_rules(db_session, contract):
    other = str(uuid.uuid4())
    db_session.add(DataContractDb(id=other, name=f'draft-{uuid.uuid4().hex[:6]}', version='1.0.0', status='draft'))
    db_session.commit()
    scope = runs.contracts_in_scope(db_session, ['active', 'certified'])
    assert contract['cid'] in scope and other not in scope


def test_the_built_in_checks_runs_are_not_listed(client, db_session, contract, jobs):
    db_session.add(DataQualityCheckRunDb(id=str(uuid.uuid4()), contract_id=contract['cid'], status='succeeded',
                                         started_at=utc_now()))
    db_session.commit()
    assert _runs(client, contract['cid']) == []


# ── review fixes: repairs, take-overs, rules that change, tables by id ─────

def _job_failed(db_session, run_id, code):
    db_session.query(DataQualityCheckRunDb).filter_by(id=run_id).update(
        {'status': 'failed', 'error_code': code, 'finished_at': utc_now()})
    db_session.commit()


@pytest.mark.parametrize('code', ['quality_job_failed', 'quality_job_canceled', 'quality_run_failed'])
def test_a_repair_of_a_failed_job_run_runs_the_rules_again_and_replaces_its_measurements(
        client, db_session, contract, jobs, code):
    started = _start(client, contract['cid']).json()
    runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(failing={contract['nulls']}),
                     job_run_id=started['job_run_id'], run_id=started['id'])
    _job_failed(db_session, started['id'], code)

    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(),
                           job_run_id=started['job_run_id'], run_id=started['id'])

    assert (run.status, run.checks_failed, run.error_code) == ('succeeded', 0, None)
    scores = {i.check_id: i.score_percent for i in _measurements(db_session, contract['cid'])}
    assert scores == {contract['nulls']: 100.0, contract['rows']: 100.0}
    assert all(r.passed for r in _results(db_session, run.id))


def test_a_run_whose_start_timed_out_here_is_taken_over_by_its_job(client, db_session, contract, jobs):
    jobs.fail_start = True  # Databricks started it, the answer was lost
    assert _start(client, contract['cid']).status_code == 502
    [failed] = _runs(client, contract['cid'])

    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(),
                           job_run_id='950', run_id=failed['id'])

    assert (run.status, run.external_run_id, run.error_code) == ('succeeded', '950', None)
    assert len(_measurements(db_session, contract['cid'])) == 2


def test_a_run_of_another_job_run_is_not_taken_over(db_session, contract):
    first = runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(), job_run_id='60')
    _job_failed(db_session, first.id, 'quality_job_failed')
    executor = FakeExecutor()
    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=executor, job_run_id='61',
                           run_id=first.id)
    assert executor.tables == [] and run.status == 'failed'


def test_a_rule_deleted_while_the_checks_run_keeps_its_result_and_gets_no_measurement(db_session, contract):
    class DeletesARule(FakeExecutor):
        def run_table(self, table, rules):
            db_session.query(DataQualityCheckDb).filter_by(id=contract['rows']).delete()
            db_session.commit()
            return super().run_table(table, rules)

    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=DeletesARule(), job_run_id='70')

    assert run.status == 'succeeded'
    assert sorted(r.check_id for r in _results(db_session, run.id)) == sorted([contract['nulls'], contract['rows']])
    assert [i.check_id for i in _measurements(db_session, contract['cid'])] == [contract['nulls']]


def test_a_failure_while_recording_leaves_no_results(db_session, contract):
    class Broken:
        def record_check_results(self, *args, **kwargs):
            raise RuntimeError('db went away')

    with pytest.raises(RuntimeError):
        runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(), job_run_id='71',
                         quality_manager=Broken())
    db_session.expire_all()
    run = db_session.query(DataQualityCheckRunDb).filter_by(contract_id=contract['cid']).one()
    assert (run.status, run.error_code) == ('failed', 'quality_run_failed')
    assert _results(db_session, run.id) == []


def test_two_schema_objects_of_one_name_run_on_their_own_tables(db_session, contract):
    other = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=contract['cid'], name='orders',
                           physical_name='main.archive.orders')
    db_session.add(other)
    db_session.flush()
    rows2 = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=other.id, name='rows', type='library',
                               metric='rowCount', must_be_ge='1')
    db_session.add(rows2)
    db_session.commit()
    executor = FakeExecutor()
    runs.execute_run(db_session, contract_id=contract['cid'], executor=executor, job_run_id='72')
    assert sorted(executor.tables) == sorted([
        ('main.sales.orders', sorted([contract['nulls'], contract['rows']])),
        ('main.archive.orders', [rows2.id]),
    ])


@pytest.mark.parametrize('status', ['failed', 'uninstalling'])
def test_an_installation_that_cannot_run_the_job_is_not_enabled(client, db_session, contract, jobs, status):
    db_session.query(WorkflowInstallationDb).filter_by(workflow_id=runs.WORKFLOW_ID).update({'status': status})
    db_session.commit()
    response = _start(client, contract['cid'])
    assert (response.status_code, _code(response)) == (409, 'quality_run_job_not_enabled')


def test_one_status_as_text_is_a_list_of_one(db_session, contract):
    assert contract['cid'] in runs.contracts_in_scope(db_session, 'active')


def test_a_run_of_a_local_job_run_ends_as_lost_after_a_day(db_session, contract):
    from src.controller import job_backed_runs as jbr
    run = DataQualityCheckRunDb(id=str(uuid.uuid4()), contract_id=contract['cid'], status='running', source='dqx',
                                external_run_id='local-abc', started_at=utc_now() - timedelta(hours=25))
    db_session.add(run)
    db_session.commit()
    jbr.check_run(db_session, runs.RUNS, run, FakeJobs())
    assert (run.status, run.error_code) == ('failed', 'quality_run_lost')


# ── the rules a save changes while the checks run, and the run's end (#2236 review) ──

def test_a_rule_a_save_recreated_while_the_checks_run_is_measured_on_the_new_rule(db_session, contract):
    """A save that recreates a rule (new id, same definition): the result is
    measured on the rule as it is now, by its fingerprint."""
    recreated = {}

    class RecreatesARule(FakeExecutor):
        def run_table(self, table, rules):
            old = db_session.get(DataQualityCheckDb, contract['nulls'])
            again = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=old.object_id, property_id=old.property_id,
                                       name=old.name, type=old.type, metric=old.metric, must_be=old.must_be,
                                       dimension=old.dimension)
            db_session.delete(old)
            db_session.add(again)
            db_session.commit()
            recreated['id'] = again.id
            return super().run_table(table, rules)

    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=RecreatesARule(), job_run_id='72')

    assert run.status == 'succeeded'
    assert sorted(i.check_id for i in _measurements(db_session, contract['cid'])) == sorted(
        [recreated['id'], contract['rows']])


def test_a_rule_a_save_changed_while_the_checks_run_gets_no_measurement(db_session, contract):
    """Same id, new definition: the old definition's score is not the rule's."""
    class ChangesARule(FakeExecutor):
        def run_table(self, table, rules):
            db_session.get(DataQualityCheckDb, contract['nulls']).must_be = '5'
            db_session.commit()
            return super().run_table(table, rules)

    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=ChangesARule(), job_run_id='73')

    assert run.status == 'succeeded'
    assert sorted(r.check_id for r in _results(db_session, run.id)) == sorted([contract['nulls'], contract['rows']])
    assert [i.check_id for i in _measurements(db_session, contract['cid'])] == [contract['rows']]


def test_a_run_the_app_ended_while_its_checks_ran_keeps_no_results(db_session, contract):
    """The app ended the run meanwhile (lost): results and measurements are not
    kept, and the run stays as the app ended it."""
    class EndedMeanwhile(FakeExecutor):
        def run_table(self, table, rules):
            db_session.query(DataQualityCheckRunDb).filter_by(contract_id=contract['cid']).update(
                {'status': 'failed', 'error_code': 'quality_run_lost'}, synchronize_session=False)
            db_session.commit()
            return super().run_table(table, rules)

    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=EndedMeanwhile(), job_run_id='74')

    assert (run.status, run.error_code) == ('failed', 'quality_run_lost')
    assert _results(db_session, run.id) == []
    assert _measurements(db_session, contract['cid']) == []


def test_a_run_in_progress_of_another_job_run_is_not_taken_over(db_session, contract):
    run = DataQualityCheckRunDb(id=str(uuid.uuid4()), contract_id=contract['cid'], status='running',
                                source='dqx', external_run_id='75', started_at=utc_now())
    db_session.add(run)
    db_session.commit()
    executor = FakeExecutor()

    again = runs.execute_run(db_session, contract_id=contract['cid'], executor=executor, job_run_id='76',
                             run_id=run.id)

    assert executor.tables == []
    assert (again.status, again.external_run_id) == ('running', '75')


def test_a_rule_without_a_check_does_not_fail_the_run(db_session, contract, monkeypatch):
    real = runs.translate_contract

    def without_checks(db, contract_id):
        translation, tables, objects = real(db, contract_id)
        rules = [dataclasses.replace(r, checks=[]) if r.check_id == contract['rows'] else r
                 for r in translation.rules]
        return dataclasses.replace(translation, rules=rules), tables, objects

    monkeypatch.setattr(runs, 'translate_contract', without_checks)
    run = runs.execute_run(db_session, contract_id=contract['cid'], executor=FakeExecutor(), job_run_id='77')

    assert run.status == 'succeeded'
