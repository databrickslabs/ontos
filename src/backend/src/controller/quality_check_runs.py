"""Runs of a contract's authored quality rules (#2236).

A run executes the rules a steward authored on a contract (``DataQualityCheckDb``):
they are translated into DQX checks (``odcs_dqx_translator``, #2235) and run by an
``Executor`` (``dq_executor``) in the ``data_quality_checks`` job. Results go to
``data_quality_check_runs`` / ``_results`` (one result per rule) and, per rule, one
measurement of the contract through ``QualityManager.record_check_results`` (with
the rule's ``check_id``; ``external_run_id`` is the job run id). A run that
succeeded is not run again, so the same job run again changes nothing; a repair
of a failed job run runs the rules again and replaces the run's results.

* ``start_run``: an on-demand run of one contract (the "Run checks" button,
  ``POST /api/data-contracts/{id}/quality-runs``). The run is ``pending`` until its
  job run is started, then ``running``; the job ends it.
* ``list_runs``: the contract's runs, newest first; a run in progress is checked
  against its job run first (``job_backed_runs``, as #72's profiling runs), so a
  failed, cancelled or deleted job run ends it.
* ``execute_run``: in the job, one contract's rules (on demand: the run started
  above; on the job's schedule: a run it creates per contract).

The built-in property checks of the job (required, unique, range, length,
pattern) keep running as before on the schedule, in runs without a source.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger
from src.common.timestamps import utc_now
from src.controller import job_backed_runs as jobs
from src.db_models.data_contracts import (
    DataContractDb,
    DataQualityCheckDb,
    SchemaObjectDb,
    SchemaPropertyDb,
)
from src.db_models.data_quality_checks import DataQualityCheckResultDb, DataQualityCheckRunDb
from src.utils.odcs_dqx_translator import RuleTarget, TranslatedRule, Translation, translate_rules

logger = get_logger(__name__)

WORKFLOW_ID = 'data_quality_checks'
SOURCE = 'dqx'
RUN_FAILED = 'quality_run_failed'      # the job's own error while running the rules
JOB_USER = 'data_quality_checks job'
LIST_LIMIT = 20

RUNS = jobs.RunKind(
    model=DataQualityCheckRunDb, prefix='quality', label='quality check',
    success_status='succeeded', job_run_attr='external_run_id', ended_at_attr='finished_at',
    source=SOURCE,
)
# why the app or the job ended a run, for the UI
END_CODES = RUNS.codes + (RUN_FAILED,)
# a job that runs for a run that ended with one of these takes it over: a repair
# of a failed or cancelled job run, or a start that timed out here after
# Databricks had started the job. A run that succeeded is never run again.
TAKE_OVER = END_CODES
# installations of the job that can't run it
INSTALLATION_UNUSABLE = ('failed', 'uninstalling')


# ── coded refusals ──────────────────────────────────────────────────────────

class QualityRunJobsUnavailableError(CodedValueError):
    code = 'quality_run_jobs_unavailable'
    http_status = 503

    def __init__(self):
        super().__init__('Background jobs are not available, so the quality checks cannot run.')


class QualityRunJobNotEnabledError(CodedValueError):
    code = 'quality_run_job_not_enabled'
    http_status = 409

    def __init__(self):
        super().__init__('The Data Quality Checks job is not enabled. '
                         'Ask an administrator to enable it under Settings > Jobs.')


class QualityRunNoExecutableRulesError(CodedValueError):
    code = 'quality_run_no_executable_rules'
    http_status = 400

    def __init__(self, rules: int):
        super().__init__('The contract has no quality rule that DQX can run. '
                         'The contract\'s rule validation says why.', rules=rules)


class QualityRunInProgressError(CodedValueError):
    code = 'quality_run_in_progress'
    http_status = 409

    def __init__(self):
        super().__init__('A quality check run of this contract is in progress. Wait for it to end.')


class QualityRunStartError(CodedValueError):
    """The Databricks job couldn't be started. The cause stays in the server log."""

    code = 'quality_run_job_start_failed'
    http_status = 502

    def __init__(self):
        super().__init__('The Data Quality Checks job could not be started. See the server log.')


# ── the rules of a contract ─────────────────────────────────────────────────

