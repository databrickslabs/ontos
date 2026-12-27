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
* a run whose job run Databricks doesn't report fails after ``LOST_AFTER``
  (``profiling_run_lost``): a job run lives longer than that only when
  Databricks reports it.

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


def _end(run: DataProfilingRunDb, status: str, code: Optional[str], message: Optional[str]) -> None:
    run.status = status
    run.error_code = code
    if message is not None or status == 'failed':
        run.error_message = message
    run.completed_at = utc_now()


def check_run(db: Session, run: DataProfilingRunDb, jobs_manager) -> Optional[str]:
    """End a run in progress whose job run ended or can't end it (see the module
    docstring), committed. Returns the job run's life cycle state when
    Databricks reports one."""
    if run.status not in IN_PROGRESS:
        return None
    age = utc_now() - (_aware(run.started_at) or utc_now())
    if not run.run_id:
        if age > START_GRACE:
            _end(run, 'failed', RUN_NOT_STARTED, 'The profiling job run was never started.')
            db.commit()
        return None
    if jobs_manager is None:
        return None
    try:
        job = jobs_manager.get_job_status(int(run.run_id))
    except Exception:
        logger.warning('Could not read job run %s of profiling run %s', run.run_id, run.id, exc_info=True)
        job = None
    state = job.get('life_cycle_state') if job else None
    if not isinstance(state, str):  # not reported, or not a state Databricks names
        if age > LOST_AFTER:
            _end(run, 'failed', RUN_LOST,
                 f'Databricks no longer reports job run {run.run_id}.')
            db.commit()
        return None
    result = job.get('result_state')
    if state not in _ENDED_STATES:
        return state
    if state == 'TERMINATED' and result == 'SUCCESS':
        _end(run, 'completed', None, None)
    elif result == 'CANCELED':
        _end(run, 'failed', JOB_CANCELED, 'The profiling job run was cancelled.')
    else:
        _end(run, 'failed', JOB_FAILED, f'Job failed: {state}' + (f' ({result})' if result else ''))
    db.commit()
    return state


def mark_start_failed(db: Session, run: DataProfilingRunDb) -> None:
    _end(run, 'failed', RUN_START_FAILED, 'The profiling job could not be started.')
    db.commit()


def cancel(db: Session, run: DataProfilingRunDb, jobs_manager, *, cancelled_by: Optional[str]) -> None:
    """Cancel a run in progress: its job run (when it has one), then the run."""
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
    _end(run, 'failed', JOB_CANCELED, f'Cancelled by {cancelled_by or "a user"}.')
    db.commit()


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
