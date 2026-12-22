"""
Repository for process workflows.

Provides CRUD operations for workflow definitions, steps, and executions.
"""

import json
import re
from datetime import timedelta
from typing import Dict, Iterable, List, Optional, Set, Union
from uuid import UUID
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from src.common.api_errors import CodedValueError
from src.common.timestamps import utc_now
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.process_workflows import (
    ProcessWorkflowDb,
    WorkflowStepDb,
    WorkflowExecutionDb,
    WorkflowStepExecutionDb,
    publish_gate_run_key,
)
from src.models.process_workflows import (
    ProcessWorkflowCreate,
    ProcessWorkflowUpdate,
    WorkflowStepCreate,
    WorkflowExecutionCreate,
    TriggerType,
    EntityType,
    WorkflowType,
    ends_process_run,
)
from src.common.logging import get_logger

logger = get_logger(__name__)

# A step's reference to a business role: ``business:<role id>`` anywhere in its config,
# in every form the resolvers accept (any case, blanks after the colon,
# compliance_notifications); a longer suffix is no reference (the executor can't resolve it)
_BUSINESS_ROLE_REF = re.compile(
    r"business:\s*([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?![0-9a-z-])",
    re.IGNORECASE,
)


class WorkflowBusinessRoleMissingError(CodedValueError):
    """A step references a business role that no longer exists (it was deleted meanwhile)."""

    code = 'business_role_not_found'


def business_role_refs(configs: Iterable[Union[None, str, dict]]) -> Set[UUID]:
    """The business role ids that the step configs (dicts, or their stored JSON) reference."""
    refs: Set[UUID] = set()
    for config in configs:
        if not config:
            continue
        text = config if isinstance(config, str) else json.dumps(config)
        refs.update(UUID(m.group(1)) for m in _BUSINESS_ROLE_REF.finditer(text))
    return refs


class OpenGateRunExistsError(Exception):
    """A ``before_publish`` gate already has an open run for this entity and version."""

    def __init__(self, workflow_id: str, gate_key: str):
        super().__init__(f"Workflow {workflow_id} already has an open gate run for {gate_key}")
        self.workflow_id = workflow_id
        self.gate_key = gate_key


def is_open_gate_run_conflict(error: IntegrityError) -> bool:
    """Whether ``error`` is a violation of ``uq_wf_exec_open_gate_run`` and nothing else.

    PostgreSQL names the index (in the message and in ``diag.constraint_name``).
    SQLite doesn't name it but lists its columns.
    """
    original = getattr(error, 'orig', None)
    constraint = getattr(getattr(original, 'diag', None), 'constraint_name', None)
    if constraint:
        return constraint == 'uq_wf_exec_open_gate_run'
    message = str(original if original is not None else error)
    if 'uq_wf_exec_open_gate_run' in message:
        return True
    return (
        'UNIQUE constraint failed' in message
        and 'workflow_executions.workflow_id' in message
        and 'workflow_executions.gate_key' in message
    )