def contract_rules(db: Session, contract_id: str) -> List[Tuple[DataQualityCheckDb, RuleTarget, Optional[str]]]:
    """(rule, its target, the table's physical name) of each authored rule of the
    contract. The target names the column by its physical name."""
    rows = (db.query(DataQualityCheckDb, SchemaObjectDb.name, SchemaObjectDb.physical_name,
                     SchemaPropertyDb.name, SchemaPropertyDb.physical_name)
            .join(SchemaObjectDb, DataQualityCheckDb.object_id == SchemaObjectDb.id)
            .outerjoin(SchemaPropertyDb, DataQualityCheckDb.property_id == SchemaPropertyDb.id)
            .filter(SchemaObjectDb.contract_id == contract_id)
            .order_by(SchemaObjectDb.name, DataQualityCheckDb.id)
            .all())
    return [(check, RuleTarget(schema_object=object_name, property=prop_name,
                               column=prop_physical or prop_name, contract_id=contract_id),
             object_physical)
            for check, object_name, object_physical, prop_name, prop_physical in rows]


def translate_contract(db: Session, contract_id: str
                       ) -> Tuple[Translation, Dict[str, Tuple[Optional[str], Optional[str]]], Dict[str, str]]:
    """The contract's rules translated; ``{schema object id: (name, physical table)}``;
    ``{rule id: its schema object id}`` (objects by id: two may share a name)."""
    rules = contract_rules(db, contract_id)
    tables = {check.object_id: (target.schema_object, physical) for check, target, physical in rules}
    objects = {check.id: check.object_id for check, _target, _physical in rules}
    return translate_rules((check, target) for check, target, _physical in rules), tables, objects


def qualify_table(physical_name: Optional[str], default_catalog: Optional[str],
                  default_schema: Optional[str]) -> Optional[str]:
    """``catalog.schema.table`` of a physical name, with the defaults for missing parts."""
    if not physical_name or not physical_name.strip():
        return None
    parts = physical_name.strip().split('.')
    if len(parts) == 3:
        return physical_name.strip()
    if len(parts) == 2 and default_catalog:
        return f'{default_catalog}.{physical_name.strip()}'
    if len(parts) == 1 and default_catalog and default_schema:
        return f'{default_catalog}.{default_schema}.{physical_name.strip()}'
    return None


# ── API ─────────────────────────────────────────────────────────────────────

def run_to_api(run: DataQualityCheckRunDb, job_state: Optional[str] = None) -> Dict[str, Any]:
    return {
        'id': run.id,
        'contract_id': run.contract_id,
        'source': run.source,
        **jobs.state_of(run, RUNS),
        'checks_passed': run.checks_passed,
        'checks_failed': run.checks_failed,
        'score': run.score,
        'triggered_by': run.triggered_by,
        'job_state': job_state,
    }


def list_runs(db: Session, contract_id: str, jobs_manager, limit: int = LIST_LIMIT) -> List[Dict[str, Any]]:
    """The contract's runs of authored rules, newest first, each in progress
    checked against its job run first."""
    runs = (db.query(DataQualityCheckRunDb)
            .filter(DataQualityCheckRunDb.contract_id == contract_id, DataQualityCheckRunDb.source == SOURCE)
            .order_by(DataQualityCheckRunDb.started_at.desc(), DataQualityCheckRunDb.id)
            .limit(limit).all())
    out = []
    for run in runs:
        job_state = None
        try:
            job_state = jobs.check_run(db, RUNS, run, jobs_manager)
        except Exception:
            db.rollback()
            logger.warning('Could not check quality run %s', run.id, exc_info=True)
        out.append(run_to_api(run, job_state))
    return out


