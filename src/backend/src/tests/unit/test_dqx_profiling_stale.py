"""DQX profiling runs don't stay "in progress" for ever (#72).

A profiling run is ``pending`` until its Databricks job run is started, then
``running`` until the job (or the app, from the job run's state) ends it. Before
#72 a run could stay in progress for ever, and the contract page said "DQX
profiling in progress" for ever:

* the job couldn't be started (``run_now`` failed, e.g. ``ValueError: default
  auth: cannot configure default credentials``): the start answered "Invalid
  profiling request", and the run it had saved stayed ``pending``;
* the job run ended in a state other than ``TERMINATED`` (``INTERNAL_ERROR``,
  ``SKIPPED``), or Databricks no longer reported it: only a ``running`` run in
  ``TERMINATED`` was ever ended.

Now every run in progress is checked when the runs are read (the page polls
them): one that never got a job run is failed after a grace period, one whose
job run ended is ended with the job's result, one Databricks no longer reports
is failed after a day, and the live job state is returned. A user can cancel a
run in progress, and a second start while one is in progress is refused.
"""
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from unittest.mock import patch

from src.common.timestamps import utc_now
from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb, DataProfilingRunDb, SchemaObjectDb
from src.db_models.workflow_installations import WorkflowInstallationDb


class FakeJobs:
    """The JobsManager calls profiling makes, with job run states set by the test."""

    def __init__(self, run_error=None):
        self.run_error = run_error
        self.statuses = {}
        self.errors = {}  # run id -> the error reading it raises
        self.started = []
        self.cancelled = []

    def run_job(self, job_id, job_name=None, job_parameters=None, workflow_id=None):
        if self.run_error is not None:
            raise self.run_error
        self.started.append(job_parameters)
        return 4242

    def get_job_status(self, run_id, raise_errors=False):
        error = self.errors.get(run_id)
        if error is not None:
            if raise_errors:
                raise error
            return None
        return self.statuses.get(run_id)

    def set_state(self, run_id, life_cycle_state, result_state=None):
        self.statuses[run_id] = {'run_id': run_id, 'life_cycle_state': life_cycle_state,
                                 'result_state': result_state}

    def cancel_run(self, run_id):
        self.cancelled.append(run_id)


@pytest.fixture
def manager():
    return DataContractsManager(data_dir=Path('/tmp'))


@pytest.fixture
def contract(db_session):
    row = DataContractDb(id=str(uuid.uuid4()), name='orders', version='1.0.0', status='active')
    db_session.add(row)
    db_session.flush()
    db_session.add(SchemaObjectDb(id=str(uuid.uuid4()), contract_id=row.id, name='orders_tbl',
                                  physical_name='main.sales.orders'))
    if not db_session.query(WorkflowInstallationDb).filter_by(workflow_id='dqx_profile_datasets').first():
        db_session.add(WorkflowInstallationDb(id=str(uuid.uuid4()), workflow_id='dqx_profile_datasets',
                                              name='DQX profiling', job_id=77, status='installed'))
    db_session.commit()
    return row


def _run(db, contract, *, status='running', run_id='9001', age=timedelta(minutes=1), source='dqx'):
    run = DataProfilingRunDb(id=str(uuid.uuid4()), contract_id=contract.id, source=source,
                             schema_names='["orders_tbl"]', status=status, run_id=run_id,
                             started_at=utc_now() - age, triggered_by='owner@x')
    db.add(run)
    db.commit()
    return run


def _listed(manager, db, contract, jobs):
    return {r['id']: r for r in manager.get_profile_runs(db=db, contract_id=contract.id, jobs_manager=jobs)}


# ── starting ────────────────────────────────────────────────────────────────