class ProcessWorkflowRepository:
    """Repository for ProcessWorkflow operations."""

    def list_all(
        self,
        db: Session,
        *,
        is_active: Optional[bool] = None,
        workflow_type: Optional[WorkflowType] = None,
        include_steps: bool = True
    ) -> List[ProcessWorkflowDb]:
        """List all workflows, optionally filtered by active status and workflow_type."""
        query = db.query(ProcessWorkflowDb)
        
        if is_active is not None:
            query = query.filter(ProcessWorkflowDb.is_active == is_active)
        if workflow_type is not None:
            query = query.filter(ProcessWorkflowDb.workflow_type == workflow_type.value)
        
        if include_steps:
            query = query.options(joinedload(ProcessWorkflowDb.steps))
        
        return query.order_by(ProcessWorkflowDb.name).all()

    def get(self, db: Session, workflow_id: str) -> Optional[ProcessWorkflowDb]:
        """Get a workflow by ID with its steps."""
        return (
            db.query(ProcessWorkflowDb)
            .options(joinedload(ProcessWorkflowDb.steps))
            .filter(ProcessWorkflowDb.id == workflow_id)
            .first()
        )

    def get_by_name(self, db: Session, name: str) -> Optional[ProcessWorkflowDb]:
        """Get a workflow by name."""
        return (
            db.query(ProcessWorkflowDb)
            .options(joinedload(ProcessWorkflowDb.steps))
            .filter(ProcessWorkflowDb.name == name)
            .first()
        )

    def get_by_trigger_type(
        self,
        db: Session,
        trigger_type: str,
        *,
        entity_type: Optional[str] = None,
        active_only: bool = True,
    ) -> Optional[ProcessWorkflowDb]:
        """Get the first active workflow whose trigger.type matches.

        If *entity_type* is given, only workflows whose trigger.entity_types
        list includes the value (or is empty — meaning "all") are considered.
        Used for app-known UI actions (for_approval_response, for_subscribe,
        for_request_review, for_request_access, etc.).
        """
        query = (
            db.query(ProcessWorkflowDb)
            .options(joinedload(ProcessWorkflowDb.steps))
            .order_by(ProcessWorkflowDb.name)
        )
        if active_only:
            query = query.filter(ProcessWorkflowDb.is_active == True)
        workflows = query.all()
        for wf in workflows:
            try:
                trigger_config = json.loads(wf.trigger_config) if wf.trigger_config else {}
                if trigger_config.get('type') != trigger_type:
                    continue
                if entity_type:
                    et_list = trigger_config.get('entity_types', [])
                    if et_list and entity_type not in et_list:
                        continue
                return wf
            except (json.JSONDecodeError, TypeError):
                continue
        return None

    def get_for_trigger(
        self,
        db: Session,
        *,
        trigger_type: TriggerType,
        entity_type: EntityType,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        scopes: Optional[Dict[str, Set[str]]] = None,
    ) -> List[ProcessWorkflowDb]:
        """Get active workflows matching a trigger event.

        ``scopes`` are the scopes the event's entity is in (``workflow_scope.resolve_entity_scopes``),
        ``scope_type`` / ``scope_id`` one given explicitly. When either is given, a workflow scoped to
        a domain, project or catalog matches only if the entity is in one of its ids (for a domain, the
        domain or one of its descendants); an entity in none of them (e.g. with no domain) gets only
        the unscoped workflows (#1118). With neither
        (a "is there such a workflow" check, no entity), the scope isn't checked.
        """
        from src.common.workflow_scope import SCOPE_DOMAIN, merge_scopes, with_ancestor_domains, workflow_in_scope

        event_scopes = merge_scopes(scopes, scope_type, scope_id)
        expanded = []  # the ancestor walk, once, only when a candidate is scoped to a domain
        workflows = (
            db.query(ProcessWorkflowDb)
            .options(joinedload(ProcessWorkflowDb.steps))
            .filter(ProcessWorkflowDb.is_active == True)
            .all()
        )
        
        matching = []
        for wf in workflows:
            try:
                trigger_config = json.loads(wf.trigger_config) if wf.trigger_config else {}
                
                # Check trigger type
                if trigger_config.get('type') != trigger_type.value:
                    continue
                
                # Check entity type
                entity_types = trigger_config.get('entity_types', [])
                if entity_types and entity_type.value not in entity_types:
                    continue
                
                # Check the scope when the event's is known
                if event_scopes is not None:
                    scope_config = json.loads(wf.scope_config) if wf.scope_config else {}
                    have = event_scopes
                    if isinstance(scope_config, dict) and str(scope_config.get("type") or "").lower() == SCOPE_DOMAIN:
                        # A domain scope covers its subtree: the entity's domains count with their ancestors.
                        if not expanded:
                            expanded.append(with_ancestor_domains(db, event_scopes))
                        have = expanded[0]
                    if not workflow_in_scope(scope_config, have):
                        continue
                
                matching.append(wf)
            except (json.JSONDecodeError, TypeError):
                logger.warning(f"Invalid trigger config for workflow {wf.id}")
                continue
        
        return matching

    def create(
        self,
        db: Session,
        workflow: ProcessWorkflowCreate,
        *,
        is_default: bool = False,
        created_by: Optional[str] = None,
    ) -> ProcessWorkflowDb:
        """Create a new workflow with its steps."""
        self._lock_business_roles(db, business_role_refs(s.config for s in workflow.steps))
        # Create workflow
        db_workflow = ProcessWorkflowDb(
            name=workflow.name,
            description=workflow.description,
            trigger_config=workflow.trigger.stored_config_json(),
            scope_config=workflow.scope.model_dump_json() if workflow.scope else None,
            workflow_type=(getattr(workflow, 'workflow_type', WorkflowType.PROCESS) or WorkflowType.PROCESS).value,
            is_active=workflow.is_active,
            is_default=is_default,
            created_by=created_by,
            updated_by=created_by,
        )
        db.add(db_workflow)
        db.flush()  # Get the ID
        
        # Create steps
        for i, step in enumerate(workflow.steps):
            # A Pass or Fail step ends a process run, so a link out of it is dropped
            terminal = ends_process_run(db_workflow.workflow_type, step.step_type)
            db_step = WorkflowStepDb(
                workflow_id=db_workflow.id,
                step_id=step.step_id,
                name=step.name,
                step_type=step.step_type.value,
                config=json.dumps(step.config) if step.config else None,
                on_pass=None if terminal else step.on_pass,
                on_fail=None if terminal else step.on_fail,
                order=step.order if step.order else i,
                position=step.position.model_dump_json() if step.position else None,
            )
            db.add(db_step)
        
        db.commit()
        db.refresh(db_workflow)
        return db_workflow

    def update(
        self,
        db: Session,
        workflow_id: str,
        workflow: ProcessWorkflowUpdate,
        *,
        updated_by: Optional[str] = None,
        customized: Optional[bool] = None,
    ) -> Optional[ProcessWorkflowDb]:
        """Update an existing workflow.

        ``customized`` sets ``is_customized`` (True for a user's update, False for the
        default loader's reset); None leaves it as it is.
        """
        db_workflow = self._lock_for_update(db, workflow_id)
        if not db_workflow:
            return None

        # Lock the business roles before any field changes: a refusal then leaves nothing half-applied
        if workflow.steps is not None:
            already = business_role_refs(s.config for s in db_workflow.steps)
            self._lock_business_roles(db, business_role_refs(s.config for s in workflow.steps), already=already)
        
        # Update fields
        if workflow.name is not None:
            db_workflow.name = workflow.name
        if workflow.description is not None:
            db_workflow.description = workflow.description
        if workflow.trigger is not None:
            db_workflow.trigger_config = workflow.trigger.stored_config_json()
        if workflow.scope is not None:
            db_workflow.scope_config = workflow.scope.model_dump_json()
        if workflow.workflow_type is not None:
            db_workflow.workflow_type = workflow.workflow_type.value
        if workflow.is_active is not None:
            db_workflow.is_active = workflow.is_active
        
        db_workflow.updated_by = updated_by
        db_workflow.version += 1
        if customized is not None:
            db_workflow.is_customized = customized
        
        # Update steps if provided
        if workflow.steps is not None:
            self._replace_steps(db, db_workflow, workflow.steps)

        db.commit()
        db.refresh(db_workflow)
        return db_workflow

    def _lock_for_update(self, db: Session, workflow_id: str) -> Optional[ProcessWorkflowDb]:
        """The workflow, locked (SELECT ... FOR UPDATE) until the transaction ends, with the
        row and its steps read afresh.

        Updates of one workflow run one after the other, each on what the last one
        committed. The stored steps' business roles exempt a missing role from the
        check in ``_lock_business_roles``, so a stale copy of them (read before another
        update dropped a role that was then deleted) would write the reference back.
        """
        db_workflow = (
            db.query(ProcessWorkflowDb)
            .filter(ProcessWorkflowDb.id == workflow_id)
            .with_for_update()
            .populate_existing()
            .first()
        )
        if db_workflow is None:
            return None
        # The session may hold the steps from an earlier read: overwrite them
        db.query(WorkflowStepDb).filter(WorkflowStepDb.workflow_id == workflow_id).populate_existing().all()
        db.expire(db_workflow, ['steps'])
        return db_workflow

    def _lock_business_roles(
        self, db: Session, referenced: Set[UUID], *, already: Set[UUID] = frozenset(),
    ) -> None:
        """Lock the business roles a save references, until its transaction commits.

        FOR KEY SHARE conflicts with the FOR UPDATE that a role delete takes, so a save
        racing a delete waits for it, then sees the role gone. A reference that is new
        in this save and whose role is gone is refused. ``already`` holds the roles the
        stored steps reference: a missing one there was already dangling, and the save
        may keep it. Rows are locked in id order, so two saves can't deadlock.
        """
        if not referenced:
            return
        found = {
            row.id
            for row in db.query(BusinessRoleDb.id)
            .filter(BusinessRoleDb.id.in_(referenced))
            .order_by(BusinessRoleDb.id)
            .with_for_update(key_share=True)
            .all()
        }
        missing = referenced - found - set(already)
        if missing:
            raise WorkflowBusinessRoleMissingError(
                "A step references a business role that no longer exists. Pick another role.",
                role_ids=sorted(str(r) for r in missing),
            )

    def _replace_steps(
        self, db: Session, db_workflow: ProcessWorkflowDb, steps: List[WorkflowStepCreate],
    ) -> None:
        """Make the workflow's steps match ``steps``, keeping the rows of the steps that stay.

        Step results (``workflow_step_executions``) reference the step's row id
        and are deleted with it, so recreating every step on save erased the
        results of all past executions. A step whose ``step_id`` is still in
        the workflow keeps its row and is updated in place; only the steps that
        are no longer in it are deleted; their results stay, with the step's
        ``step_id`` and name (``step_key``, ``step_name``) and no row id.
        """
        existing: Dict[str, WorkflowStepDb] = {}
        for db_step in db_workflow.steps:
            if db_step.step_id in existing:
                db.delete(db_step)  # A duplicate step_id: keep one row
            else:
                existing[db_step.step_id] = db_step

        kept = set()
        for i, step in enumerate(steps):
            db_step = existing.get(step.step_id)
            if db_step is None or step.step_id in kept:
                db_step = WorkflowStepDb(workflow_id=db_workflow.id, step_id=step.step_id)
                db.add(db_step)
            kept.add(step.step_id)
            db_step.name = step.name
            db_step.step_type = step.step_type.value
            db_step.config = json.dumps(step.config) if step.config else None
            # A Pass or Fail step ends a process run, so a link out of it is dropped
            terminal = ends_process_run(db_workflow.workflow_type, step.step_type)
            db_step.on_pass = None if terminal else step.on_pass
            db_step.on_fail = None if terminal else step.on_fail
            db_step.order = step.order if step.order else i
            db_step.position = step.position.model_dump_json() if step.position else None

        for step_id, db_step in existing.items():
            if step_id not in kept:
                db.delete(db_step)

    def delete(self, db: Session, workflow_id: str) -> bool:
        """Delete a workflow (cascades to steps and executions)."""
        db_workflow = db.get(ProcessWorkflowDb, workflow_id)
        if not db_workflow:
            return False
        
        # Don't allow deleting default workflows
        if db_workflow.is_default:
            logger.warning(f"Cannot delete default workflow {workflow_id}")
            return False
        
        db.delete(db_workflow)
        db.commit()
        return True

    def toggle_active(
        self,
        db: Session,
        workflow_id: str,
        is_active: bool,
        *,
        updated_by: Optional[str] = None,
    ) -> Optional[ProcessWorkflowDb]:
        """Toggle workflow active status."""
        db_workflow = db.get(ProcessWorkflowDb, workflow_id)
        if not db_workflow:
            return None
        
        db_workflow.is_active = is_active
        db_workflow.updated_by = updated_by
        db_workflow.version += 1
        
        db.commit()
        db.refresh(db_workflow)
        return db_workflow

    def exists_by_name(self, db: Session, name: str) -> bool:
        """Check if a workflow with the given name exists."""
        return db.query(ProcessWorkflowDb).filter(ProcessWorkflowDb.name == name).count() > 0