def start_run(db: Session, contract_id: str, *, triggered_by: Optional[str], jobs_manager) -> Dict[str, Any]:
    """Start a run of the contract's authored rules: refuses (coded) when there is
    no job, no rule DQX can run, or a run in progress; a job that can't be started
    fails the run instead of leaving it pending."""
    from src.repositories.workflow_installations_repository import workflow_installation_repo

    if jobs_manager is None:
        raise QualityRunJobsUnavailableError()
    installation = workflow_installation_repo.get_by_workflow_id(db=db, workflow_id=WORKFLOW_ID)
    if not installation or not installation.job_id or installation.status in INSTALLATION_UNUSABLE:
        raise QualityRunJobNotEnabledError()
    translation = translate_contract(db, contract_id)[0]
    if not translation.rules:
        raise QualityRunNoExecutableRulesError(len(translation.unmappable))

    # One run of a contract at a time. A stale one is ended first (each check
    # commits); then the contract row is locked (Postgres) until the new run is
    # committed, so two concurrent starts can't both pass the check.
    in_progress = (DataQualityCheckRunDb.contract_id == contract_id, DataQualityCheckRunDb.source == SOURCE,
                   DataQualityCheckRunDb.status.in_(jobs.IN_PROGRESS))
    for existing in db.query(DataQualityCheckRunDb).filter(*in_progress).all():
        try:
            jobs.check_run(db, RUNS, existing, jobs_manager)
        except Exception:
            db.rollback()
            logger.warning('Could not check quality run %s', existing.id, exc_info=True)
    db.query(DataContractDb.id).filter(DataContractDb.id == contract_id).with_for_update().first()
    if db.query(DataQualityCheckRunDb.id).filter(*in_progress).first() is not None:
        db.rollback()  # releases the lock
        raise QualityRunInProgressError()

    run = DataQualityCheckRunDb(id=str(uuid4()), contract_id=contract_id, status='pending', source=SOURCE,
                                started_at=utc_now(), checks_passed=0, checks_failed=0, score=0.0,
                                triggered_by=triggered_by)
    db.add(run)
    db.commit()
    db.refresh(run)

    # Only the job's own parameters; JobsManager adds the database ones
    try:
        job_run_id = jobs_manager.run_job(
            job_id=int(installation.job_id), job_name=WORKFLOW_ID, workflow_id=WORKFLOW_ID,
            job_parameters={'contract_id': contract_id, 'quality_run_id': run.id},
        )
    except Exception:
        logger.error('Could not start the Data Quality Checks job for contract %s', contract_id, exc_info=True)
        jobs.mark_start_failed(db, RUNS, run)
        raise QualityRunStartError()

    # 'running' with its job run, unless the job got there first
    try:
        (db.query(DataQualityCheckRunDb)
         .filter(DataQualityCheckRunDb.id == run.id, DataQualityCheckRunDb.status == 'pending')
         .update({'status': 'running', 'external_run_id': str(job_run_id)}, synchronize_session=False))
        db.commit()
    except IntegrityError:
        # another run of the contract has this job run (Databricks gave a job run
        # id twice): this one can't be told apart from it, so it fails
        db.rollback()
        logger.error('Job run %s of contract %s belongs to another quality run', job_run_id, contract_id)
        jobs.mark_start_failed(db, RUNS, run)
        raise QualityRunStartError()
    db.refresh(run)
    return run_to_api(run)


# ── in the job ──────────────────────────────────────────────────────────────

def _job_run(db: Session, contract_id: str, job_run_id: str, run_id: Optional[str]) -> Optional[DataQualityCheckRunDb]:
    """The run this job run executes: the on-demand one, else the contract's run of
    this job run (created once; a repair of the job run finds it)."""
    if run_id:
        run = db.get(DataQualityCheckRunDb, run_id)
        if run is None or run.contract_id != contract_id:
            logger.warning('Quality run %s of contract %s not found', run_id, contract_id)
            return None
        return run
    query = db.query(DataQualityCheckRunDb).filter(
        DataQualityCheckRunDb.contract_id == contract_id, DataQualityCheckRunDb.source == SOURCE,
        DataQualityCheckRunDb.external_run_id == job_run_id)
    run = query.first()
    if run is not None:
        return run
    run = DataQualityCheckRunDb(id=str(uuid4()), contract_id=contract_id, status='running', source=SOURCE,
                                external_run_id=job_run_id, started_at=utc_now(), checks_passed=0,
                                checks_failed=0, score=0.0, triggered_by=JOB_USER)
    db.add(run)
    try:
        db.commit()
    except IntegrityError:  # the same job run, at the same moment
        db.rollback()
        return query.first()
    return run


def _known_dimension(value: Optional[str]) -> Optional[str]:
    from src.models.quality import QUALITY_DIMENSIONS
    key = value.strip().lower() if isinstance(value, str) else None
    return key if key in QUALITY_DIMENSIONS else None


def _result_row(run: DataQualityCheckRunDb, outcome, column: Optional[str]) -> DataQualityCheckResultDb:
    if outcome.error_code:
        message = f'{outcome.error_code}: {outcome.message or ""}'.strip()
    else:
        message = (f'{outcome.kind}: {outcome.failed_rows} of {outcome.total_rows} rows failed'
                   + (f' ({outcome.message})' if outcome.message else ''))
    return DataQualityCheckResultDb(
        id=str(uuid4()), run_id=run.id, contract_id=run.contract_id, object_name=outcome.table,
        check_type=outcome.kind[:64], column_name=column, passed=outcome.passed,
        violations_count=outcome.failed_rows, message=message[:2000], check_id=outcome.check_id,
        created_at=utc_now(),
    )