def test_a_job_that_cannot_be_started_leaves_no_run_in_progress(manager, db_session, contract):
    from src.controller.dqx_profiling_runs import ProfilingStartError

    jobs = FakeJobs(run_error=ValueError('default auth: cannot configure default credentials'))
    with pytest.raises(ProfilingStartError) as raised:
        manager.start_profiling(db=db_session, contract_id=contract.id, schema_names=['orders_tbl'],
                                triggered_by='owner@x', jobs_manager=jobs)
    assert raised.value.code == 'profiling_job_start_failed'

    (run,) = db_session.query(DataProfilingRunDb).filter_by(contract_id=contract.id).all()
    assert run.status == 'failed' and run.error_code == 'profiling_start_failed'
    assert run.completed_at is not None
    assert 'credentials' not in (run.error_message or '')  # the error stays in the log


def test_no_schema_is_a_coded_refusal(manager, db_session, contract):
    from src.controller.dqx_profiling_runs import ProfilingSchemaNamesRequiredError

    with pytest.raises(ProfilingSchemaNamesRequiredError):
        manager.start_profiling(db=db_session, contract_id=contract.id, schema_names=[],
                                triggered_by='owner@x', jobs_manager=FakeJobs())
    assert db_session.query(DataProfilingRunDb).filter_by(contract_id=contract.id).count() == 0


def test_a_start_while_a_run_is_in_progress_is_refused(manager, db_session, contract):
    from src.controller.dqx_profiling_runs import ProfilingRunInProgressError

    jobs = FakeJobs()
    _run(db_session, contract)
    jobs.set_state(9001, 'RUNNING')
    with pytest.raises(ProfilingRunInProgressError):
        manager.start_profiling(db=db_session, contract_id=contract.id, schema_names=['orders_tbl'],
                                triggered_by='owner@x', jobs_manager=jobs)
    assert jobs.started == []


def test_a_start_after_a_stale_run_ends_it_and_starts(manager, db_session, contract):
    jobs = FakeJobs()
    stale = _run(db_session, contract, status='pending', run_id=None, age=timedelta(hours=2))
    result = manager.start_profiling(db=db_session, contract_id=contract.id, schema_names=['orders_tbl'],
                                     triggered_by='owner@x', jobs_manager=jobs)
    db_session.refresh(stale)
    assert stale.status == 'failed' and result['run_id'] == 4242


# ── runs in progress are ended ──────────────────────────────────────────────

def test_a_run_that_never_got_a_job_run_fails_after_the_grace(manager, db_session, contract):
    old = _run(db_session, contract, status='pending', run_id=None, age=timedelta(minutes=30))
    new = _run(db_session, contract, status='pending', run_id=None, age=timedelta(seconds=10))

    runs = _listed(manager, db_session, contract, FakeJobs())

    assert (runs[old.id]['status'], runs[old.id]['error_code']) == ('failed', 'profiling_run_not_started')
    assert runs[new.id]['status'] == 'pending'


@pytest.mark.parametrize('life_cycle_state', ['INTERNAL_ERROR', 'SKIPPED'])
def test_a_job_run_ended_without_terminated_ends_the_run(manager, db_session, contract, life_cycle_state):
    run = _run(db_session, contract)
    jobs = FakeJobs()
    jobs.set_state(9001, life_cycle_state)

    listed = _listed(manager, db_session, contract, jobs)[run.id]

    assert (listed['status'], listed['error_code']) == ('failed', 'profiling_job_failed')
    assert life_cycle_state in listed['error_message']
    assert listed['completed_at'] is not None


def test_a_pending_run_with_a_job_run_is_checked_too(manager, db_session, contract):
    run = _run(db_session, contract, status='pending')
    jobs = FakeJobs()
    jobs.set_state(9001, 'TERMINATED', 'FAILED')
    assert _listed(manager, db_session, contract, jobs)[run.id]['status'] == 'failed'


def test_a_canceled_job_run_says_so(manager, db_session, contract):
    run = _run(db_session, contract)
    jobs = FakeJobs()
    jobs.set_state(9001, 'TERMINATED', 'CANCELED')
    listed = _listed(manager, db_session, contract, jobs)[run.id]
    assert (listed['status'], listed['error_code']) == ('failed', 'profiling_job_canceled')


