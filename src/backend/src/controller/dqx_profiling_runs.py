"""DQX profiling runs of a contract: start, check, cancel (#72).

A run is ``pending`` until its Databricks job run is started, then ``running``
until it ends: ``completed`` or ``failed``. The job writes its own end; the app
ends a run from its job run's state when the runs are read (the contract page
polls them), so a run doesn't stay in progress for ever when the job can't:

* a run without a job run (its start failed before it was saved) fails after
  ``START_GRACE`` (``profiling_run_not_started``);
* a run whose job run ended (``TERMINATED``, ``SKIPPED``, ``INTERNAL_ERROR``)
  completes on ``SUCCESS``, else fails (``profiling_job_canceled`` for a
  cancelled job run, else ``profiling_job_failed`` with the state);
* a run whose job run Databricks says isn't there (not found, no permission,
  or no state it names) fails after ``LOST_AFTER`` from its start
  (``profiling_run_lost``); a read that fails for a moment changes nothing.

The app ends a run with a compare-and-set on the status, so an end the job
wrote meanwhile is kept, and the job's own writes clear ``error_code``.

``error_code`` says why the app ended a run, for the UI; ``error_message`` is
the English text (the job's own, when the job ended it).
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger
from src.common.timestamps import utc_now
from src.db_models.data_contracts import DataProfilingRunDb

logger = get_logger(__name__)

WORKFLOW_ID = 'dqx_profile_datasets'
IN_PROGRESS = ('pending', 'running')
START_GRACE = timedelta(minutes=5)
LOST_AFTER = timedelta(hours=24)
# Databricks life cycle states after which a job run doesn't change any more
_ENDED_STATES = {'TERMINATED', 'SKIPPED', 'INTERNAL_ERROR'}

RUN_NOT_STARTED = 'profiling_run_not_started'
RUN_START_FAILED = 'profiling_start_failed'
JOB_FAILED = 'profiling_job_failed'
JOB_CANCELED = 'profiling_job_canceled'
RUN_LOST = 'profiling_run_lost'


class ProfilingSchemaNamesRequiredError(CodedValueError):
    code = 'profiling_schema_names_required'
    http_status = 400

    def __init__(self):
        super().__init__('Select at least one schema to profile.')


class ProfilingJobsUnavailableError(CodedValueError):
    code = 'profiling_jobs_unavailable'
    http_status = 503

    def __init__(self):
        super().__init__('Background jobs are not available, so profiling cannot start.')


class ProfilingStartError(CodedValueError):
    """The Databricks job couldn't be started. The cause stays in the server log."""

    code = 'profiling_job_start_failed'
    http_status = 502

    def __init__(self):
        super().__init__('The DQX profiling job could not be started. See the server log.')


class ProfilingRunInProgressError(CodedValueError):
    code = 'profiling_run_in_progress'
    http_status = 409

    def __init__(self):
        super().__init__('A DQX profiling run of this contract is in progress. Wait for it or cancel it.')


class ProfilingRunNotFoundError(CodedValueError):
    code = 'profiling_run_not_found'
    http_status = 404

    def __init__(self):
        super().__init__('Profiling run not found.')


class ProfilingRunNotActiveError(CodedValueError):
    code = 'profiling_run_not_active'
    http_status = 409

    def __init__(self, status: str):
        super().__init__(f'The profiling run is not in progress (it is {status}).', status=status)


class ProfilingCancelError(CodedValueError):
    code = 'profiling_cancel_failed'
    http_status = 502

    def __init__(self):
        super().__init__('The DQX profiling job run could not be cancelled. See the server log.')


def _aware(moment: Optional[datetime]) -> Optional[datetime]:
    if moment is not None and moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)  # SQLite drops the zone
    return moment


def _end(db: Session, run: DataProfilingRunDb, status: str, code: Optional[str],
         message: Optional[str]) -> bool:
    """End a run that is still in progress, committed: a compare-and-set, so an end
    the job wrote meanwhile is kept. Returns whether this call ended it."""
    values = {'status': status, 'error_code': code, 'completed_at': utc_now()}
    if message is not None or status == 'failed':
        values['error_message'] = message
    ended = (db.query(DataProfilingRunDb)
             .filter(DataProfilingRunDb.id == run.id, DataProfilingRunDb.status.in_(IN_PROGRESS))
             .update(values, synchronize_session=False))
    db.commit()
    db.refresh(run)
    return bool(ended)