def execute_run(db: Session, *, contract_id: str, executor, job_run_id: str, run_id: Optional[str] = None,
                default_catalog: Optional[str] = None, default_schema: Optional[str] = None,
                quality_manager=None) -> Optional[DataQualityCheckRunDb]:
    """Run the contract's authored rules (in the job) and store the results; see
    the module docstring. A run that succeeded is not run again (the same job run
    again changes nothing); a failed one is taken over by a job run of its own or
    without one (``TAKE_OVER``). Returns the run, or None when there is none to
    execute."""
    from src.controller.quality_manager import QualityManager
    from src.models.quality import CheckResult

    if run_id is None and not translate_contract(db, contract_id)[0].rules:
        # on the schedule: a contract without a rule DQX can run gets no run
        logger.info('Contract %s has no quality rule DQX can run: no run', contract_id)
        return None
    run = _job_run(db, contract_id, job_run_id, run_id)
    if run is None:
        return None
    # Only a run of this job run (or of none yet): a run another job run has, in
    # progress or not, is that job run's, so two job runs can't both execute it
    # and the run id below is the job run's in either case
    takes_over = ((DataQualityCheckRunDb.external_run_id.is_(None)
                   | (DataQualityCheckRunDb.external_run_id == job_run_id))
                  & (DataQualityCheckRunDb.status.in_(jobs.IN_PROGRESS)
                     | ((DataQualityCheckRunDb.status == RUNS.failed_status)
                        & DataQualityCheckRunDb.error_code.in_(TAKE_OVER))))
    taken = (db.query(DataQualityCheckRunDb)
             .filter(DataQualityCheckRunDb.id == run.id, takes_over)
             .update({'status': 'running', 'external_run_id': job_run_id,
                      'error_code': None, 'error_message': None, 'finished_at': None},
                     synchronize_session=False))
    if not taken:
        db.rollback()
        db.refresh(run)
        logger.info('Quality run %s ended already (%s): nothing to do', run.id, run.status)
        return run
    # An earlier attempt of this job run (a repair, or one that broke on the way):
    # its results and measurements go, so the new ones replace them
    db.query(DataQualityCheckResultDb).filter(DataQualityCheckResultDb.run_id == run.id).delete(
        synchronize_session=False)
    from src.db_models.quality import QualityItemDb
    db.query(QualityItemDb).filter(
        QualityItemDb.entity_type == 'data_contract', QualityItemDb.entity_id == contract_id,
        QualityItemDb.source == executor.source, QualityItemDb.external_run_id == job_run_id,
    ).delete(synchronize_session=False)
    db.commit()
    db.refresh(run)

    try:
        translation, tables, objects = translate_contract(db, contract_id)
        def meta(rule: TranslatedRule) -> Dict[str, Any]:
            return (rule.checks[0].get('user_metadata') or {}) if rule.checks else {}

        columns = {r.check_id: meta(r).get('property') for r in translation.rules}
        # the rule's dimension, else its metric's (nullValues: completeness ...)
        dimensions = {r.check_id: _known_dimension(meta(r).get('dimension')) for r in translation.rules}
        by_object: Dict[str, List[TranslatedRule]] = {}
        for rule in translation.rules:
            by_object.setdefault(objects.get(rule.check_id, ''), []).append(rule)

        outcomes = []
        from src.controller.dq_executor import OUTCOME_TABLE_UNREADABLE, failed_outcomes
        for object_id, rules in by_object.items():
            object_name, physical = tables.get(object_id, (None, None))
            table = qualify_table(physical, default_catalog, default_schema)
            if table is None:
                reason = ('The schema object has no physical table name.' if not (physical or '').strip() else
                          f'The table name {physical!r} is not fully qualified and the job has no default '
                          'catalog and schema.')
                outcomes.extend(failed_outcomes(object_name or object_id, rules, OUTCOME_TABLE_UNREADABLE, reason))
                continue
            outcomes.extend(executor.run_table(table, rules))

        for outcome in outcomes:
            db.add(_result_row(run, outcome, columns.get(outcome.check_id)))
        passed = sum(1 for o in outcomes if o.passed)
        failed = len(outcomes) - passed
        db.flush()  # committed with the measurements and the run's end: a failure below undoes all

        # The rules are read again under the contract's lock (#1102), which a save
        # that deletes, edits or recreates them holds; taken only here, not while the
        # checks run, so a save doesn't wait for the job. A result is measured for the
        # rule it ran (same id and definition), else for the one rule that has its
        # definition now (a save recreated it); a rule deleted or changed since keeps
        # its result (history) and gets no measurement.
        QualityManager.lock_contract_rules(db, contract_id)
        scored = _measured_rules(db, contract_id, [o for o in outcomes if o.score_percent is not None])
        if scored:
            manager = quality_manager or QualityManager()
            manager.record_check_results(
                db, contract_id=contract_id, source=executor.source, measured_at=run.started_at,
                results=[CheckResult(check_id=rule_id, score_percent=o.score_percent,
                                     checks_passed=max(o.total_rows - o.failed_rows, 0),
                                     checks_total=o.total_rows, dimension=dimensions.get(o.check_id))
                         for o, rule_id in scored],
                user_email=run.triggered_by or JOB_USER, external_run_id=job_run_id, commit=False,
            )
        score = round(100.0 * passed / len(outcomes), 2) if outcomes else 0.0
        ended = (db.query(DataQualityCheckRunDb)
                 .filter(DataQualityCheckRunDb.id == run.id, DataQualityCheckRunDb.status.in_(jobs.IN_PROGRESS))
                 .update({'status': 'succeeded', 'finished_at': utc_now(), 'checks_passed': passed,
                          'checks_failed': failed, 'score': score, 'error_code': None, 'error_message': None},
                         synchronize_session=False))
        if not ended:
            # the app ended the run meanwhile (lost, start failed): its results go too
            db.rollback()
            db.refresh(run)
            logger.warning('Quality run %s ended (%s) while its checks ran: results not kept', run.id, run.status)
            return run
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error('Quality run %s of contract %s failed', run.id, contract_id, exc_info=True)
        jobs.end(db, RUNS, run, 'failed', RUN_FAILED, f'The quality checks failed: {type(e).__name__}: {e}'[:2000])
        raise
    db.refresh(run)
    return run


