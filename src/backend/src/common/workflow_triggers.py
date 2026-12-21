"""
Workflow Trigger Registry.

Provides a centralized system for registering trigger points throughout the app
and executing matching workflows when events occur.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple
from sqlalchemy.orm import Session

from src.models.process_workflows import (
    TriggerType,
    EntityType,
    TriggerContext,
    ProcessWorkflow,
    WorkflowExecution,
    ExecutionStatus,
    GateErrorMode,
    GateExemptions,
)
from src.common.api_errors import CodedValueError
from src.common.logging import get_logger

logger = get_logger(__name__)


@dataclass
class TriggerEvent:
    """Represents a trigger event."""
    trigger_type: TriggerType
    entity_type: EntityType
    entity_id: str
    entity_name: Optional[str] = None
    entity_data: Optional[Dict[str, Any]] = None
    user_email: Optional[str] = None
    from_status: Optional[str] = None
    to_status: Optional[str] = None
    scope_type: Optional[str] = None  # 'project', 'catalog', 'domain'
    scope_id: Optional[str] = None
    # The scopes the entity is in (type -> ids). None: resolved when the trigger fires (#1118).
    scopes: Optional[Dict[str, Set[str]]] = None


# Entity types an asset's maturity change fires as; their payload has no levels
_MATURITY_ASSET_ENTITY_TYPES = frozenset({
    EntityType.TABLE, EntityType.VIEW, EntityType.METRIC_VIEW,
})


def _is_scoped(workflow: Any) -> bool:
    """Is the workflow limited to some domains, projects or catalogs (not ``all``)?"""
    scope = getattr(workflow, "scope", None)
    scope_type = getattr(scope, "type", None)
    return scope is not None and str(getattr(scope_type, "value", scope_type) or "all").lower() != "all"


class TriggerRegistry:
    """Registry for workflow triggers.
    
    Provides methods to fire trigger events and execute matching workflows.
    """

    def __init__(self, db: Session):
        self._db = db
        self._workflows_manager = None
        self._workflow_executor = None

    def _get_workflows_manager(self):
        """Lazy load workflows manager to avoid circular imports."""
        if self._workflows_manager is None:
            from src.controller.workflows_manager import WorkflowsManager
            self._workflows_manager = WorkflowsManager(self._db)
        return self._workflows_manager

    def _get_workflow_executor(self):
        """Lazy load workflow executor to avoid circular imports."""
        if self._workflow_executor is None:
            from src.common.workflow_executor import WorkflowExecutor
            self._workflow_executor = WorkflowExecutor(self._db)
        return self._workflow_executor

    def _event_scopes(self, event: TriggerEvent) -> Optional[Dict[str, Set[str]]]:
        """The scopes of the event's entity: given on the event, else resolved from the entity.

        If they can't be resolved, None: the scope isn't checked and scoped workflows run (a scoped
        gate still guards the change; the error is logged)."""
        if event.scopes is not None:
            return event.scopes
        from src.common.workflow_scope import resolve_entity_scopes
        try:
            # In a savepoint: a failed lookup must not abort the caller's transaction.
            with self._db.begin_nested():
                return resolve_entity_scopes(self._db, event.entity_type, event.entity_id, event.entity_data)
        except Exception as e:
            logger.warning(
                f"Could not resolve the workflow scope of {event.entity_type.value} '{event.entity_id}'; "
                f"scoped workflows are not filtered: {e}", exc_info=True,
            )
            return None

    def fire_trigger(
        self,
        event: TriggerEvent,
        *,
        blocking: bool = True,
        errors: Optional[List[Tuple[ProcessWorkflow, Exception]]] = None,
    ) -> List[WorkflowExecution]:
        """Fire a trigger event and execute matching workflows.
        
        Args:
            event: The trigger event
            blocking: If True, execute workflows synchronously
            errors: When given, each workflow whose execution raised is
                appended with its exception (it has no execution in the result)
            
        Returns:
            List of workflow executions
        """
        logger.info(
            f"Trigger fired: {event.trigger_type.value} for {event.entity_type.value} "
            f"'{event.entity_id}'"
        )
        
        # Get matching workflows: only those whose scope the entity is in (#1118). The entity's scope is
        # looked up only when one of the candidates is scoped.
        workflows_manager = self._get_workflows_manager()
        query = dict(trigger_type=event.trigger_type, entity_type=event.entity_type,
                     scope_type=event.scope_type, scope_id=event.scope_id,
                     from_status=event.from_status, to_status=event.to_status)
        matching_workflows = workflows_manager.get_workflows_for_trigger(scopes=event.scopes, **query)
        if event.scopes is None and any(_is_scoped(wf) for wf in matching_workflows):
            scopes = self._event_scopes(event)
            if scopes is not None:
                matching_workflows = workflows_manager.get_workflows_for_trigger(scopes=scopes, **query)
        
        if not matching_workflows:
            logger.debug(f"No workflows match trigger: {event.trigger_type.value}")
            return []

        if event.trigger_type == TriggerType.BEFORE_STATUS_CHANGE:
            matching_workflows = drop_exempted_gates(self._db, event, matching_workflows)
            if not matching_workflows:
                return []
        
        logger.info(f"Found {len(matching_workflows)} matching workflow(s)")
        
        # Build trigger context
        trigger_context = TriggerContext(
            entity_type=event.entity_type.value,
            entity_id=event.entity_id,
            entity_name=event.entity_name,
            trigger_type=event.trigger_type,
            user_email=event.user_email,
            entity_data=event.entity_data,
            from_status=event.from_status,
            to_status=event.to_status,
        )
        
        # Execute workflows
        executor = self._get_workflow_executor()
        executions = []
        
        for workflow in matching_workflows:
            try:
                with _workflow_savepoint(self._db):
                    execution = executor.execute_workflow(
                        workflow=workflow,
                        entity=event.entity_data or {},
                        entity_type=event.entity_type.value,
                        entity_id=event.entity_id,
                        entity_name=event.entity_name,
                        user_email=event.user_email,
                        trigger_context=trigger_context,
                        blocking=blocking,
                    )
                executions.append(execution)
                
                logger.info(
                    f"Workflow '{workflow.name}' executed with status: {execution.status.value}"
                )
            except Exception as e:
                logger.exception(f"Failed to execute workflow '{workflow.name}': {e}")
                if errors is not None:
                    errors.append((workflow, e))
        
        return executions

    def on_create(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire an on_create trigger.
        
        Args:
            entity_type: Type of entity being created
            entity_id: ID of the entity
            entity_name: Name of the entity
            entity_data: Entity data dictionary
            user_email: User performing the action
            scope_type: Scope type (project, catalog, domain)
            scope_id: Scope ID
            blocking: Execute synchronously
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_CREATE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        return self.fire_trigger(event, blocking=blocking)

    def on_update(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire an on_update trigger."""
        event = TriggerEvent(
            trigger_type=TriggerType.ON_UPDATE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        return self.fire_trigger(event, blocking=blocking)

    def on_delete(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire an on_delete trigger."""
        event = TriggerEvent(
            trigger_type=TriggerType.ON_DELETE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        return self.fire_trigger(event, blocking=blocking)

    def on_status_change(
        self,
        entity_type: EntityType,
        entity_id: str,
        from_status: str,
        to_status: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire an on_status_change trigger."""
        event = TriggerEvent(
            trigger_type=TriggerType.ON_STATUS_CHANGE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            from_status=from_status,
            to_status=to_status,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        return self.fire_trigger(event, blocking=blocking)

    def before_create(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
    ) -> Tuple[bool, List[WorkflowExecution]]:
        """Fire a before_create trigger for pre-creation validation.
        
        This is an inline/blocking trigger that runs BEFORE the entity is created.
        Use for compliance checks, naming convention validation, etc.
        
        Args:
            entity_type: Type of entity being created
            entity_id: Proposed ID of the entity (may not exist yet)
            entity_name: Name of the entity
            entity_data: Entity data dictionary to validate
            user_email: User performing the action
            scope_type: Scope type (project, catalog, domain)
            scope_id: Scope ID
            
        Returns:
            Tuple of (all_passed, executions) where:
            - all_passed: True if all workflows succeeded, False if any failed
            - executions: List of workflow executions with detailed results
        """
        event = TriggerEvent(
            trigger_type=TriggerType.BEFORE_CREATE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        logger.info(f"before_create called for {entity_type.value} '{entity_name}' with data: {entity_data}")
        executions = self.fire_trigger(event, blocking=True)
        logger.info(f"before_create returned {len(executions)} executions")
        
        # Check if all workflows passed
        all_passed = all(
            exe.status == ExecutionStatus.SUCCEEDED 
            for exe in executions
        ) if executions else True  # No workflows = pass
        
        return all_passed, executions

    def before_update(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
    ) -> Tuple[bool, List[WorkflowExecution]]:
        """Fire a before_update trigger for pre-update validation.
        
        This is an inline/blocking trigger that runs BEFORE the entity is updated.
        
        Args:
            entity_type: Type of entity being updated
            entity_id: ID of the entity
            entity_name: Name of the entity
            entity_data: Updated entity data dictionary to validate
            user_email: User performing the action
            scope_type: Scope type (project, catalog, domain)
            scope_id: Scope ID
            
        Returns:
            Tuple of (all_passed, executions)

        The gates' assign-tag and remove-tag steps only record their change
        (``deferred_tag_writes``): the update writes them, once it passed, in
        its own transaction (``apply_deferred_tag_writes``), so a blocked or
        failed update leaves no tag change behind.

        A gate whose evaluation raises has no execution. The error is logged
        and audited; when the gate is ``on_error: fail_closed`` this raises
        ``UpdateGateEvaluationError`` (the update is refused), otherwise the
        gate is left out.
        """
        event = TriggerEvent(
            trigger_type=TriggerType.BEFORE_UPDATE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        gate_errors: List[Tuple[ProcessWorkflow, Exception]] = []
        executions = self.fire_trigger(event, blocking=True, errors=gate_errors)
        for workflow, error in gate_errors:
            report_gate_error(event, error, workflow=workflow)
        closed = [
            wf.name for wf, _ in gate_errors if wf.trigger.on_error == GateErrorMode.FAIL_CLOSED
        ]
        if closed:
            raise UpdateGateEvaluationError(closed)

        all_passed = all(
            exe.status == ExecutionStatus.SUCCEEDED 
            for exe in executions
        ) if executions else True

        return all_passed, executions

    def before_status_change(
        self,
        entity_type: EntityType,
        entity_id: str,
        from_status: str,
        to_status: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
    ) -> Tuple[bool, List[WorkflowExecution]]:
        """Fire a before_status_change trigger for pre-transition validation.

        Runs BEFORE the status is persisted. Returns (all_passed, executions)
        so the caller can block the transition when any workflow fails.

        A gate whose evaluation raises has no execution. The error is logged
        and audited; when the gate is ``on_error: fail_closed`` this raises
        ``GateEvaluationError`` (the transition is refused), otherwise the
        gate is left out, as before.
        """
        event = TriggerEvent(
            trigger_type=TriggerType.BEFORE_STATUS_CHANGE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            from_status=from_status,
            to_status=to_status,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        logger.info(
            f"before_status_change called for {entity_type.value} '{entity_name}': "
            f"'{from_status}' -> '{to_status}'"
        )
        gate_errors: List[Tuple[ProcessWorkflow, Exception]] = []
        executions = self.fire_trigger(event, blocking=True, errors=gate_errors)
        for workflow, error in gate_errors:
            report_gate_error(event, error, workflow=workflow)
        closed = [wf.name for wf, _ in gate_errors if wf.trigger.on_error == GateErrorMode.FAIL_CLOSED]
        if closed:
            raise GateEvaluationError(from_status, to_status, closed)

        all_passed = all(
            exe.status == ExecutionStatus.SUCCEEDED
            for exe in executions
        ) if executions else True

        return all_passed, executions

    def before_publish(
        self,
        entity_type: EntityType,
        entity_id: str,
        *,
        entity_version: Optional[str],
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> Tuple[bool, List[WorkflowExecution]]:
        """Run the ``before_publish`` gates of a publication (#996).

        A gate passes when the entity's current version (``entity_version``)
        already has a succeeded run of it. A run of that version waiting for an
        approval is reused, not started again, and blocks. Otherwise (no run
        yet, or only failed, cancelled or stale ones, e.g. a rejected approval)
        a new run starts: it passes when it succeeds at once, else it blocks
        until it is approved and the entity is published again.

        A gate applies to the entity when its scope does (``_publish_gate_applies``).
        Returns ``(all_passed, executions)``, one execution per gate that applies.
        A gate whose evaluation raises has no execution: the error is reported,
        and a ``fail_closed`` gate raises ``PublishGateEvaluationError``.
        """
        event = TriggerEvent(
            trigger_type=TriggerType.BEFORE_PUBLISH,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        gates = [
            wf for wf in self._get_workflows_manager().get_workflows_for_trigger(
                trigger_type=TriggerType.BEFORE_PUBLISH, entity_type=entity_type,
            )
            if _publish_gate_applies(self._db, wf, event, project_id)
        ]
        if not gates:
            return True, []
        trigger_context = TriggerContext(
            entity_type=entity_type.value,
            entity_id=entity_id,
            entity_name=entity_name,
            trigger_type=TriggerType.BEFORE_PUBLISH,
            user_email=user_email,
            entity_data=entity_data,
            entity_version=entity_version,
        )
        from src.repositories.process_workflows_repository import OpenGateRunExistsError

        executor = self._get_workflow_executor()
        executions: List[WorkflowExecution] = []
        gate_errors: List[Tuple[ProcessWorkflow, Exception]] = []
        for workflow in gates:
            try:
                with _workflow_savepoint(self._db):
                    digest = publish_gate_digest(workflow)
                    earlier = _reusable_publish_gate_run(
                        self._db, workflow.id, entity_type.value, str(entity_id), entity_version,
                        digest,
                    )
                    if earlier is not None:
                        executions.append(executor._db_to_model(earlier, workflow.name))
                        continue
                    _close_superseded_gate_runs(
                        self._db, workflow.id, entity_type.value, str(entity_id), entity_version,
                        digest, closed_by=user_email,
                    )
                    try:
                        execution = executor.execute_workflow(
                            workflow=workflow,
                            entity=entity_data or {},
                            entity_type=entity_type.value,
                            entity_id=entity_id,
                            entity_name=entity_name,
                            user_email=user_email,
                            trigger_context=trigger_context.model_copy(
                                update={'gate_digest': digest},
                            ),
                            blocking=True,
                        )
                    except OpenGateRunExistsError as conflict:
                        # A concurrent publication started its run first: reuse that one
                        # (one run, one approval request)
                        current = _conflicting_gate_run(
                            self._db, workflow.id, conflict.gate_key, digest,
                        )
                        if current is None:
                            raise
                        logger.info(
                            f"before_publish gate '{workflow.name}' for {entity_type.value} "
                            f"'{entity_id}' version {entity_version!r}: reusing the run "
                            f"{current.id} ({current.status}) a concurrent publication started"
                        )
                        executions.append(executor._db_to_model(current, workflow.name))
                        continue
                executions.append(execution)
                logger.info(
                    f"before_publish gate '{workflow.name}' for {entity_type.value} "
                    f"'{entity_id}' version {entity_version!r}: {execution.status.value}"
                )
            except Exception as e:
                gate_errors.append((workflow, e))
                # A database error may have aborted the transaction: the next
                # gate and the publication's own write must still run
                _recover_session_after_gate_error(self._db)
        for workflow, error in gate_errors:
            report_gate_error(event, error, workflow=workflow)
        closed = [wf.name for wf, _ in gate_errors if wf.trigger.on_error == GateErrorMode.FAIL_CLOSED]
        if closed:
            raise PublishGateEvaluationError(closed)
        all_passed = all(exe.status == ExecutionStatus.SUCCEEDED for exe in executions)
        return all_passed, executions

    # =========================================================================
    # Publication Triggers
    # =========================================================================

    def on_publish(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire when an entity is published to the marketplace."""
        event = TriggerEvent(
            trigger_type=TriggerType.ON_PUBLISH,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_publish fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    def on_unpublish(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire when an entity is unpublished from the marketplace."""
        event = TriggerEvent(
            trigger_type=TriggerType.ON_UNPUBLISH,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_unpublish fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    # =========================================================================
    # Certification Triggers
    # =========================================================================

    def on_request_certify(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire when certification is requested for an entity."""
        event = TriggerEvent(
            trigger_type=TriggerType.ON_REQUEST_CERTIFY,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        logger.info(f"on_request_certify fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    def on_certify(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire after certification is granted."""
        event = TriggerEvent(
            trigger_type=TriggerType.ON_CERTIFY,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_certify fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    def on_decertify(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire after certification is removed."""
        event = TriggerEvent(
            trigger_type=TriggerType.ON_DECERTIFY,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_decertify fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    # =========================================================================
    # Maturity Triggers
    # =========================================================================

    def on_maturity_change(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        from_level: Optional[int] = None,
        to_level: Optional[int] = None,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire when an entity's maturity level changes.

        The payload carries ``from_maturity_level`` / ``to_maturity_level``, except
        for an asset (table, view, metric view): its levels can come from another
        user's Unity Catalog read, and the payload is stored on the execution and
        shown to approvers. An asset's levels stay in its gated maturity history.
        """
        data = dict(entity_data or {})
        if entity_type in _MATURITY_ASSET_ENTITY_TYPES:
            data.pop("from_maturity_level", None)
            data.pop("to_maturity_level", None)
        else:
            data["from_maturity_level"] = from_level
            data["to_maturity_level"] = to_level
        event = TriggerEvent(
            trigger_type=TriggerType.ON_MATURITY_CHANGE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=data,
            user_email=user_email,
        )
        logger.info(
            f"on_maturity_change fired for {entity_type.value} '{entity_id}': "
            f"level {from_level} -> {to_level}"
        )
        return self.fire_trigger(event, blocking=blocking)

    # =========================================================================
    # Request Triggers
    # =========================================================================

    def on_request_review(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire when a review is requested for an entity.
        
        Used for datasets, data contracts, and data products when a user
        requests a steward or domain owner review.
        
        Args:
            entity_type: Type of entity (dataset, data_contract, data_product)
            entity_id: ID of the entity
            entity_name: Name of the entity
            entity_data: Entity data including request details (message, requester, etc.)
            user_email: User requesting the review
            scope_type: Scope type (project, catalog, domain)
            scope_id: Scope ID
            blocking: Execute synchronously
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_REQUEST_REVIEW,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        logger.info(f"on_request_review fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    def on_request_access(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire when access is requested for an entity.
        
        Used for access grants, project access, and role access requests.
        
        Args:
            entity_type: Type of entity (access_grant, project, etc.)
            entity_id: ID of the entity or request
            entity_name: Name of the entity
            entity_data: Request details (duration, permission level, justification, etc.)
            user_email: User requesting access
            scope_type: Scope type
            scope_id: Scope ID
            blocking: Execute synchronously
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_REQUEST_ACCESS,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        logger.info(f"on_request_access fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    def on_request_publish(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire when publication to the marketplace is requested.
        
        Used for data contracts and data products. Deployment requests fire
        ``on_request_deploy`` instead.
        
        Args:
            entity_type: Type of entity (data_contract, data_product)
            entity_id: ID of the entity
            entity_name: Name of the entity
            entity_data: Request details (target catalog, justification, etc.)
            user_email: User requesting publish
            scope_type: Scope type
            scope_id: Scope ID
            blocking: Execute synchronously
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_REQUEST_PUBLISH,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        logger.info(f"on_request_publish fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    def on_request_deploy(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire when deployment of a data contract to Unity Catalog is requested.
        
        Args:
            entity_type: Type of entity (data_contract)
            entity_id: ID of the entity
            entity_name: Name of the entity
            entity_data: Request details (target catalog and schema, message)
            user_email: User requesting the deployment
            scope_type: Scope type
            scope_id: Scope ID
            blocking: Execute synchronously
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_REQUEST_DEPLOY,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        logger.info(
            "on_request_deploy fired for %s '%s' by %s", entity_type.value, entity_id, user_email
        )
        return self.fire_trigger(event, blocking=blocking)

    def on_request_status_change(
        self,
        entity_type: EntityType,
        entity_id: str,
        from_status: str,
        to_status: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire when a status change is requested (but not yet applied).
        
        Used when users request a status transition that requires approval,
        e.g., draft -> published for datasets or contracts.
        
        Args:
            entity_type: Type of entity
            entity_id: ID of the entity
            from_status: Current status
            to_status: Requested target status
            entity_name: Name of the entity
            entity_data: Request details (justification, etc.)
            user_email: User requesting the change
            scope_type: Scope type
            scope_id: Scope ID
            blocking: Execute synchronously
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_REQUEST_STATUS_CHANGE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            from_status=from_status,
            to_status=to_status,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        logger.info(
            f"on_request_status_change fired for {entity_type.value} '{entity_id}': "
            f"'{from_status}' -> '{to_status}' by {user_email}"
        )
        return self.fire_trigger(event, blocking=blocking)

    def on_request_definition_change(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        *,
        blocking: bool = True,
    ) -> List[WorkflowExecution]:
        """Fire when a change to a metric view's definition is submitted for review (#1124).

        Args:
            entity_type: Type of entity (metric_view: the metric view's asset)
            entity_id: ID of the asset
            entity_name: The metric view's ``catalog.schema.view``
            entity_data: The request (request_id, digests, proposed YAML, justification)
            user_email: User requesting the change
            scope_type: Scope type
            scope_id: Scope ID
            blocking: Execute synchronously

        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_REQUEST_DEFINITION_CHANGE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        logger.info(
            "on_request_definition_change fired for %s '%s' by %s",
            entity_type.value, entity_id, user_email,
        )
        return self.fire_trigger(event, blocking=blocking)

    # =========================================================================
    # Job Lifecycle Triggers
    # =========================================================================

    def on_job_success(
        self,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire when a background job completes successfully.
        
        Args:
            entity_id: Job run ID
            entity_name: Job name
            entity_data: Job details (workflow_id, run_id, duration, etc.)
            user_email: User who triggered the job
            blocking: Execute synchronously (default False for async)
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_JOB_SUCCESS,
            entity_type=EntityType.JOB,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_job_success fired for job '{entity_name}' (run {entity_id})")
        return self.fire_trigger(event, blocking=blocking)

    def on_job_failure(
        self,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire when a background job fails.
        
        Args:
            entity_id: Job run ID
            entity_name: Job name
            entity_data: Job details (workflow_id, run_id, error_message, etc.)
            user_email: User who triggered the job
            blocking: Execute synchronously (default False for async)
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_JOB_FAILURE,
            entity_type=EntityType.JOB,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_job_failure fired for job '{entity_name}' (run {entity_id})")
        return self.fire_trigger(event, blocking=blocking)

    # =========================================================================
    # Subscription Triggers
    # =========================================================================

    def on_subscribe(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire when a user subscribes to an entity.
        
        Args:
            entity_type: Type of entity (dataset, data_product)
            entity_id: ID of the entity
            entity_name: Name of the entity
            entity_data: Subscription details (subscriber_email, reason, etc.)
            user_email: User subscribing
            blocking: Execute synchronously (default False for async)
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_SUBSCRIBE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_subscribe fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    def on_unsubscribe(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire when a user unsubscribes from an entity.
        
        Args:
            entity_type: Type of entity (dataset, data_product)
            entity_id: ID of the entity
            entity_name: Name of the entity
            entity_data: Subscription details
            user_email: User unsubscribing
            blocking: Execute synchronously (default False for async)
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_UNSUBSCRIBE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_unsubscribe fired for {entity_type.value} '{entity_id}' by {user_email}")
        return self.fire_trigger(event, blocking=blocking)

    # =========================================================================
    # Access Lifecycle Triggers
    # =========================================================================

    def on_expiring(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire when an entity is about to expire.
        
        Used for access grants, subscriptions, or any time-limited resources.
        Typically triggered by a scheduled job checking for expiring items.
        
        Args:
            entity_type: Type of entity (access_grant, etc.)
            entity_id: ID of the entity
            entity_name: Name or description of the entity
            entity_data: Details including expiration date, days remaining, etc.
            user_email: User affected by expiration
            blocking: Execute synchronously (default False for async)
            
        Returns:
            List of workflow executions
        """
        event = TriggerEvent(
            trigger_type=TriggerType.ON_EXPIRING,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_expiring fired for {entity_type.value} '{entity_id}'")
        return self.fire_trigger(event, blocking=blocking)

    def on_revoke(
        self,
        entity_type: EntityType,
        entity_id: str,
        entity_name: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        revoked_by: Optional[str] = None,
        *,
        blocking: bool = False,
    ) -> List[WorkflowExecution]:
        """Fire when access or a resource is revoked.
        
        Used for access grants when an admin revokes access before expiration.
        
        Args:
            entity_type: Type of entity (access_grant, etc.)
            entity_id: ID of the entity
            entity_name: Name or description of the entity
            entity_data: Details about the revocation (reason, etc.)
            user_email: User whose access was revoked
            revoked_by: User who performed the revocation
            blocking: Execute synchronously (default False for async)
            
        Returns:
            List of workflow executions
        """
        if entity_data is None:
            entity_data = {}
        entity_data['revoked_by'] = revoked_by
        
        event = TriggerEvent(
            trigger_type=TriggerType.ON_REVOKE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        logger.info(f"on_revoke fired for {entity_type.value} '{entity_id}' (revoked by {revoked_by})")
        return self.fire_trigger(event, blocking=blocking)


def failed_execution_reasons(executions: List[WorkflowExecution]) -> List[Dict[str, Any]]:
    """Why blocking (``before_*``) workflows did not let an operation through.

    One reason per execution that did not succeed: "waiting for approval"
    for paused executions; otherwise the execution's error (the message of
    the step it ended on, e.g. a Fail step), else the error or message of
    its last failed step, else its status.

    Each reason is ``{workflow, text}``; a reason the app writes also has a
    ``code`` and ``params`` (``waiting_for_approval``, the step's own error
    code such as ``rule_entity_load_failed``, ``execution_status``), so the UI
    can show it in the user's language. A text an admin wrote has no code.
    """
    reasons: List[Dict[str, Any]] = []
    for exe in executions:
        if exe.status == ExecutionStatus.SUCCEEDED:
            continue
        code: Optional[str] = None
        params: Dict[str, Any] = {}
        if exe.status == ExecutionStatus.PAUSED:
            step = exe.current_step_name or exe.current_step_id
            reason = f"waiting for approval ({step})"
            code, params = 'waiting_for_approval', {'step': step}
        else:
            reason = exe.error_message
            for step in reversed(exe.step_executions or []):
                if reason:
                    break
                if step.passed is False or step.error_message:
                    data = step.result_data if isinstance(step.result_data, dict) else {}
                    reason = step.error_message or data.get('message')
            if reason:
                code, params = _step_error_code(exe, reason)
            else:
                reason = exe.status.value
                code, params = 'execution_status', {'status': reason}
        entry: Dict[str, Any] = {'workflow': exe.workflow_name, 'text': str(reason)}
        if code:
            entry['code'] = code
            entry['params'] = params
        reasons.append(entry)
    return reasons


def _step_error_code(exe: WorkflowExecution, reason: Any) -> Tuple[Optional[str], Dict[str, Any]]:
    """The code and parameters a step stored with the error shown as ``reason``."""
    for step in reversed(exe.step_executions or []):
        data = step.result_data if isinstance(step.result_data, dict) else {}
        if step.error_message == reason and isinstance(data.get('error_code'), str):
            params = data.get('error_params')
            return data['error_code'], params if isinstance(params, dict) else {}
    return None, {}


def describe_failed_executions(executions: List[WorkflowExecution]) -> str:
    """The reasons of ``failed_execution_reasons`` as one English text."""
    reasons = [
        f"{r['workflow']}: {r['text']}" if r['workflow'] else r['text']
        for r in failed_execution_reasons(executions)
    ]
    return "; ".join(reasons) or "Workflow validation failed"


class StatusChangeBlockedError(CodedValueError):
    """A ``before_status_change`` workflow blocked a status change.

    ``str()`` is the English message; ``code`` and ``params`` (the statuses
    and the reasons of ``failed_execution_reasons``) let the UI show it in the
    user's language.
    """

    code = 'status_change_blocked'

    def __init__(self, from_status: str, to_status: str, executions: List[WorkflowExecution]):
        super().__init__(
            f"Status transition from '{from_status}' to '{to_status}' "
            f"blocked by workflow: {describe_failed_executions(executions)}",
            fromStatus=from_status,
            toStatus=to_status,
            reasons=failed_execution_reasons(executions),
        )

    @classmethod
    def without_reasons(cls, from_status: str, to_status: str) -> 'StatusChangeBlockedError':
        """The error with a generic reason, built without reading the executions."""
        blocked = cls.__new__(cls)
        CodedValueError.__init__(
            blocked,
            f"Status transition from '{from_status}' to '{to_status}' "
            f"blocked by workflow: Workflow validation failed",
            fromStatus=from_status,
            toStatus=to_status,
            reasons=[],
        )
        return blocked


class WorkflowGateBlockedError(CodedValueError):
    """A blocking gate (``before_create`` or ``before_update``) refused an operation.

    Built like ``StatusChangeBlockedError``: ``str()`` is the English message
    from ``describe_failed_executions``; ``params`` has the ``reasons`` of
    ``failed_execution_reasons`` (coded for the reasons the app writes), so the
    UI shows them in the user's language. Callers may add more ``params``.
    """

    def __init__(self, action: str, executions: List[WorkflowExecution], **params: Any):
        super().__init__(
            f"{action} blocked by workflow: {describe_failed_executions(executions)}",
            reasons=failed_execution_reasons(executions),
            **params,
        )


class CreateBlockedError(WorkflowGateBlockedError):
    """A ``before_create`` workflow blocked a creation."""

    code = 'create_blocked'

    def __init__(self, executions: List[WorkflowExecution], **params: Any):
        super().__init__('Creation', executions, **params)


class UpdateBlockedError(WorkflowGateBlockedError):
    """A ``before_update`` workflow blocked an update (the code the assistant tools use too)."""

    code = 'update_blocked'

    def __init__(self, executions: List[WorkflowExecution], **params: Any):
        super().__init__('Update', executions, **params)


class PublishBlockedError(WorkflowGateBlockedError):
    """A ``before_publish`` gate blocked a publication (#996).

    A ``WorkflowGateBlockedError`` like the creation and update refusals (#1158):
    ``str()`` is the English message; ``params.reasons`` are those of
    ``failed_execution_reasons`` ("waiting for approval" while a gate's
    approval is open), so the UI can show them in the user's language.
    """

    code = 'publish_blocked'

    def __init__(self, executions: List[WorkflowExecution]):
        super().__init__('Publishing', executions)

    @classmethod
    def without_reasons(cls) -> 'PublishBlockedError':
        """The error with a generic reason, built without reading the executions."""
        blocked = cls.__new__(cls)
        CodedValueError.__init__(
            blocked, "Publishing blocked by workflow: Workflow validation failed", reasons=[],
        )
        return blocked


class PublishGateEvaluationError(CodedValueError):
    """A ``before_publish`` gate marked ``fail_closed`` could not be evaluated."""

    code = 'publish_gate_error'

    def __init__(self, workflows: List[str]):
        names = f" ({', '.join(workflows)})" if workflows else ""
        super().__init__(
            f"Publishing refused: a workflow gate{names} could not be evaluated. "
            f"Ask an administrator to check the workflow.",
            workflows=workflows,
        )


class GateEvaluationError(CodedValueError):
    """A ``before_status_change`` gate marked ``fail_closed`` could not be evaluated.

    ``str()`` is the English message; ``params`` has the statuses and the
    names of the gates that raised (empty when the gates couldn't be listed).
    """

    code = 'status_change_gate_error'

    def __init__(self, from_status: str, to_status: str, workflows: List[str]):
        names = f" ({', '.join(workflows)})" if workflows else ""
        super().__init__(
            f"Status transition from '{from_status}' to '{to_status}' refused: "
            f"a workflow gate{names} could not be evaluated. Ask an administrator "
            f"to check the workflow.",
            fromStatus=from_status,
            toStatus=to_status,
            workflows=workflows,
        )


class UpdateGateEvaluationError(CodedValueError):
    """A ``before_update`` gate marked ``fail_closed`` could not be evaluated.

    ``str()`` is the English message; ``params`` has the names of the gates
    that raised (empty when the gates couldn't be listed).
    """

    code = 'update_gate_error'

    def __init__(self, workflows: List[str]):
        names = f" ({', '.join(workflows)})" if workflows else ""
        super().__init__(
            f"Update refused: a workflow gate{names} could not be evaluated. "
            f"Ask an administrator to check the workflow.",
            workflows=workflows,
        )


def report_gate_error(
    event: TriggerEvent,
    error: Exception,
    *,
    workflow: Optional[ProcessWorkflow] = None,
) -> None:
    """Log a gate that raised at error level and write it to the audit log.

    ``workflow`` is None when the error came before the gates were known
    (listing them failed).
    """
    mode = workflow.trigger.on_error.value if workflow else None
    name = workflow.name if workflow else None
    statuses = (
        f" ({event.from_status} -> {event.to_status})"
        if event.trigger_type == TriggerType.BEFORE_STATUS_CHANGE else ""
    )
    logger.error(
        f"{event.trigger_type.value} gate error for {event.entity_type.value} "
        f"'{event.entity_id}'{statuses}, workflow {name or '(not listed)'}, "
        f"on_error={mode or 'unknown'}: {error}",
        exc_info=error,
    )
    try:
        from src.controller.audit_manager import log_system_action
        log_system_action(
            username=event.user_email or 'system',
            feature='process-workflows',
            action='GATE_ERROR',
            success=False,
            details={
                'trigger_type': event.trigger_type.value,
                'entity_type': event.entity_type.value,
                'entity_id': event.entity_id,
                'from_status': event.from_status,
                'to_status': event.to_status,
                'workflow_id': workflow.id if workflow else None,
                'workflow_name': name,
                'on_error': mode,
                'error': f"{type(error).__name__}: {error}",
            },
        )
    except Exception as audit_err:  # The audit must never hide the gate decision
        logger.error(f"Could not audit the gate error: {audit_err}", exc_info=True)


def _entity_domain_ids(db: Session, event: TriggerEvent) -> List[str]:
    """The domains the event's product or contract is assigned to (all of them, not only the primary)."""
    if event.entity_type not in (EntityType.DATA_PRODUCT, EntityType.DATA_CONTRACT):
        return []
    from src.db_models.domain_associations import EntityDomainAssociationDb

    rows = (
        db.query(EntityDomainAssociationDb.domain_id)
        .filter(
            EntityDomainAssociationDb.entity_type == event.entity_type.value,
            EntityDomainAssociationDb.entity_id == str(event.entity_id),
        )
        .all()
    )
    return [row[0] for row in rows]


def gate_exemption(
    db: Session,
    event: TriggerEvent,
    exemptions: Optional[GateExemptions],
    domain_ids: Optional[List[str]] = None,
) -> Optional[Tuple[str, str]]:
    """Why a gate is switched off for the event's entity, as ``(kind, id)``, or None.

    ``kind`` is ``data_product`` / ``data_contract`` when the entity itself is
    listed, ``domain`` when one of its domains is. ``domain_ids`` can be passed
    to avoid reading the entity's domains again.
    """
    if exemptions is None or exemptions.is_empty():
        return None
    entity_id = str(event.entity_id)
    if event.entity_type == EntityType.DATA_PRODUCT and entity_id in exemptions.data_products:
        return ('data_product', entity_id)
    if event.entity_type == EntityType.DATA_CONTRACT and entity_id in exemptions.data_contracts:
        return ('data_contract', entity_id)
    if exemptions.domains:
        if domain_ids is None:
            domain_ids = _entity_domain_ids(db, event)
        for domain_id in exemptions.domains:
            if domain_id in domain_ids:
                return ('domain', domain_id)
    return None


def unknown_gate_exemptions(db: Session, exemptions: GateExemptions) -> List[Tuple[str, str]]:
    """The ``(kind, id)`` of every entity ``exemptions`` names that doesn't exist.

    ``kind`` is ``domain``, ``data_product`` or ``data_contract``, as in
    ``gate_exemption``. A switch naming a deleted entity is refused on save.
    """
    from src.db_models.data_contracts import DataContractDb
    from src.db_models.data_domains import DataDomain as DataDomainDb
    from src.db_models.data_products import DataProductDb

    unknown: List[Tuple[str, str]] = []
    for kind, model, ids in (
        ('domain', DataDomainDb, exemptions.domains),
        ('data_product', DataProductDb, exemptions.data_products),
        ('data_contract', DataContractDb, exemptions.data_contracts),
    ):
        if not ids:
            continue
        found = {row[0] for row in db.query(model.id).filter(model.id.in_(ids)).all()}
        unknown.extend((kind, missing) for missing in ids if missing not in found)
    return unknown


def report_gate_skipped(event: TriggerEvent, workflow: ProcessWorkflow, reason: Tuple[str, str]) -> None:
    """Log at info level and audit a gate that was skipped because it is switched off for the entity."""
    kind, ref = reason
    logger.info(
        f"before_status_change gate '{workflow.name}' skipped for {event.entity_type.value} "
        f"'{event.entity_id}' ({event.from_status} -> {event.to_status}): switched off for "
        f"{kind} '{ref}'"
    )
    try:
        from src.controller.audit_manager import log_system_action
        log_system_action(
            username=event.user_email or 'system',
            feature='process-workflows',
            action='GATE_SKIPPED',
            success=True,
            details={
                'entity_type': event.entity_type.value,
                'entity_id': event.entity_id,
                'from_status': event.from_status,
                'to_status': event.to_status,
                'workflow_id': workflow.id,
                'workflow_name': workflow.name,
                'disabled_for': {'kind': kind, 'id': ref},
            },
        )
    except Exception as audit_err:  # The audit must never change the gate decision
        logger.error(f"Could not audit the skipped gate: {audit_err}", exc_info=True)


def drop_exempted_gates(
    db: Session, event: TriggerEvent, workflows: List[ProcessWorkflow]
) -> List[ProcessWorkflow]:
    """The gates of ``workflows`` that apply to the event's entity; skipped ones are reported."""
    if not any(not wf.trigger.disabled_for.is_empty() for wf in workflows):
        return workflows
    domain_ids = _entity_domain_ids(db, event)
    kept = []
    for workflow in workflows:
        reason = gate_exemption(db, event, workflow.trigger.disabled_for, domain_ids)
        if reason:
            report_gate_skipped(event, workflow, reason)
        else:
            kept.append(workflow)
    return kept


def _recover_session_after_gate_error(db: Session) -> None:
    """Make ``db`` usable again after a gate error, if the error broke its transaction.

    A database error while the gates are listed or run (a failed query, a
    dropped connection) leaves the transaction aborted: every later statement
    on the session fails, so neither the fallback lookup of the gates' mode
    nor the status write could run. The gate runs commit their executions as
    they go, so rolling back only drops what that failed run had not committed.
    """
    from sqlalchemy import text

    try:
        db.execute(text("SELECT 1"))
    except Exception:
        logger.error(
            "The gate error left the database session in a failed transaction; rolling it back",
            exc_info=True,
        )
        db.rollback()


@contextmanager
def _workflow_savepoint(db: Session) -> Iterator[None]:
    """Run workflows in a savepoint, so an error undoes only their own writes.

    The caller's change is often not committed yet when its triggers fire (a
    batch import commits once at the end): a full rollback after a workflow's
    database error would drop it while the caller reports it as made. A
    workflow that commits along the way (the executor commits its runs) ends
    the savepoint; after an error the session is then recovered as after a
    gate error, which only drops what was written since that commit. When
    the savepoint can't be taken (the caller's own pending change fails to
    flush), the session is left as it is: the caller's commit then fails.
    """
    savepoint = db.begin_nested()
    try:
        yield
    except Exception:
        if _is_open(db, savepoint):
            savepoint.rollback()
        else:
            _recover_session_after_gate_error(db)
        raise
    if _is_open(db, savepoint):
        if savepoint.is_active and _transaction_usable(db):
            savepoint.commit()
        else:
            # A database error the workflow caught itself: a failed flush ends
            # the savepoint, a failed query on Postgres aborts the transaction
            # (releasing the savepoint would then fail too)
            savepoint.rollback()


def _transaction_usable(db: Session) -> bool:
    """Whether ``db``'s transaction still runs statements (Postgres aborts it on a failure)."""
    from sqlalchemy import text

    try:
        db.execute(text("SELECT 1"))
    except Exception:
        return False
    return True


def _is_open(db: Session, savepoint: Any) -> bool:
    """Whether ``savepoint`` is still in the session's chain of nested transactions."""
    current = db.get_nested_transaction()
    while current is not None:
        if current is savepoint:
            return True
        current = current.parent
    return False


def _gate_in_scope(db: Session, event: TriggerEvent, scope_config: Optional[str]) -> bool:
    """For the fail-closed fallback: leave out a gate whose scope the entity is known to be outside (#1118).
    When the scope can't be read or told, the gate stays (fail closed)."""
    import json
    from src.common.workflow_scope import (
        SCOPE_DOMAIN, resolve_entity_scopes, with_ancestor_domains, workflow_in_scope,
    )

    try:
        config = json.loads(scope_config) if scope_config else None
        if not isinstance(config, dict) or str(config.get('type') or 'all').lower() == 'all':
            return True
        scopes = event.scopes
        if scopes is None:
            with db.begin_nested():
                scopes = resolve_entity_scopes(db, event.entity_type, event.entity_id, event.entity_data)
        if scopes is not None and str(config.get('type') or '').lower() == SCOPE_DOMAIN:
            scopes = with_ancestor_domains(db, scopes)  # a domain scope covers its subtree
        return scopes is None or workflow_in_scope(config, scopes)
    except Exception:
        return True


def _fail_closed_gate_names(
    db: Session, event: TriggerEvent, project_id: Optional[str] = None,
) -> List[str]:
    """Active ``fail_closed`` gates that would match ``event``, read directly from the table.

    Used when listing the gates through the workflows manager raised, so the
    mode of each gate is still honoured. Kept independent of that code path.
    A ``before_publish`` gate counts only where its scope covers the entity
    (``project_id`` is the entity's project); when that can't be told, it counts.
    """
    import json
    from src.db_models.process_workflows import ProcessWorkflowDb

    names: List[str] = []
    rows = db.query(ProcessWorkflowDb).filter(ProcessWorkflowDb.is_active == True).all()  # noqa: E712
    for row in rows:
        try:
            trigger = json.loads(row.trigger_config) if row.trigger_config else {}
        except (TypeError, ValueError):
            continue
        if trigger.get('type') != event.trigger_type.value:
            continue
        if trigger.get('on_error') != GateErrorMode.FAIL_CLOSED.value:
            continue
        entity_types = trigger.get('entity_types') or []
        if entity_types and event.entity_type.value not in entity_types:
            continue
        if event.trigger_type == TriggerType.BEFORE_PUBLISH:
            try:
                scope = json.loads(row.scope_config) if row.scope_config else {}
                # In a savepoint: a failed lookup must not abort the caller's transaction
                with db.begin_nested():
                    covered = _publish_scope_covers(
                        db, (scope or {}).get('type'), (scope or {}).get('ids'), event, project_id,
                    )
            except Exception:  # Can't tell: the gate counts
                covered = True
            if covered:
                names.append(row.name)
            continue
        if not _gate_in_scope(db, event, row.scope_config):
            continue
        if event.trigger_type != TriggerType.BEFORE_STATUS_CHANGE:
            # Statuses and exemptions are before_status_change settings
            names.append(row.name)
            continue
        if trigger.get('from_status') and trigger['from_status'] != event.from_status:
            continue
        if trigger.get('to_status') and trigger['to_status'] != event.to_status:
            continue
        try:
            exemptions = GateExemptions.model_validate(trigger.get('disabled_for') or {})
        except Exception:
            exemptions = None
        try:
            exempted = gate_exemption(db, event, exemptions)
        except Exception:  # Can't tell: the gate stays on
            exempted = None
        if exempted:
            continue
        names.append(row.name)
    return names


def run_update_gates(
    db: Session,
    *,
    entity_type: EntityType,
    entity_id: str,
    entity_name: Optional[str] = None,
    entity_data: Optional[Dict[str, Any]] = None,
    user_email: Optional[str] = None,
) -> Tuple[bool, List[WorkflowExecution]]:
    """Run the ``before_update`` gates of an update; ``(passed, executions)``.

    As ``run_status_gates`` for errors: a gate that raises while it is
    evaluated is logged and audited, and a ``fail_closed`` one refuses the
    update (``UpdateGateEvaluationError``); a ``fail_open`` one (the default)
    is left out. When the gates can't even be listed, the ``fail_closed``
    ones are read straight from the workflows table; if that fails too, the
    mode is unknown and the update proceeds (``(True, [])``, the error is
    still reported).

    Pass the executions to the update (``update_contract_with_relations``):
    it writes the tag changes of the gates' tag steps with its own fields.
    """
    try:
        return get_trigger_registry(db).before_update(
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
    except UpdateGateEvaluationError:
        raise
    except Exception as e:
        event = TriggerEvent(
            trigger_type=TriggerType.BEFORE_UPDATE,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
        report_gate_error(event, e)
        _recover_session_after_gate_error(db)
        try:
            closed = _fail_closed_gate_names(db, event)
        except Exception as lookup_err:
            logger.error(
                f"Could not read the gates' on_error mode after the gate error, "
                f"so the update proceeds: {lookup_err}",
                exc_info=True,
            )
            return True, []
        if closed:
            raise UpdateGateEvaluationError(closed) from e
        return True, []


def run_status_gates(
    db: Session,
    *,
    entity_type: EntityType,
    entity_id: str,
    from_status: str,
    to_status: str,
    entity_name: Optional[str] = None,
    entity_data: Optional[Dict[str, Any]] = None,
    user_email: Optional[str] = None,
    before_gates: Optional[Callable[[], None]] = None,
    close_requests: bool = True,
) -> None:
    """Run the ``before_status_change`` gates of a transition; raise when it must not proceed.

    - A gate that fails (or waits for approval) blocks: ``StatusChangeBlockedError``.
    - A gate that raises while it is evaluated is logged and audited; a
      ``fail_closed`` gate refuses the transition (``GateEvaluationError``),
      a ``fail_open`` one (the default) lets it proceed.
    - When the gates can't even be listed, the ``fail_closed`` ones are read
      straight from the workflows table; if that fails too, the mode is
      unknown and the transition proceeds (the error is still reported).
    - A database error that aborted the session's transaction is rolled back
      first, so the lookup and the status write can still run.

    Before the gates, the certified deprecation guard (enforced in code, not a
    workflow) refuses a direct deprecation of a certified product or contract
    (``CertifiedDeprecationRequiresApprovalError``), so a refused change
    starts no gate approval. ``before_gates`` (the caller's own checks of the
    transition, e.g. the deprecation fields) runs after the guard and before
    the gates: a certified entity is told to request the change before it is
    asked for details, and an invalid change starts no gate approval either.
    When the transition may proceed, the entity's
    open status change requests are closed (``close_open_requests``), so none
    can be approved after the entity left the status it was made from;
    ``close_requests=False`` leaves that to the caller's later status write.
    """
    event = TriggerEvent(
        trigger_type=TriggerType.BEFORE_STATUS_CHANGE,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_name=entity_name,
        entity_data=entity_data,
        user_email=user_email,
        from_status=from_status,
        to_status=to_status,
    )
    from src.controller.certified_deprecation_guard import (
        check_certified_deprecation, close_open_requests,
    )
    check_certified_deprecation(db, event)
    if before_gates is not None:
        before_gates()

    def proceed() -> None:
        if close_requests and entity_type in (EntityType.DATA_PRODUCT, EntityType.DATA_CONTRACT):
            close_open_requests(db, entity_type.value, str(entity_id), to_status, user_email)

    try:
        gate_passed, gate_executions = get_trigger_registry(db).before_status_change(
            entity_type=entity_type,
            entity_id=entity_id,
            from_status=from_status,
            to_status=to_status,
            entity_name=entity_name,
            entity_data=entity_data,
            user_email=user_email,
        )
    except ValueError:
        raise
    except Exception as e:
        report_gate_error(event, e)
        _recover_session_after_gate_error(db)
        try:
            closed = _fail_closed_gate_names(db, event)
        except Exception as lookup_err:
            logger.error(
                f"Could not read the gates' on_error mode after the gate error, "
                f"so the transition proceeds: {lookup_err}",
                exc_info=True,
            )
            proceed()
            return
        if closed:
            raise GateEvaluationError(from_status, to_status, closed) from e
        proceed()
        return
    if not gate_passed:
        try:
            blocked = StatusChangeBlockedError(from_status, to_status, gate_executions)
        except Exception as e:
            # A blocking gate stays blocking even if its message can't be built (#1012)
            logger.error(f"Could not describe the blocking gates: {e}", exc_info=True)
            blocked = StatusChangeBlockedError.without_reasons(from_status, to_status)
        raise blocked
    proceed()


# The gate runs of the current version that are reused rather than started
# again, in this order: a succeeded one lets the publication through, one waiting
# for its approval blocks it. A run left pending or running (it runs inline, so
# only a crash leaves it so) is stale: a new run starts.
_REUSED_GATE_RUN_STATUSES = (ExecutionStatus.SUCCEEDED.value, ExecutionStatus.PAUSED.value)


# A gate run still pending or running after this long is left over from a crash
# (gate runs run inline, within the publish request): it no longer counts as open
_STALE_GATE_RUN_AFTER = timedelta(minutes=15)


def publish_gate_digest(workflow: ProcessWorkflow) -> str:
    """The digest of a ``before_publish`` gate's definition, stored on each of its runs.

    Its steps: their ids, types, configuration and links, in order. A run counts
    for a publication only while the gate's digest is still the one it ran
    (``gate_digest``): editing what the gate checks or who approves it makes
    earlier runs, approvals included, count no more. The name, description,
    scope, ``on_error``, being active and the designer's layout don't count.
    """
    import hashlib
    import json

    steps = sorted(workflow.steps or [], key=lambda st: (st.order, st.step_id))
    body = [
        {
            'step_id': st.step_id,
            'step_type': getattr(st.step_type, 'value', st.step_type),
            'config': st.config or {},
            'on_pass': st.on_pass,
            'on_fail': st.on_fail,
        }
        for st in steps
    ]
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, default=str).encode('utf-8'),
    ).hexdigest()


def _publish_gate_runs(
    db: Session, workflow_id: str, entity_type: str, entity_id: str, version: Optional[str],
    statuses: Tuple[str, ...],
) -> List[Tuple[Any, Dict[str, Any]]]:
    """The ``before_publish`` runs of ``workflow_id`` for this entity and version, newest
    first, with their trigger contexts.

    The run's entity, trigger and version are in its stored trigger context (JSON);
    version ``None`` matches runs stored without one. Only runs in ``statuses`` are
    read, so failed runs piling up don't slow a publication down.
    """
    import json
    from src.db_models.process_workflows import WorkflowExecutionDb

    rows = (
        db.query(WorkflowExecutionDb)
        .filter(
            WorkflowExecutionDb.workflow_id == workflow_id,
            WorkflowExecutionDb.status.in_(statuses),
            # Narrows the rows to parse; the JSON decides
            WorkflowExecutionDb.trigger_context.contains(entity_id),
        )
        .order_by(WorkflowExecutionDb.started_at.desc(), WorkflowExecutionDb.id.desc())
        .all()
    )
    runs = []
    for row in rows:
        try:
            context = json.loads(row.trigger_context or '{}')
        except (TypeError, ValueError):
            continue
        if not isinstance(context, dict):
            continue
        if (
            context.get('trigger_type') == TriggerType.BEFORE_PUBLISH.value
            and context.get('entity_type') == entity_type
            and str(context.get('entity_id')) == entity_id
            and context.get('entity_version') == version
        ):
            runs.append((row, context))
    return runs


def _reusable_publish_gate_run(
    db: Session, workflow_id: str, entity_type: str, entity_id: str, version: Optional[str],
    digest: Optional[str] = None,
) -> Optional[Any]:
    """The ``before_publish`` run of ``workflow_id`` to reuse for this entity and version.

    A succeeded run first, else a paused one (the newest of either); None when
    there is neither. Only a run of the gate's current definition counts: its
    stored ``gate_digest`` is ``digest`` (``publish_gate_digest``). A run of an
    earlier definition, or one stored before runs had a digest, doesn't.
    """
    runs = [
        row for row, context in _publish_gate_runs(
            db, workflow_id, entity_type, entity_id, version, _REUSED_GATE_RUN_STATUSES,
        )
        if context.get('gate_digest') == digest
    ]
    runs.sort(key=lambda r: _REUSED_GATE_RUN_STATUSES.index(r.status))  # stable: newest first
    return runs[0] if runs else None


def _close_superseded_gate_runs(
    db: Session, workflow_id: str, entity_type: str, entity_id: str, version: Optional[str],
    digest: str, *, closed_by: Optional[str],
) -> List[str]:
    """End the open runs of a gate for this entity and version that a new run replaces.

    The gate allows one open run per entity and version (``uq_wf_exec_open_gate_run``),
    so before a new one starts:

    - a paused run of an earlier definition of the gate (its digest differs) is
      cancelled, without its ``on_fail``, and its open approval requests are marked
      handled (``superseded``): approving it would no longer let the version through;
    - a run still pending or running after ``_STALE_GATE_RUN_AFTER`` (left over
      from a crash) is failed.

    A pending or running run younger than that is a publication's run in progress:
    it is left alone (a new run then conflicts with it and reuses it). Committed,
    like the gate runs themselves. Returns the ids of the runs ended.
    """
    import json
    from datetime import timezone as _tz
    from src.common.timestamps import utc_now
    from src.common.workflow_approvals import open_execution_approvals
    from src.db_models.process_workflows import OPEN_GATE_RUN_STATUSES

    now = utc_now()
    ended: List[str] = []
    for row, context in _publish_gate_runs(
        db, workflow_id, entity_type, entity_id, version, OPEN_GATE_RUN_STATUSES,
    ):
        if row.status == ExecutionStatus.PAUSED.value:
            if context.get('gate_digest') == digest:
                continue
            row.status = ExecutionStatus.CANCELLED.value
            row.error_message = 'Superseded: the gate was edited after this run started'
            for notification in open_execution_approvals(db, row.id):
                try:
                    payload = json.loads(notification.action_payload or '{}')
                except (TypeError, ValueError):
                    continue
                if not isinstance(payload, dict) or payload.get('execution_id') != row.id:
                    continue
                payload.update({
                    'handled': True, 'decision': 'superseded', 'handled_by': closed_by,
                    'handled_at': now.isoformat(),
                })
                notification.action_payload = json.dumps(payload)
                notification.read = True
        else:
            started = row.started_at
            if started is not None and started.tzinfo is None:
                started = started.replace(tzinfo=_tz.utc)  # SQLite keeps no zone
            if started is not None and now - started < _STALE_GATE_RUN_AFTER:
                continue
            row.status = ExecutionStatus.FAILED.value
            row.error_message = 'Stale: the gate run did not finish'
        row.finished_at = now
        ended.append(row.id)
    if ended:
        # Committed, as gate runs are: the closure stands even when this publication
        # then reuses a concurrent one's run and is refused (its request rolls back)
        db.commit()
        logger.info(
            f"Ended {len(ended)} superseded or stale before_publish run(s) of workflow "
            f"{workflow_id} for {entity_type} '{entity_id}' version {version!r}: {ended}"
        )
    return ended


def _conflicting_gate_run(
    db: Session, workflow_id: str, gate_key: str, digest: Optional[str],
) -> Optional[Any]:
    """The run of a gate with this ``gate_key`` that a new run conflicted with.

    Only a run of the gate's current definition counts (its ``gate_digest`` is
    ``digest``), as on the normal path (``_reusable_publish_gate_run``). The open
    one; when it has finished meanwhile (the concurrent publication's run failed
    or succeeded at once), the newest finished one, so its outcome decides: a
    failed run blocks, as it would have without the race. When the only run with
    the key is an open one of an earlier definition, that one: it blocks (an open
    run never passes) and is never reused to let the version through. None when no
    run has the key: the conflict is then a gate error (the gate's ``on_error``).
    """
    import json
    from src.db_models.process_workflows import OPEN_GATE_RUN_STATUSES, WorkflowExecutionDb

    runs = (
        db.query(WorkflowExecutionDb)
        .filter(
            WorkflowExecutionDb.workflow_id == workflow_id,
            WorkflowExecutionDb.gate_key == gate_key,
        )
        .order_by(WorkflowExecutionDb.started_at.desc(), WorkflowExecutionDb.id.desc())
        .populate_existing()
        .all()
    )

    def current_definition(run: Any) -> bool:
        try:
            context = json.loads(run.trigger_context or '{}')
        except (TypeError, ValueError):
            return False
        return isinstance(context, dict) and context.get('gate_digest') == digest

    current = [r for r in runs if current_definition(r)]
    open_current = [r for r in current if r.status in OPEN_GATE_RUN_STATUSES]
    if open_current or current:
        return (open_current or current)[0]
    # Only an open run of an earlier definition (young, so it wasn't closed as stale):
    # it decides nothing, but while it is open no run of the current one can start. An
    # open run never counts as passed, so returning it blocks this publication; the
    # next attempt after it has ended starts a run of the current definition.
    open_other = [r for r in runs if r.status in OPEN_GATE_RUN_STATUSES]
    return open_other[0] if open_other else None


def _publish_gate_applies(
    db: Session, workflow: ProcessWorkflow, event: TriggerEvent, project_id: Optional[str],
) -> bool:
    """Whether a ``before_publish`` gate's scope covers the event's entity.

    ``all`` covers every entity; ``domain`` an entity assigned to one of its
    domains (primary or additional); ``project`` an entity of one of its projects.
    A ``catalog`` scope has no product or contract to match, so it covers every
    entity: a gate errs on the side of blocking.
    """
    scope = workflow.scope
    scope_type = getattr(getattr(scope, 'type', None), 'value', getattr(scope, 'type', None))
    return _publish_scope_covers(db, scope_type, getattr(scope, 'ids', None), event, project_id)


def _publish_scope_covers(
    db: Session, scope_type: Optional[str], ids: Optional[List[Any]],
    event: TriggerEvent, project_id: Optional[str],
) -> bool:
    """``_publish_gate_applies`` for a scope given as its type and ids."""
    if scope_type in (None, 'all', 'catalog'):
        return True
    wanted = {str(i) for i in (ids or [])}
    if scope_type == 'domain':
        from src.common.workflow_scope import SCOPE_DOMAIN, with_ancestor_domains

        domains = {str(d) for d in _entity_domain_ids(db, event)}
        # A domain scope covers its subtree (#1118): the entity's domains and their ancestors
        expanded = with_ancestor_domains(db, {SCOPE_DOMAIN: domains}) or {}
        return bool(wanted & set(expanded.get(SCOPE_DOMAIN) or domains))
    if scope_type == 'project':
        return project_id is not None and str(project_id) in wanted
    return True


def _gate_run_session(db: Session) -> Session:
    """A session of its own for the ``before_publish`` gate runs of ``db``'s request.

    On the same bind as ``db``: in the app that's the engine, so the runs get a
    connection and transaction of their own, and committing them leaves the
    caller's pending writes alone. (Tests bind ``db`` to a connection with an open
    transaction; the gate session then joins it, as the test sessions do.)
    """
    return Session(bind=db.get_bind(), autoflush=False, expire_on_commit=False)


def _commit_gate_runs(gate_db: Session) -> None:
    """Commit the gate session's runs; when that fails, roll it back and log it."""
    try:
        gate_db.commit()
    except Exception as e:
        logger.error(f"Could not commit the before_publish gate runs: {e}", exc_info=True)
        gate_db.rollback()


def run_publish_gates(
    db: Session,
    *,
    entity_type: EntityType,
    entity_id: str,
    entity_version: Optional[str],
    entity_name: Optional[str] = None,
    entity_data: Optional[Dict[str, Any]] = None,
    user_email: Optional[str] = None,
    project_id: Optional[str] = None,
) -> None:
    """Run the ``before_publish`` gates of a publication; raise when it must not proceed.

    Every path that takes an entity from unpublished to published calls this
    before it writes (#996). A gate that fails, or waits for its approval, blocks:
    ``PublishBlockedError``. A gate that raises is reported; a ``fail_closed``
    one refuses the publication (``PublishGateEvaluationError``), a ``fail_open``
    one lets it proceed. When the gates can't even be listed, the ``fail_closed``
    ones are read straight from the workflows table, as for status gates.

    The gates run in a session of their own (``_gate_run_session``): their runs,
    approval requests and closed superseded runs are committed there, and stand
    when the publication is then refused. The caller's pending writes stay in the
    caller's transaction: a gate never commits them.
    """
    event = TriggerEvent(
        trigger_type=TriggerType.BEFORE_PUBLISH,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_name=entity_name,
        entity_data=entity_data,
        user_email=user_email,
    )
    gate_db = _gate_run_session(db)
    try:
        try:
            passed, executions = get_trigger_registry(gate_db).before_publish(
                entity_type, entity_id, entity_version=entity_version, entity_name=entity_name,
                entity_data=entity_data, user_email=user_email, project_id=project_id,
            )
            # The outcome is decided: a failed commit of the runs is logged, and it doesn't
            # turn a blocked publication into a gate error (which fail_open would pass)
            _commit_gate_runs(gate_db)
        except PublishGateEvaluationError:
            _commit_gate_runs(gate_db)  # the runs that did run stand
            raise
    except PublishGateEvaluationError:
        raise
    except Exception as e:
        # Listing the gates or checking their scope raised (a ValueError too)
        report_gate_error(event, e)
        _recover_session_after_gate_error(gate_db)
        try:
            closed = _fail_closed_gate_names(db, event, project_id)
        except Exception as lookup_err:
            logger.error(
                f"Could not read the gates' on_error mode after the gate error, "
                f"so the publication proceeds: {lookup_err}",
                exc_info=True,
            )
            return
        if closed:
            raise PublishGateEvaluationError(closed) from e
        return
    finally:
        gate_db.close()
    if not passed:
        try:
            blocked = PublishBlockedError(executions)
        except Exception as e:
            logger.error(f"Could not describe the blocking gates: {e}", exc_info=True)
            blocked = PublishBlockedError.without_reasons()
        raise blocked


def publish_gate_inputs(row: Any) -> Dict[str, Any]:
    """The ``run_publish_gates`` arguments taken from a product or contract row."""
    return {
        'entity_id': str(getattr(row, 'id', '')),
        'entity_version': getattr(row, 'version', None),
        'entity_name': getattr(row, 'name', None),
        'entity_data': {
            'name': getattr(row, 'name', None),
            'version': getattr(row, 'version', None),
            'status': getattr(row, 'status', None),
        },
        'project_id': getattr(row, 'project_id', None),
    }


def get_trigger_registry(db: Session) -> TriggerRegistry:
    """Get a trigger registry instance.

    Args:
        db: Database session

    Returns:
        TriggerRegistry instance
    """
    return TriggerRegistry(db)


def fire_trigger_safe(
    db: Session,
    method: str,
    *,
    entity_type: EntityType,
    entity_id: str,
    entity_name: Optional[str] = None,
    entity_data: Optional[Dict[str, Any]] = None,
    user_email: Optional[str] = None,
    from_status: Optional[str] = None,
    to_status: Optional[str] = None,
    blocking: bool = False,
) -> None:
    """Fire a trigger method on the registry, logging and swallowing errors.

    Convenience wrapper that eliminates repetitive try/except blocks in routes.

    Args:
        db: Database session
        method: Name of the TriggerRegistry method (e.g. "on_create", "on_delete")
        entity_type: Entity type enum value
        entity_id: ID of the entity
        entity_name: Display name of the entity
        entity_data: Additional entity data dict
        user_email: User performing the action
        from_status: Previous status (for status-change triggers)
        to_status: New status (for status-change triggers)
        blocking: Whether to execute synchronously
    """
    try:
        registry = get_trigger_registry(db)
        kwargs: Dict[str, Any] = {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "entity_name": entity_name,
            "entity_data": entity_data,
            "user_email": user_email,
        }
        if from_status is not None:
            kwargs["from_status"] = from_status
        if to_status is not None:
            kwargs["to_status"] = to_status
        if method not in ("before_create", "before_update", "before_status_change"):
            kwargs["blocking"] = blocking
        # A database error undoes only the trigger's writes: the caller's change
        # stays, and an ODPS import goes on to the next product
        with _workflow_savepoint(db):
            getattr(registry, method)(**kwargs)
    except Exception as e:
        logger.warning(f"{method} trigger failed for {entity_type.value} {entity_id}: {e}")


# ============================================================================
# Entity Data Enrichment Helpers
# ============================================================================
#
# Workflow authors reference entity attributes in webhook ``body_template``s
# via ``${entity.<field>}`` substitution. For data-product triggers we
# pre-resolve the underlying DP's output ports into structured records so
# templates can reach catalog/schema/table without each author re-parsing
# ODPS ``asset_identifier`` strings.


def enrich_entity_data_with_data_product(
    entity_data: Dict[str, Any],
    data_product,
) -> Dict[str, Any]:
    """Enrich ``entity_data`` with output-port-derived fields from a DP.

    Adds two keys (only when not already supplied — caller wins):

    - ``output_ports``: list of ``{name, catalog, schema, table, fqn}``
      dicts, one per OutputPortDb whose ``asset_identifier`` parses as
      a 3-part Unity Catalog reference (``catalog.schema.table``). Ports
      without a usable identifier are skipped so the workflow author
      never sees half-formed rows.
    - ``catalogs``: sorted, deduplicated list of catalog names across
      every usable output port. Empty list when the DP has no parseable
      ports.

    The function is intentionally tolerant: a missing ``output_ports``
    relationship, ``None`` identifiers, or non-3-part identifiers are
    all logged at debug-level and silently skipped. Failures here must
    never break the trigger-fire path that wraps this call.

    Args:
        entity_data: The entity_data dict to mutate. Returned for
            convenience; mutation is in place. Caller-supplied keys
            (``output_ports``/``catalogs``) are preserved.
        data_product: Resolved ``DataProductDb`` row. May be ``None``,
            in which case the function is a no-op.

    Returns:
        The (possibly mutated) ``entity_data`` dict.
    """
    if data_product is None:
        return entity_data

    ports = getattr(data_product, 'output_ports', None) or []
    parsed_ports: List[Dict[str, Any]] = []
    catalogs_seen: set = set()

    for port in ports:
        identifier = getattr(port, 'asset_identifier', None)
        if not identifier or not isinstance(identifier, str):
            continue
        parts = identifier.split('.')
        # Require exactly catalog.schema.table — anything else is a
        # non-UC asset (file path, job id, etc.) and isn't useful to a
        # webhook template that wants per-catalog grants.
        if len(parts) != 3:
            logger.debug(
                "Skipping output port '%s' on DP %s: asset_identifier "
                "'%s' did not parse as catalog.schema.table",
                getattr(port, 'name', '?'),
                getattr(data_product, 'id', '?'),
                identifier,
            )
            continue
        catalog, schema, table = parts
        parsed_ports.append({
            'name': getattr(port, 'name', None) or '',
            'catalog': catalog,
            'schema': schema,
            'table': table,
            'fqn': identifier,
        })
        catalogs_seen.add(catalog)

    if 'output_ports' not in entity_data:
        entity_data['output_ports'] = parsed_ports
    if 'catalogs' not in entity_data:
        entity_data['catalogs'] = sorted(catalogs_seen)

    return entity_data



def _log_workflow_failure(execution: WorkflowExecution) -> None:
    """Log a failed workflow execution without exposing sensitive error details to the requester.

    Extracts the error message from the first failed step or the execution error, logs it as
    a warning for admins/debugging, and does NOT expose it to the requester (who only gets
    the error code).
    """
    step_error = next(
        (s.error_message for s in execution.step_executions
         if s.passed is False and s.error_message),
        None,
    )
    logger.warning(
        f"Request workflow '{execution.workflow_name}' failed (execution {execution.id}): "
        f"{step_error or execution.error_message}"
    )


def request_workflow_outcome(executions: List[WorkflowExecution]) -> Dict[str, Any]:
    """Outcome of the workflows a request (review, publish, ...) triggered.

    Returns ``workflow_triggered`` (a workflow took the request and didn't
    fail), and when a workflow ran, ``execution_id`` and ``workflow_status``.
    A request workflow runs until it pauses for an approval, so an execution
    that has already failed means nobody was asked to decide (e.g. no
    approver could be resolved) and the request goes no further.

    Distinguishes three cases:
    - Total failure: ALL matching executions failed → workflow_triggered=false, status=failed
    - Partial failure: ANY paused/succeeded AND at least one failed → workflow_triggered=true,
      status=partially_failed, plus failed workflow names
    - No failures: workflow_triggered=true, status=execution's actual status

    The requester gets ``workflow_error_code`` and ``workflow_error_params``
    only: a step's error can be an exception's text (SQL, identifiers), so it
    stays in the server log and in the execution, where admins can open it.
    """
    if not executions:
        return {"workflow_triggered": False}

    failed_execs = [e for e in executions if e.status == ExecutionStatus.FAILED]
    non_failed_execs = [e for e in executions if e.status != ExecutionStatus.FAILED]

    # Total failure: all executions failed
    if failed_execs and not non_failed_execs:
        failed = failed_execs[0]
        _log_workflow_failure(failed)
        outcome: Dict[str, Any] = {
            "workflow_triggered": False,
            "execution_id": failed.id,
            "workflow_status": failed.status.value,
            "workflow_error_code": "request_workflow_failed",
            "workflow_error_params": {"workflow": failed.workflow_name},
        }
        return outcome

    # Partial failure: some paused/succeeded AND at least one failed
    if failed_execs and non_failed_execs:
        # Log the failures but don't block the request
        for failed in failed_execs:
            _log_workflow_failure(failed)
        failed_names = [e.workflow_name for e in failed_execs]
        outcome: Dict[str, Any] = {
            "workflow_triggered": True,
            "execution_id": non_failed_execs[0].id,
            "workflow_status": "partially_failed",
            "workflow_error_code": "request_workflow_partially_failed",
            "workflow_error_params": {"failed_workflows": failed_names},
        }
        return outcome

    # No failures: use the first execution (should be paused or succeeded)
    execution = executions[0]
    outcome = {
        "workflow_triggered": True,
        "execution_id": execution.id,
        "workflow_status": execution.status.value,
    }
    return outcome


def request_submitted_message(request_kind: str, outcome: Dict[str, Any]) -> str:
    """API message for a submitted request, given its ``request_workflow_outcome``."""
    if outcome.get("workflow_status") == ExecutionStatus.FAILED.value:
        return (
            f"{request_kind} request submitted, but its workflow could not start. "
            "Please contact an administrator."
        )
    return f"{request_kind} request submitted successfully"