def test_a_successful_job_run_completes_the_run(manager, db_session, contract):
    run = _run(db_session, contract)
    jobs = FakeJobs()
    jobs.set_state(9001, 'TERMINATED', 'SUCCESS')
    listed = _listed(manager, db_session, contract, jobs)[run.id]
    assert (listed['status'], listed['error_code']) == ('completed', None)


def test_a_job_run_databricks_no_longer_reports_is_lost_after_a_day(manager, db_session, contract):
    lost = _run(db_session, contract, run_id='9001', age=timedelta(hours=25))
    recent = _run(db_session, contract, run_id='9002', age=timedelta(hours=1))

    runs = _listed(manager, db_session, contract, FakeJobs())  # no state for either

    assert (runs[lost.id]['status'], runs[lost.id]['error_code']) == ('failed', 'profiling_run_lost')
    assert runs[recent.id]['status'] == 'running'


def test_a_live_job_run_keeps_running_and_reports_its_state(manager, db_session, contract):
    run = _run(db_session, contract, age=timedelta(days=3))  # a long run is not lost
    jobs = FakeJobs()
    jobs.set_state(9001, 'QUEUED')
    listed = _listed(manager, db_session, contract, jobs)[run.id]
    assert (listed['status'], listed['job_state']) == ('running', 'QUEUED')


def test_a_finished_run_is_not_checked_again(manager, db_session, contract):
    run = _run(db_session, contract, status='completed')

    class Unreachable(FakeJobs):
        def get_job_status(self, run_id):
            raise AssertionError('a finished run is not checked')

    assert _listed(manager, db_session, contract, Unreachable())[run.id]['status'] == 'completed'


# ── cancelling ──────────────────────────────────────────────────────────────

def test_a_run_in_progress_can_be_cancelled(manager, db_session, contract):
    run = _run(db_session, contract)
    jobs = FakeJobs()
    jobs.set_state(9001, 'RUNNING')

    result = manager.cancel_profile_run(db=db_session, contract_id=contract.id, run_id=run.id,
                                        jobs_manager=jobs, cancelled_by='owner@x')

    assert jobs.cancelled == [9001]
    assert (result['status'], result['error_code']) == ('failed', 'profiling_job_canceled')


def test_a_run_without_a_job_run_is_cancelled_without_databricks(manager, db_session, contract):
    run = _run(db_session, contract, status='pending', run_id=None)
    jobs = FakeJobs()
    result = manager.cancel_profile_run(db=db_session, contract_id=contract.id, run_id=run.id,
                                        jobs_manager=jobs, cancelled_by='owner@x')
    assert jobs.cancelled == [] and result['status'] == 'failed'


def test_a_finished_run_cannot_be_cancelled(manager, db_session, contract):
    from src.controller.dqx_profiling_runs import ProfilingRunNotActiveError

    run = _run(db_session, contract, status='completed')
    with pytest.raises(ProfilingRunNotActiveError):
        manager.cancel_profile_run(db=db_session, contract_id=contract.id, run_id=run.id,
                                   jobs_manager=FakeJobs(), cancelled_by='owner@x')


def test_a_run_of_another_contract_is_not_found(manager, db_session, contract):
    from src.controller.dqx_profiling_runs import ProfilingRunNotFoundError

    other = DataContractDb(id=str(uuid.uuid4()), name='other', version='1.0.0', status='active')
    db_session.add(other)
    db_session.commit()
    run = _run(db_session, other)
    with pytest.raises(ProfilingRunNotFoundError):
        manager.cancel_profile_run(db=db_session, contract_id=contract.id, run_id=run.id,
                                   jobs_manager=FakeJobs(), cancelled_by='owner@x')