def _is_missing(error: Exception) -> bool:
    """Whether Databricks says the job run isn't there (or isn't ours to read),
    rather than failing for a moment (network, throttling, a 5xx)."""
    try:
        from databricks.sdk.errors import NotFound, PermissionDenied, ResourceDoesNotExist
        if isinstance(error, (NotFound, ResourceDoesNotExist, PermissionDenied)):
            return True
    except ImportError:  # pragma: no cover - the SDK is a dependency
        pass
    return 'does not exist' in str(error).lower()


def _read_job_run(jobs_manager, run_id: str):
    """(reported, job): ``reported`` is False when Databricks has no usable state
    for the job run; ``job`` is None when the read failed for a moment."""
    try:
        job = jobs_manager.get_job_status(int(run_id), raise_errors=True)
    except Exception as e:
        if _is_missing(e):
            return False, {}
        logger.warning('Could not read job run %s: %s', run_id, type(e).__name__)
        return True, None  # unknown for now: keep the run as it is
    state = job.get('life_cycle_state') if job else None
    # no state, or not a string (a mock workspace): not reported
    return isinstance(state, str), job or {}


def check_run(db: Session, run: DataProfilingRunDb, jobs_manager) -> Optional[str]:
    """End a DQX run in progress whose job run ended or can't end it (see the
    module docstring), committed. Returns the job run's life cycle state when
    Databricks reports one. Runs of other sources (no job run) are left alone."""
    if run.status not in IN_PROGRESS or run.source != 'dqx':
        return None
    age = utc_now() - (_aware(run.started_at) or utc_now())
    if not run.run_id:
        # 'running' without a job run id: the job itself said so (its start timed
        # out here after Databricks started it); only the 24 hours end it
        if run.status == 'pending' and age > START_GRACE:
            _end(db, run, 'failed', RUN_NOT_STARTED, 'The profiling job run was never started.')
        elif age > LOST_AFTER:
            _end(db, run, 'failed', RUN_LOST, 'The profiling job run was never reported.')
        return None
    if jobs_manager is None:
        if age > LOST_AFTER:
            _end(db, run, 'failed', RUN_LOST, f'Job run {run.run_id} could not be checked.')
        return None
    reported, job = _read_job_run(jobs_manager, run.run_id)
    if job is None:
        return None
    if not reported:
        if age > LOST_AFTER:
            _end(db, run, 'failed', RUN_LOST, f'Databricks no longer reports job run {run.run_id}.')
        return None
    state, result = job['life_cycle_state'], job.get('result_state')
    if state not in _ENDED_STATES:
        return state
    if state == 'TERMINATED' and result in ('SUCCESS', 'SUCCESS_WITH_FAILURES'):
        _end(db, run, 'completed', None, None)
    elif result == 'CANCELED':
        _end(db, run, 'failed', JOB_CANCELED, 'The profiling job run was cancelled.')
    else:
        _end(db, run, 'failed', JOB_FAILED, f'Job failed: {state}' + (f' ({result})' if result else ''))
    return state


def mark_start_failed(db: Session, run: DataProfilingRunDb) -> None:
    _end(db, run, 'failed', RUN_START_FAILED, 'The profiling job could not be started.')


def cancel(db: Session, run: DataProfilingRunDb, jobs_manager, *, cancelled_by: Optional[str]) -> None:
    """Cancel a run in progress: its job run (when it has one), then the run. The
    job may still write its own end afterwards; that end is kept."""
    check_run(db, run, jobs_manager)
    if run.status not in IN_PROGRESS:
        raise ProfilingRunNotActiveError(run.status)
    if run.run_id:
        if jobs_manager is None:
            raise ProfilingJobsUnavailableError()
        try:
            jobs_manager.cancel_run(int(run.run_id))
        except Exception:
            logger.error('Could not cancel job run %s of profiling run %s', run.run_id, run.id, exc_info=True)
            raise ProfilingCancelError()
    if not _end(db, run, 'failed', JOB_CANCELED, f'Cancelled by {cancelled_by or "a user"}.'):
        raise ProfilingRunNotActiveError(run.status)  # the job ended it meanwhile


def run_to_api(run: DataProfilingRunDb, counts: Dict[str, int], job_state: Optional[str]) -> Dict[str, Any]:
    import json
    return {
        "id": run.id,
        "contract_id": run.contract_id,
        "source": run.source,
        "schema_names": json.loads(run.schema_names) if run.schema_names else [],
        "status": run.status,
        "summary_stats": run.summary_stats,
        "run_id": run.run_id,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "error_message": run.error_message,
        "error_code": run.error_code,
        "job_state": job_state,
        "triggered_by": run.triggered_by,
        "suggestion_counts": {
            "pending": counts.get('pending', 0),
            "accepted": counts.get('accepted', 0),
            "rejected": counts.get('rejected', 0),
        },
    }