class WorkflowExecutionRepository:
    """Repository for WorkflowExecution operations."""

    def list_for_workflow(
        self,
        db: Session,
        workflow_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> List[WorkflowExecutionDb]:
        """List executions for a workflow."""
        return (
            db.query(WorkflowExecutionDb)
            .filter(WorkflowExecutionDb.workflow_id == workflow_id)
            .options(joinedload(WorkflowExecutionDb.step_executions))
            .order_by(WorkflowExecutionDb.started_at.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )

    def list_all(
        self,
        db: Session,
        *,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[WorkflowExecutionDb]:
        """List all executions, optionally filtered by status."""
        query = db.query(WorkflowExecutionDb).options(
            joinedload(WorkflowExecutionDb.step_executions),
            joinedload(WorkflowExecutionDb.workflow),
        )
        
        if status:
            query = query.filter(WorkflowExecutionDb.status == status)
        
        return query.order_by(WorkflowExecutionDb.started_at.desc()).offset(offset).limit(limit).all()

    def list_for_entity_ids(
        self,
        db: Session,
        entity_ids: List[str],
        *,
        limit: int = 200,
    ) -> List[WorkflowExecutionDb]:
        """Executions whose trigger context names one of the entity ids, newest first.

        The SQL filter is a substring match on each id (ids are UUIDs or AR ids, so it
        is narrow); callers compare the stored ``entity_id`` exactly.
        """
        ids = [i for i in entity_ids if i]
        if not ids:
            return []
        return (
            db.query(WorkflowExecutionDb)
            .options(
                joinedload(WorkflowExecutionDb.step_executions),
                joinedload(WorkflowExecutionDb.workflow),
            )
            .filter(or_(*[WorkflowExecutionDb.trigger_context.contains(i) for i in ids]))
            .order_by(WorkflowExecutionDb.started_at.desc())
            .limit(limit)
            .all()
        )

    def get(self, db: Session, execution_id: str) -> Optional[WorkflowExecutionDb]:
        """Get an execution by ID."""
        return (
            db.query(WorkflowExecutionDb)
            .options(
                joinedload(WorkflowExecutionDb.step_executions),
                joinedload(WorkflowExecutionDb.workflow),
            )
            .filter(WorkflowExecutionDb.id == execution_id)
            .first()
        )

    def lock(self, db: Session, execution_id: str) -> Optional[WorkflowExecutionDb]:
        """Lock an execution's row until the transaction ends and read it afresh.

        ``populate_existing`` replaces what the session already holds for the
        row, so a status that another transaction changed while this one
        waited for the lock is seen. No joined loads: Postgres can't lock the
        nullable side of an outer join.
        """
        return (
            db.query(WorkflowExecutionDb)
            .filter(WorkflowExecutionDb.id == execution_id)
            .populate_existing()
            .with_for_update()
            .first()
        )

    def create(
        self,
        db: Session,
        execution: WorkflowExecutionCreate,
    ) -> WorkflowExecutionDb:
        """Create a new execution.

        A ``before_publish`` gate run (#996) also gets its ``gate_key``. It is
        inserted in a savepoint: when another open run of the gate has the same
        key (``uq_wf_exec_open_gate_run``, e.g. a concurrent publication started
        it), only that insert is undone and ``OpenGateRunExistsError`` is raised.
        """
        context = execution.trigger_context
        gate_key = None
        if context is not None and context.trigger_type == TriggerType.BEFORE_PUBLISH:
            gate_key = publish_gate_run_key(
                context.entity_type, context.entity_id, context.entity_version,
            )
        db_execution = WorkflowExecutionDb(
            workflow_id=execution.workflow_id,
            trigger_context=context.model_dump_json() if context else None,
            triggered_by=execution.triggered_by,
            status='running',
            gate_key=gate_key,
        )
        if gate_key is None:
            db.add(db_execution)
        else:
            # Flush what the session already holds first, so only this insert is in the
            # savepoint: a constraint error of another pending row is not a gate conflict
            db.flush()
            try:
                with db.begin_nested():
                    db.add(db_execution)
            except IntegrityError as e:
                if not is_open_gate_run_conflict(e):
                    raise
                raise OpenGateRunExistsError(execution.workflow_id, gate_key) from e
        db.commit()
        db.refresh(db_execution)
        return db_execution

    def update_status(
        self,
        db: Session,
        execution_id: str,
        *,
        status: str,
        current_step_id: Optional[str] = None,
        success_count: Optional[int] = None,
        failure_count: Optional[int] = None,
        error_message: Optional[str] = None,
        finished_at: Optional[str] = None,
    ) -> Optional[WorkflowExecutionDb]:
        """Update execution status."""
        db_execution = db.get(WorkflowExecutionDb, execution_id)
        if not db_execution:
            return None
        
        db_execution.status = status
        if current_step_id is not None:
            db_execution.current_step_id = current_step_id
        if success_count is not None:
            db_execution.success_count = success_count
        if failure_count is not None:
            db_execution.failure_count = failure_count
        if error_message is not None:
            db_execution.error_message = error_message
        if finished_at is not None:
            db_execution.finished_at = finished_at
        
        db.commit()
        db.refresh(db_execution)
        return db_execution

    def status_of(self, db: Session, execution_id: str) -> Optional[str]:
        """The status stored for an execution, read afresh.

        A column query, not ``db.get``: the session's copy of the row may be
        stale after another session (an admin's cancel) changed it.
        """
        return db.execute(
            select(WorkflowExecutionDb.status).where(WorkflowExecutionDb.id == execution_id)
        ).scalar_one_or_none()

    def update_status_if(
        self,
        db: Session,
        execution_id: str,
        *,
        expected: str,
        status: Optional[str] = None,
        current_step_id: Optional[str] = None,
        success_count: Optional[int] = None,
        failure_count: Optional[int] = None,
        error_message: Optional[str] = None,
        finished_at: Optional[str] = None,
    ) -> bool:
        """``update_status`` that only applies while the stored status is ``expected``.

        One atomic ``UPDATE ... WHERE status = expected``, so a change another
        session commits between the executor's check and this write (an admin's
        cancel) is kept. Returns whether the row was updated.
        """
        values = {
            'status': status,
            'current_step_id': current_step_id,
            'success_count': success_count,
            'failure_count': failure_count,
            'error_message': error_message,
            'finished_at': finished_at,
        }
        values = {k: v for k, v in values.items() if v is not None}
        if not values:
            return False
        result = db.execute(
            update(WorkflowExecutionDb)
            .where(
                WorkflowExecutionDb.id == execution_id,
                WorkflowExecutionDb.status == expected,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        db.commit()
        # Drop the session's copy of the row: it was changed outside the ORM
        db_execution = db.get(WorkflowExecutionDb, execution_id)
        if db_execution is not None:
            db.refresh(db_execution)
        return result.rowcount > 0

    def add_step_execution(
        self,
        db: Session,
        execution_id: str,
        step_id: str,
        *,
        status: str,
        passed: Optional[bool] = None,
        result_data: Optional[dict] = None,
        error_message: Optional[str] = None,
        duration_ms: Optional[float] = None,
        step_key: Optional[str] = None,
        step_name: Optional[str] = None,
        message: Optional[str] = None,
    ) -> WorkflowStepExecutionDb:
        """Add a step execution result.

        ``step_id`` is the step's row id. The step's ``step_id`` and name are
        stored with the result (``step_key``, ``step_name``), read from the step
        when not given, so the result still names its step if the step is
        removed from the workflow later.
        """
        if step_key is None or step_name is None:
            db_step = db.get(WorkflowStepDb, step_id)
            if db_step is not None:
                step_key = step_key if step_key is not None else db_step.step_id
                step_name = step_name if step_name is not None else db_step.name
        started_at = utc_now()
        # Rows are read back in started_at order and the ids are random, so two
        # rows of one execution must never share a timestamp (coarse clocks, or
        # two steps within one clock tick): the later row is bumped by 1 µs
        latest = (
            db.query(func.max(WorkflowStepExecutionDb.started_at))
            .filter(WorkflowStepExecutionDb.execution_id == execution_id)
            .scalar()
        )
        if latest is not None:
            if latest.tzinfo is None:  # SQLite returns naive values
                latest = latest.replace(tzinfo=started_at.tzinfo)
            if started_at <= latest:
                started_at = latest + timedelta(microseconds=1)
        db_step_exec = WorkflowStepExecutionDb(
            execution_id=execution_id,
            step_id=step_id,
            step_key=step_key,
            step_name=step_name,
            status=status,
            passed=passed,
            result_data=json.dumps(result_data) if result_data else None,
            error_message=error_message,
            message=message,
            duration_ms=duration_ms,
            # Set here, not left to func.now(): SQLite keeps whole seconds, so
            # runs of one step in the same second would not sort by when they ran
            started_at=started_at,
        )
        db.add(db_step_exec)
        db.commit()
        db.refresh(db_step_exec)
        return db_step_exec

    def cancel(
        self,
        db: Session,
        execution_id: str,
        *,
        cancelled_by: Optional[str] = None,
    ) -> Optional[WorkflowExecutionDb]:
        """Cancel a running or paused execution."""
        
        db_execution = db.get(WorkflowExecutionDb, execution_id)
        if not db_execution:
            return None
        
        # Only cancel if running or paused
        if db_execution.status not in ('running', 'paused'):
            logger.warning(f"Cannot cancel execution {execution_id} with status {db_execution.status}")
            return None
        
        db_execution.status = 'cancelled'
        db_execution.error_message = f"Cancelled by {cancelled_by or 'admin'}"
        db_execution.finished_at = utc_now()
        
        db.commit()
        db.refresh(db_execution)
        return db_execution

    def delete(self, db: Session, execution_id: str) -> bool:
        """Delete an execution and its step executions."""
        db_execution = db.get(WorkflowExecutionDb, execution_id)
        if not db_execution:
            return False
        
        # Delete step executions first (cascade should handle this, but be explicit)
        db.query(WorkflowStepExecutionDb).filter(
            WorkflowStepExecutionDb.execution_id == execution_id
        ).delete()
        
        db.delete(db_execution)
        db.commit()
        return True

    def delete_bulk(
        self,
        db: Session,
        *,
        older_than_days: Optional[int] = None,
        status: Optional[str] = None,
        workflow_id: Optional[str] = None,
    ) -> int:
        """Delete multiple executions matching criteria. Returns count deleted."""
        from datetime import timedelta
        
        query = db.query(WorkflowExecutionDb)
        
        if older_than_days is not None:
            cutoff = utc_now() - timedelta(days=older_than_days)
            query = query.filter(WorkflowExecutionDb.started_at < cutoff)
        
        if status:
            query = query.filter(WorkflowExecutionDb.status == status)
        
        if workflow_id:
            query = query.filter(WorkflowExecutionDb.workflow_id == workflow_id)
        
        # Don't delete running or paused executions
        query = query.filter(WorkflowExecutionDb.status.notin_(['running', 'paused']))
        
        # Get IDs to delete step executions
        execution_ids = [e.id for e in query.all()]
        
        if execution_ids:
            # Delete step executions
            db.query(WorkflowStepExecutionDb).filter(
                WorkflowStepExecutionDb.execution_id.in_(execution_ids)
            ).delete(synchronize_session=False)
            
            # Delete executions
            count = query.delete(synchronize_session=False)
            db.commit()
            return count
        
        return 0

    def reset_for_retry(
        self,
        db: Session,
        execution_id: str,
    ) -> Optional[WorkflowExecutionDb]:
        """Reset a failed execution to allow retry from the beginning."""
        db_execution = db.get(WorkflowExecutionDb, execution_id)
        if not db_execution:
            return None
        
        # Allow retry for failed and cancelled executions
        if db_execution.status not in ('failed', 'cancelled'):
            logger.warning(f"Cannot retry execution {execution_id} with status {db_execution.status}")
            return None
        
        # Delete step executions
        db.query(WorkflowStepExecutionDb).filter(
            WorkflowStepExecutionDb.execution_id == execution_id
        ).delete()
        
        # Reset execution state
        db_execution.status = 'running'
        db_execution.current_step_id = None
        db_execution.success_count = 0
        db_execution.failure_count = 0
        db_execution.error_message = None
        db_execution.finished_at = None
        
        db.commit()
        db.refresh(db_execution)
        return db_execution


# Global repository instances
process_workflow_repo = ProcessWorkflowRepository()
workflow_execution_repo = WorkflowExecutionRepository()