def test_a_state_databricks_does_not_name_counts_as_not_reported(manager, db_session, contract):
    run = _run(db_session, contract, age=timedelta(hours=25))
    jobs = FakeJobs()
    jobs.statuses[9001] = {'run_id': 9001, 'life_cycle_state': object(), 'result_state': None}
    listed = _listed(manager, db_session, contract, jobs)[run.id]
    assert (listed['status'], listed['error_code'], listed['job_state']) == ('failed', 'profiling_run_lost', None)


def test_a_failed_read_keeps_a_long_run(manager, db_session, contract):
    run = _run(db_session, contract, age=timedelta(hours=30))
    jobs = FakeJobs()
    jobs.errors[9001] = RuntimeError('read timed out')  # for a moment
    assert _listed(manager, db_session, contract, jobs)[run.id]['status'] == 'running'


def test_a_job_run_databricks_says_is_gone_is_lost_after_a_day(manager, db_session, contract):
    from databricks.sdk.errors import NotFound

    run = _run(db_session, contract, age=timedelta(hours=30))
    jobs = FakeJobs()
    jobs.errors[9001] = NotFound('Run 9001 does not exist.')
    listed = _listed(manager, db_session, contract, jobs)[run.id]
    assert (listed['status'], listed['error_code']) == ('failed', 'profiling_run_lost')


def test_runs_of_other_sources_are_left_alone(manager, db_session, contract):
    run = _run(db_session, contract, status='pending', run_id=None, age=timedelta(days=2), source='manual')
    assert _listed(manager, db_session, contract, FakeJobs())[run.id]['status'] == 'pending'


def test_a_run_the_job_said_is_running_without_a_job_run_id_is_kept(manager, db_session, contract):
    # its start timed out here after Databricks had started it; the job wrote 'running'
    recent = _run(db_session, contract, status='running', run_id=None, age=timedelta(minutes=30))
    old = _run(db_session, contract, status='running', run_id=None, age=timedelta(hours=30))
    runs = _listed(manager, db_session, contract, FakeJobs())
    assert runs[recent.id]['status'] == 'running'
    assert (runs[old.id]['status'], runs[old.id]['error_code']) == ('failed', 'profiling_run_lost')


def test_success_with_failures_completes_the_run(manager, db_session, contract):
    run = _run(db_session, contract)
    jobs = FakeJobs()
    jobs.set_state(9001, 'TERMINATED', 'SUCCESS_WITH_FAILURES')
    assert _listed(manager, db_session, contract, jobs)[run.id]['status'] == 'completed'


def test_an_end_the_job_wrote_meanwhile_is_kept(db_session, contract):
    from src.controller.dqx_profiling_runs import check_run

    run = _run(db_session, contract)
    # the job writes its own end after the app loaded the run as running
    db_session.query(DataProfilingRunDb).filter_by(id=run.id).update(
        {'status': 'completed', 'error_message': None}, synchronize_session=False)
    jobs = FakeJobs()
    jobs.set_state(9001, 'TERMINATED', 'FAILED')
    check_run(db_session, run, jobs)
    assert (run.status, run.error_code) == ('completed', None)


def test_a_concurrent_second_start_is_refused_by_the_check_after_the_lock(manager, db_session, contract):
    """The in-progress check runs after the lock, on the database, not on the
    runs read before: a run another start committed meanwhile is seen."""
    from src.controller.dqx_profiling_runs import ProfilingRunInProgressError
    from src.repositories.data_profiling_runs_repository import data_profiling_runs_repo

    jobs = FakeJobs()
    real = data_profiling_runs_repo.get_by_contract_id

    def racing(db, contract_id):
        rows = real(db, contract_id)
        _run(db, contract, status='pending', run_id=None)  # the other start's run
        return rows

    with patch.object(data_profiling_runs_repo, 'get_by_contract_id', racing):
        with pytest.raises(ProfilingRunInProgressError):
            manager.start_profiling(db=db_session, contract_id=contract.id, schema_names=['orders_tbl'],
                                    triggered_by='owner@x', jobs_manager=jobs)
    assert jobs.started == []