def _measured_rules(db: Session, contract_id: str, outcomes) -> List[Tuple[Any, str]]:
    """The outcomes to measure, each with the contract's rule it measures now: the
    rule it ran when its definition (fingerprint) is unchanged, else the one rule
    with that definition (a save recreated it), the contract's own first. Each rule
    once. Call under ``lock_contract_rules``."""
    from src.controller.quality_item_links import contract_checks
    from src.utils.quality_rule_model import rule_fingerprint

    current: Dict[str, str] = {}
    by_fingerprint: Dict[str, List[Tuple[str, str]]] = {}
    for check, _cid, object_name, property_name in contract_checks(db, [contract_id]):
        fingerprint = rule_fingerprint(check, object_name, property_name)
        current[check.id] = fingerprint
        by_fingerprint.setdefault(fingerprint, []).append((check.id, check.origin or 'contract'))

    taken: set = set()
    chosen: Dict[int, str] = {}
    for index, o in enumerate(outcomes):  # first the rules that ran unchanged
        if o.check_id and o.fingerprint and current.get(o.check_id) == o.fingerprint and o.check_id not in taken:
            taken.add(o.check_id)
            chosen[index] = o.check_id
    for index, o in enumerate(outcomes):  # then the recreated ones
        if index in chosen or not o.fingerprint:
            continue
        same = by_fingerprint.get(o.fingerprint, [])
        pick = [rid for rid, origin in same if origin == 'contract'] or [rid for rid, _origin in same]
        if len(pick) == 1 and pick[0] not in taken:
            taken.add(pick[0])
            chosen[index] = pick[0]
    return [(outcomes[i], chosen[i]) for i in sorted(chosen)]


def contracts_in_scope(db: Session, statuses) -> List[str]:
    """Ids of the contracts with these statuses (a list, or one status) that have
    authored rules."""
    if isinstance(statuses, str):
        statuses = [statuses]
    wanted = [str(s).lower() for s in statuses or []]
    from sqlalchemy import func
    rows = (db.query(DataContractDb.id)
            .join(SchemaObjectDb, SchemaObjectDb.contract_id == DataContractDb.id)
            .join(DataQualityCheckDb, DataQualityCheckDb.object_id == SchemaObjectDb.id)
            .filter(func.lower(DataContractDb.status).in_(wanted))
            .distinct().all())
    return sorted(r[0] for r in rows)
