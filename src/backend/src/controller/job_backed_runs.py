"""Runs backed by a Databricks job run: check, end, cancel (#2236, from #72).

Generalised from the DQX profiling runs of #72 (``dqx_profiling_runs`` on
#2234, which is not in this stack yet: whichever of the two merges second takes
this shared helper). A ``RunKind`` names the run table and its columns; the rules
are the same for every kind:

A run is ``pending`` until its Databricks job run is started, then ``running``
until it ends: the kind's success status or ``failed``. The job writes its own
end; the app ends a run from its job run's state when the runs are read (the
page polls them), so a run doesn't stay in progress for ever when the job can't:

* a run without a job run (its start failed before it was saved) fails after
  ``START_GRACE`` (``<prefix>_run_not_started``);
* a run whose job run ended (``TERMINATED``, ``SKIPPED``, ``INTERNAL_ERROR``)
  succeeds on ``SUCCESS``, else fails (``<prefix>_job_canceled`` for a cancelled
  job run, else ``<prefix>_job_failed`` with the state);
* a run whose job run Databricks says isn't there (deleted, no permission, or no
  state it names) fails after ``LOST_AFTER`` from its start
  (``<prefix>_run_lost``); a read that fails for a moment changes nothing.

The app ends a run with a compare-and-set on the status, so an end the job wrote
meanwhile is kept. ``error_code`` says why the app ended a run, for the UI;
``error_message`` is the English text.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.orm import Session

from src.common.logging import get_logger
from src.common.timestamps import utc_now

logger = get_logger(__name__)

IN_PROGRESS = ('pending', 'running')
START_GRACE = timedelta(minutes=5)
LOST_AFTER = timedelta(hours=24)
# Databricks life cycle states after which a job run doesn't change any more
ENDED_STATES = frozenset({'TERMINATED', 'SKIPPED', 'INTERNAL_ERROR'})
SUCCESS_RESULTS = frozenset({'SUCCESS', 'SUCCESS_WITH_FAILURES'})


@dataclass(frozen=True)
class RunKind:
    """A table of job-backed runs and the names of its columns."""

    model: Any
    prefix: str                      # error codes: '<prefix>_job_failed' ...
    label: str                       # in messages: 'The <label> job run ...'
    success_status: str
    job_run_attr: str = 'run_id'     # the Databricks job run id (text)
    ended_at_attr: str = 'completed_at'
    started_at_attr: str = 'started_at'
    failed_status: str = 'failed'
    source: Optional[str] = 'dqx'    # only runs of this source have a job run

    @property
    def not_started(self) -> str:
        return f'{self.prefix}_run_not_started'

    @property
    def start_failed(self) -> str:
        return f'{self.prefix}_start_failed'

    @property
    def job_failed(self) -> str:
        return f'{self.prefix}_job_failed'

    @property
    def job_canceled(self) -> str:
        return f'{self.prefix}_job_canceled'

    @property
    def lost(self) -> str:
        return f'{self.prefix}_run_lost'

    @property
    def codes(self) -> Tuple[str, ...]:
        return (self.not_started, self.start_failed, self.job_failed, self.job_canceled, self.lost)


def _aware(moment: Optional[datetime]) -> Optional[datetime]:
    if moment is not None and moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)  # SQLite drops the zone
    return moment


def end(db: Session, kind: RunKind, run: Any, status: str, code: Optional[str],
        message: Optional[str]) -> bool:
    """End a run that is still in progress, committed: a compare-and-set, so an end
    the job wrote meanwhile is kept. Returns whether this call ended it."""
    model = kind.model
    values = {'status': status, 'error_code': code, kind.ended_at_attr: utc_now()}
    if message is not None or status == kind.failed_status:
        values['error_message'] = message
    ended = (db.query(model)
             .filter(model.id == run.id, model.status.in_(IN_PROGRESS))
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


def _read_job_run(jobs_manager, job_run_id: str):
    """(reported, job): ``reported`` is False when Databricks has no usable state
    for the job run; ``job`` is None when the read failed for a moment."""
    try:
        numeric = int(job_run_id)
    except (TypeError, ValueError):  # not a Databricks job run (a local run): never reported
        return False, {}
    try:
        job = jobs_manager.get_job_status(numeric, raise_errors=True)
    except Exception as e:
        if _is_missing(e):
            return False, {}
        logger.warning('Could not read job run %s: %s', job_run_id, type(e).__name__)
        return True, None  # unknown for now: keep the run as it is
    state = job.get('life_cycle_state') if job else None
    # no state, or not a string (a mock workspace): not reported
    return isinstance(state, str), job or {}


def check_run(db: Session, kind: RunKind, run: Any, jobs_manager) -> Optional[str]:
    """End a run in progress whose job run ended or can't end it (see the module
    docstring), committed. Returns the job run's life cycle state when Databricks
    reports one. Runs of other sources (no job run) are left alone."""
    if run.status not in IN_PROGRESS or (kind.source and getattr(run, 'source', None) != kind.source):
        return None
    started = _aware(getattr(run, kind.started_at_attr, None)) or utc_now()
    age = utc_now() - started
    job_run_id = getattr(run, kind.job_run_attr, None)
    label = kind.label
    if not job_run_id:
        # 'running' without a job run id: the job itself said so (its start timed
        # out here after Databricks started it); only the 24 hours end it
        if run.status == 'pending' and age > START_GRACE:
            end(db, kind, run, kind.failed_status, kind.not_started, f'The {label} job run was never started.')
        elif age > LOST_AFTER:
            end(db, kind, run, kind.failed_status, kind.lost, f'The {label} job run was never reported.')
        return None
    if jobs_manager is None:
        if age > LOST_AFTER:
            end(db, kind, run, kind.failed_status, kind.lost, f'Job run {job_run_id} could not be checked.')
        return None
    reported, job = _read_job_run(jobs_manager, job_run_id)
    if job is None:
        return None
    if not reported:
        if age > LOST_AFTER:
            end(db, kind, run, kind.failed_status, kind.lost,
                f'Databricks no longer reports job run {job_run_id}.')
        return None
    state, result = job['life_cycle_state'], job.get('result_state')
    if state not in ENDED_STATES:
        return state
    if state == 'TERMINATED' and result in SUCCESS_RESULTS:
        end(db, kind, run, kind.success_status, None, None)
    elif result == 'CANCELED':
        end(db, kind, run, kind.failed_status, kind.job_canceled, f'The {label} job run was cancelled.')
    else:
        end(db, kind, run, kind.failed_status, kind.job_failed,
            f'Job failed: {state}' + (f' ({result})' if result else ''))
    return state


def mark_start_failed(db: Session, kind: RunKind, run: Any) -> None:
    end(db, kind, run, kind.failed_status, kind.start_failed, f'The {kind.label} job could not be started.')


def state_of(run: Any, kind: RunKind) -> Dict[str, Any]:
    """The fields every kind's API shows."""
    started = getattr(run, kind.started_at_attr, None)
    ended = getattr(run, kind.ended_at_attr, None)
    return {
        'status': run.status,
        'job_run_id': getattr(run, kind.job_run_attr, None),
        'started_at': started.isoformat() if started else None,
        'finished_at': ended.isoformat() if ended else None,
        'error_code': getattr(run, 'error_code', None),
        'error_message': getattr(run, 'error_message', None),
    }
