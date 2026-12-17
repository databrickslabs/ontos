"""
Workflow Executor for executing process workflows.

Handles step-by-step execution with branching, including:
- Validation steps (using compliance DSL)
- Approval steps (creates approval requests)
- Notification steps
- Tag assignment/removal
- Conditional branching
- Script execution
"""

import copy
import json
import re
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from sqlalchemy import update as sa_update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.timestamps import utc_now
from src.db_models.process_workflows import WorkflowStepDb, WorkflowExecutionDb
from src.models.process_workflows import (
    coerce_flag,
    is_best_effort_step_type,
    ProcessWorkflow,
    WorkflowStep,
    WorkflowExecution,
    WorkflowExecutionCreate,
    TriggerContext,
    TriggerType,
    StepType,
    ExecutionStatus,
    StepExecutionStatus,
    WorkflowStepExecutionResult,
    ends_process_run,
    is_conditional_step_type,
)
from src.repositories.process_workflows_repository import workflow_execution_repo
from src.common.api_errors import CodedValueError

if TYPE_CHECKING:
    from src.controller.lifecycle_fields import DeprecationDetails
from src.common.logging import get_logger
from src.controller.notifications_manager import principal_identity
from src.common.workflow_notification_texts import (
    DEFAULT_TEMPLATE_MESSAGE,
    DEFAULT_TEMPLATE_TITLE,
    LIFECYCLE_TEMPLATES,
    TEMPLATE_MESSAGES,
    TEMPLATE_TITLES,
    approval_notification_i18n,
    lifecycle_notice,
    notification_step_i18n,
    status_change_decision_notice,
)

logger = get_logger(__name__)

# Statuses from which a recorded run may start its steps; any other is final or paused
_STARTABLE_STATUSES = ('pending', 'running')


def _render_template_value(value: Any) -> str:
    """Render a substitution value. Lists/dicts are JSON-serialized so webhook
    body templates can interpolate `${entity.consumer_principals}` and receive
    a valid JSON array of `{type, value}` objects (piping consumer_principals
    + on_behalf_of into the external runbook webhook body)."""
    if value is None:
        return ''
    if isinstance(value, (list, dict)):
        try:
            return json.dumps(value, default=str)
        except Exception:
            return str(value)
    return str(value)


def substitute_template(template: str, context: 'StepContext') -> str:
    """Replace ${variable} and {{variable}} placeholders with context values.

    Supports:
      ${entity_name}, ${entity_type}, ${entity_id}, ${user_email},
      ${workflow_name}, ${workflow_id}, ${execution_id},
      ${entity.field}              - flat scalars + JSON-serialized lists/dicts
      ${entity.field.subfield}     - nested dict path
      ${step_results.step_id.field[.sub...]}
      ${context.<key>[.<sub>...]}  - nested path into StepContext attributes
                                     (e.g. ${context.on_behalf_of.value}).
                                     Top-level scalar attrs like
                                     ${context.entity_type} also work.
      ${template.<ref>}            - compliance template field value (stored value
                                     else field default); requires context.template_values
    """
    import re

    flat_subs = {
        'entity_type': context.entity_type,
        'entity_id': context.entity_id,
        'entity_name': context.entity_name or '',
        'user_email': context.user_email or '',
        'workflow_name': context.workflow_name,
        'workflow_id': context.workflow_id,
        'execution_id': context.execution_id,
    }

    def _walk_dict(obj: Any, parts: List[str]) -> Optional[str]:
        for part in parts:
            if isinstance(obj, dict):
                obj = obj.get(part)
            else:
                return None
            if obj is None:
                return None
        return _render_template_value(obj)

    def _lookup_context(parts: List[str]) -> Optional[str]:
        """Resolve ${context.<attr>[.<sub>...]} by walking StepContext attrs."""
        if not parts:
            return None
        head, rest = parts[0], parts[1:]
        if not hasattr(context, head):
            return None
        obj: Any = getattr(context, head)
        if obj is None:
            return None
        for part in rest:
            if isinstance(obj, dict):
                obj = obj.get(part)
            elif obj is None:
                return None
            else:
                obj = getattr(obj, part, None)
            if obj is None:
                return None
        return _render_template_value(obj)

    def _replace(match):
        var_name = match.group(1)
        # 1) flat top-level scalars
        if var_name in flat_subs:
            return _render_template_value(flat_subs[var_name])
        # 2) namespaced paths
        if '.' in var_name:
            head, _, tail = var_name.partition('.')
            parts = tail.split('.') if tail else []
            if head == 'entity':
                resolved = _walk_dict(context.entity, parts)
                if resolved is not None:
                    return resolved
            elif head == 'step_results':
                resolved = _walk_dict(context.step_results, parts)
                if resolved is not None:
                    return resolved
            elif head == 'context':
                resolved = _lookup_context(parts)
                if resolved is not None:
                    return resolved
            elif head == 'template':
                # Resolve ${template.<ref>} from context.template_values
                if context.template_values and parts:
                    ref = parts[0]  # Just the first part (reference_id)
                    if ref in context.template_values:
                        return _render_template_value(context.template_values[ref])
        # leave placeholder intact when unresolved
        return match.group(0)

    # Support both ${var} and {{var}} syntax
    result = re.sub(r'\$\{([^}]+)\}', _replace, template)
    result = re.sub(r'\{\{([^}]+)\}\}', _replace, result)
    return result


@dataclass
class StepContext:
    """Context for step execution."""
    entity: Dict[str, Any]
    entity_type: str
    entity_id: str
    entity_name: Optional[str]
    user_email: Optional[str]
    trigger_context: Optional[TriggerContext]
    execution_id: str
    workflow_id: str
    workflow_name: str
    step_results: Dict[str, Any]  # Results from previous steps
    # subscribe-on-behalf-of-group/SP. Resolved via
    # ${context.on_behalf_of.value|.type|.display} in webhook bodies +
    # grant_permissions principal_variable. None when subscribing for self.
    on_behalf_of: Optional[Dict[str, str]] = None
    # Id of the step being executed (WorkflowStep.step_id), set by the
    # executor before each step
    step_id: Optional[str] = None
    # Pre-resolved compliance template values: {reference_id: effective_value}.
    # Used by substitute_template to resolve ${template.<ref>}.
    template_values: Optional[Dict[str, Any]] = None


def build_template_values(db: Session, entity_type: str, entity_id: str) -> Dict[str, Any]:
    """Build compliance template values for an entity.

    Returns a dict mapping reference_id -> effective_value (stored value else field default).
    Returns empty dict on error (non-fatal; workflow continues).

    Args:
        db: Database session
        entity_type: Entity type (e.g., 'data_product')
        entity_id: Entity ID

    Returns:
        Dict[reference_id, effective_value]. Empty on error.
    """
    try:
        # Import here to avoid circular dependency
        from src.controller.compliance_templates_manager import compliance_templates_manager

        # read_for_entity returns EntityComplianceRead with .values and .fields. In a
        # savepoint: a failed read rolls back only itself, not the workflow run's session
        with db.begin_nested():
            compliance_data = compliance_templates_manager.read_for_entity(
                db,
                entity_type=entity_type,
                entity_id=entity_id,
            )

        if not compliance_data:
            return {}

        result: Dict[str, Any] = {}

        # Build a map of reference_id -> field default
        field_defaults: Dict[str, Any] = {}
        if compliance_data.fields:
            for field in compliance_data.fields:
                ref_id = getattr(field, 'reference_id', None)
                default = getattr(field, 'default_value', None)
                if ref_id:
                    field_defaults[ref_id] = default

        # Apply stored values (override defaults)
        if compliance_data.values:
            for val in compliance_data.values:
                ref_id = getattr(val, 'reference_id', None)
                stored_val = getattr(val, 'value', None)
                if ref_id is not None:
                    result[ref_id] = stored_val

        # Fill in defaults for fields with no stored value
        for ref_id, default in field_defaults.items():
            if ref_id not in result:
                result[ref_id] = default

        return result
    except Exception as e:
        logger.warning(
            f"Failed to build template values for {entity_type} {entity_id}: {e}"
        )
        return {}


@dataclass
class StepResult:
    """Result of step execution."""
    passed: bool
    message: Optional[str] = None
    data: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    blocking: bool = False  # If True, workflow pauses (e.g., approval)
    # Set by a Conditional that evaluated cleanly: the step passed, and its
    # result picks on_pass (True) or on_fail (False). None: follow ``passed``.
    branch: Optional[bool] = None
    # A failure the run went on past (a best-effort step with fail_flow_on_failure off).
    # The step is recorded as failed, but the run succeeded: the UI shows it as non-fatal.
    non_fatal: bool = False

    def takes_pass_branch(self) -> bool:
        return self.passed if self.branch is None else self.branch

    def context_entry(self) -> Dict[str, Any]:
        """This result as later steps see it in ``step_results``."""
        entry: Dict[str, Any] = {'passed': self.passed, 'message': self.message, 'data': self.data}
        if self.branch is not None:
            entry['branch'] = 'true' if self.branch else 'false'
        if self.non_fatal:
            entry['non_fatal'] = True
        return entry


# Key of a step execution's result data that marks a non-fatal failure (see StepResult.non_fatal)
NON_FATAL_DATA_KEY = 'non_fatal'


def _recorded_data(result: StepResult, data: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The result data stored with a step execution, with the non-fatal marker when set.

    ``data`` is what the step records (the pause record's data for a blocking step).
    """
    if not result.non_fatal:
        return data
    return {**(data or {}), NON_FATAL_DATA_KEY: True}


def _next_step_id(
    workflow: 'ProcessWorkflow', step: 'WorkflowStep', result: StepResult,
    continue_on_failure: bool = False,
) -> Optional[str]:
    """The step to run after ``step``: none after a Pass or Fail step, else its branch.

    A conditional's branches are its true and false results, so a condition that
    couldn't be evaluated has no branch: the run ends there, failed. A non-fatal
    failure (``continue_on_failure``) continues via ``on_pass``; a fatal failure
    follows its ``on_fail`` as before.
    """
    if ends_process_run(getattr(workflow, 'workflow_type', None), step.step_type):
        return None
    # So does a step a before_update gate can't run (update_gate_step_refusal),
    # whatever its on_fail: a branch to a Pass step would let the update through
    if (result.data or {}).get('error_code') == UPDATE_GATE_STEP_NOT_ALLOWED:
        return None
    if is_conditional_step_type(step.step_type) and result.branch is None:
        return None
    if continue_on_failure and not result.passed:
        return step.on_pass
    return step.on_pass if result.takes_pass_branch() else step.on_fail


def _json_safe(value: Any) -> Any:
    """``value`` if result data can store it as JSON, else its text."""
    return value if value is None or isinstance(value, (bool, int, float, str)) else str(value)


class StepHandler(ABC):
    """Base class for step handlers."""

    def __init__(self, db: Session, config: Dict[str, Any]):
        self._db = db
        self._config = config

    @abstractmethod
    def execute(self, context: StepContext) -> StepResult:
        """Execute the step.
        
        Args:
            context: Step execution context
            
        Returns:
            StepResult with execution outcome
        """
        pass


# Step error code of an approval rejected without a reason
APPROVAL_REJECTED = 'approval_rejected'
# An admin cancelled a paused approval (#1119): the step's reason and error code
APPROVAL_CANCELLED_BY_ADMIN = 'cancelled_by_admin'


def approver_key(target: str, role_id: Optional[str]) -> str:
    """Identifies one resolved notification target of an approval step (#1119)."""
    return f"role:{role_id}" if role_id else f"principal:{str(target).strip().lower()}"


# Keys of a decided approval's step record that are not the approver's fields:
# the entry later steps see has ``decision`` and the fields the approver sent.
_APPROVAL_RECORD_KEYS = frozenset({
    'approval_result', 'responded_by', 'decisions', 'error_code', 'error_params',
})


# The run context's tags when a step paused the run, kept in the pause record's
# result_data: tag steps may change them only in the context, and a resume
# rebuilds the entity from the trigger's snapshot
_CONTEXT_TAGS_KEY = '_context_tags'

# Reserved keys of result_data that are stored for the engine only: API
# responses leave them out
_RESERVED_RESULT_KEYS = frozenset({_CONTEXT_TAGS_KEY})


def public_result_data(text: Optional[str]) -> Optional[Dict[str, Any]]:
    """A step execution's stored result_data as the API returns it: the parsed
    JSON without the reserved keys. None when nothing was stored."""
    if not text:
        return None
    data = json.loads(text)
    if not isinstance(data, dict):
        return data
    return {k: v for k, v in data.items() if k not in _RESERVED_RESULT_KEYS}


def _pause_result_data(result: 'StepResult', context: 'StepContext') -> Optional[Dict[str, Any]]:
    """The result_data stored for a step that paused the run: its data plus the
    context's tags, which ``resume_workflow`` puts back."""
    tags = context.entity.get('tags') if isinstance(context.entity, dict) else None
    if not isinstance(tags, dict):
        return result.data
    return {**(result.data or {}), _CONTEXT_TAGS_KEY: dict(tags)}


def _json_object(text: Optional[str]) -> Dict[str, Any]:
    """A stored JSON object (e.g. a step execution's result_data), else {}."""
    try:
        data = json.loads(text) if text else {}
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class _ReviewStepRefused(Exception):
    """A lifecycle step of a product review outcome was refused."""


class RuleEntityLoadError(RuntimeError):
    """The stored entity a rule needs could not be loaded.

    Carries a stable code and parameters next to the English message, so the
    UI can show the step's error in the user's language.
    """

    code = 'rule_entity_load_failed'

    def __init__(self, entity_type: Optional[str], entity_id: Optional[str]):
        self.params = {'entityType': entity_type, 'entityId': entity_id}
        super().__init__(f"Could not load {entity_type} {entity_id} to evaluate the rule")


class RuleEntityNotFoundError(RuntimeError):
    """The entity a rule is about no longer exists (or never did).

    Same shape as ``RuleEntityLoadError``: a stable code and parameters next
    to the English message.
    """

    code = 'rule_entity_not_found'

    def __init__(self, entity_type: Optional[str], entity_id: Optional[str]):
        self.params = {'entityType': entity_type, 'entityId': entity_id}
        super().__init__(f"{entity_type} {entity_id} was not found, so the rule can't be evaluated")


class RuleWhereEvaluationError(RuntimeError):
    """A policy's WHERE clause could not be evaluated on the step's entity.

    In a compliance run such an entity is only left unchecked; in a workflow
    "not applicable" would follow ``on_pass``, so a broken WHERE would let a
    gate pass. The step fails instead. Same shape as ``RuleEntityLoadError``.
    """

    code = 'rule_where_evaluation_failed'

    def __init__(
        self, policy_name: Optional[str], entity_type: Optional[str], entity_id: Optional[str],
    ):
        self.params = {'policyName': policy_name, 'entityType': entity_type, 'entityId': entity_id}
        super().__init__(
            f"The WHERE clause of policy '{policy_name}' could not be evaluated "
            f"on {entity_type} {entity_id}"
        )


def _rule_step_error(error: Exception, data: Optional[Dict[str, Any]] = None) -> 'StepResult':
    """Failed result of a rule step (validation, conditional, policy check).

    Errors with a code (``RuleEntityLoadError``) also put it in the result
    data, as ``error_code`` / ``error_params``; the English text stays in
    ``error``.
    """
    data = dict(data or {})
    code = getattr(error, 'code', None)
    if code:
        data['error_code'] = code
        data['error_params'] = getattr(error, 'params', {})
    return StepResult(passed=False, error=str(error), data=data or None)


def _trigger_type(context: 'StepContext') -> Optional[str]:
    """The step's trigger type as a string (``before_update``...), None without one."""
    trigger_type = getattr(getattr(context, 'trigger_context', None), 'trigger_type', None)
    return getattr(trigger_type, 'value', trigger_type)


# Legacy entity type names of an asset ("dataset" was merged into assets). Tags of an
# asset are stored under ``asset``, where its detail page and search entry read them.
_ASSET_ENTITY_ALIASES = frozenset({'asset', 'Asset', 'dataset', 'Dataset'})


# Workflow entity types an asset's events fire as (maturity changes, metric view
# change requests). With the asset's id in the payload, their tags go on the asset.
_ASSET_EVENT_ENTITY_TYPES = frozenset({'table', 'view', 'metric_view'})


def _payload_asset_id(db: Session, context: 'StepContext') -> Optional[str]:
    """The id of the stored asset the event's payload names (``asset_id``, from the
    trigger's payload, else the step context's), None without one."""
    from src.db_models.assets import AssetDb

    trigger_data = getattr(getattr(context, 'trigger_context', None), 'entity_data', None)
    for data in (trigger_data, context.entity):
        raw = data.get('asset_id') if isinstance(data, dict) else None
        if not raw:
            continue
        try:
            asset_uuid = uuid.UUID(str(raw))
        except (TypeError, ValueError, AttributeError):
            continue
        # A deleted asset (a request decided later) gets no tag nobody can read
        if db.query(AssetDb.id).filter(AssetDb.id == asset_uuid).first() is not None:
            return str(asset_uuid)
    return None


def _tag_target(db: Session, context: 'StepContext') -> Tuple[str, str]:
    """The (entity type, entity id) a tag step stores the step's tags under.

    ``asset`` for an asset under a legacy name (as ``_get_db_entity`` reads it), and
    for a table, view or metric view event whose payload carries the asset id: the
    asset page and its search entry read the tags there (a maturity event's id is
    the table's UC name). Otherwise (no such asset either) the context's own type and id.
    """
    entity_type = context.entity_type
    if entity_type in _ASSET_ENTITY_ALIASES:
        return 'asset', str(context.entity_id)
    if entity_type in _ASSET_EVENT_ENTITY_TYPES:
        asset_id = _payload_asset_id(db, context)
        if asset_id:
            return 'asset', asset_id
    return entity_type, str(context.entity_id)


class UpdateGateTagWriteError(CodedValueError):
    """A tag change of a passed ``before_update`` gate couldn't be written.

    The update is refused (and rolled back) whatever the gate's ``on_error``: the
    gates passed on the entity with that tag change. ``params``: ``entityId``.
    """

    code = 'update_gate_tag_write_failed'

    def __init__(self, entity_id: str):
        super().__init__(
            "Update refused: a tag change of its workflow gates could not be written. "
            "Ask an administrator to check the server log.",
            entityId=entity_id,
        )


class UpdateGateTagListWriteError(CodedValueError):
    """The tag list of an update its before_update gates passed couldn't be written.

    The gates evaluated the entity with that list (``_future_tags``), so the update
    is refused (and rolled back) instead of being saved with the old tags. Without
    gates the update keeps its other fields. ``params``: ``entityId``.
    """

    code = 'update_gate_tag_list_write_failed'

    def __init__(self, entity_id: str):
        super().__init__(
            "Update refused: its tags, which its workflow gates checked, could not be "
            "written. Ask an administrator to check the server log.",
            entityId=entity_id,
        )


# Step types a before_update gate can't have: they commit (entity actions, asset
# reviews) or act outside the database (delivery, UC grants) as the gate runs, so a
# later step, or another gate, that refuses the update would leave them done.
UPDATE_GATE_REFUSED_STEP_TYPES = (
    'entity_action', 'delivery', 'create_asset_review', 'grant_permissions',
)
UPDATE_GATE_STEP_NOT_ALLOWED = 'update_gate_step_not_allowed'
# A before_publish gate can't publish or unpublish: it would wait for its own run (#996)
PUBLISH_GATE_STEP_NOT_ALLOWED = 'publish_gate_step_not_allowed'
PUBLICATION_ENTITY_ACTIONS = ('publish', 'set_publication_scope', 'unpublish')


def update_gate_step_refusal(step_type: Any, context: 'StepContext') -> Optional['StepResult']:
    """The failed result of such a step in a before_update gate, before it acts; else None.

    Saving the gate is refused (``WorkflowsManager.validate_workflow``); this stops
    one stored before. ``error_params``: ``stepType``.
    """
    step_type = getattr(step_type, 'value', step_type)
    if step_type not in UPDATE_GATE_REFUSED_STEP_TYPES or _trigger_type(context) != 'before_update':
        return None
    return StepResult(
        passed=False,
        error=f"A {step_type} step can't run in a before_update gate: "
              "what it does would stay done when the update is refused",
        data={'error_code': UPDATE_GATE_STEP_NOT_ALLOWED, 'error_params': {'stepType': step_type}},
    )


def deferred_tag_writes(executions: List[WorkflowExecution]) -> List[Dict[str, Any]]:
    """The tag changes the tag steps of before_update gates recorded, in step order.

    Assign-tag and remove-tag steps don't write while the gate runs
    (``deferred_tag_write`` in their result): the executor commits each step
    record, so a write there would stay even when a later step, or another
    gate, blocks the update. Only passed steps count.
    """
    ordered: List[Dict[str, Any]] = []
    for execution in executions or []:
        writes = [
            (step.result_data or {}).get('deferred_tag_write')
            for step in execution.step_executions or [] if step.passed
        ]
        # In step order (``seq``): stored timestamps may tie
        ordered.extend(sorted(
            (w for w in writes if isinstance(w, dict)), key=lambda w: w.get('seq', 0),
        ))
    return ordered


def apply_deferred_tag_writes(
    db: Session, executions: List[WorkflowExecution], user_email: Optional[str],
) -> int:
    """Write the tag changes of the passed before_update gates, inside the update.

    Called by the update, after it wrote its own fields and tags (a ``tags`` list
    replaces the stored ones first, the gates' changes go on top, as the gates saw
    them) and before it commits: nothing is committed here, so an update that fails
    afterwards leaves no tag change either. A failed write raises
    ``UpdateGateTagWriteError`` (the update is refused); returns the number written.
    """
    from uuid import UUID

    from src.controller.tags_manager import TagsManager

    writes = deferred_tag_writes(executions)
    if not writes:
        return 0
    tags_mgr = TagsManager()
    for write in writes:
        target = {
            'db': db, 'entity_id': write['entity_id'], 'entity_type': write['entity_type'],
            'tag_id': UUID(write['tag_id']), 'user_email': user_email, 'commit': False,
        }
        try:
            if write.get('action') == 'remove':
                tags_mgr.remove_tag_from_entity(**target)
            else:
                tags_mgr.add_tag_to_entity(**target, assigned_value=write.get('assigned_value'))
        except Exception as e:
            logger.error(
                "Could not write the tag change %s of a before_update gate on %s %s",
                write.get('action'), write.get('entity_type'), write.get('entity_id'),
                exc_info=True,
            )
            raise UpdateGateTagWriteError(str(write.get('entity_id'))) from e
        # An asset's search entry follows its tags once the update commits
        tags_mgr.refresh_asset_search_after_commit(db, write['entity_type'], str(write['entity_id']))
    return len(writes)


def _rule_object(db: Session, context: 'StepContext') -> Dict[str, Any]:
    """What workflow rules see as ``obj``: the stored entity plus the trigger payload.

    Trigger payloads are small (often just name and status), so a rule on any
    other field passed vacuously. For data products and data contracts the
    entity is loaded with ``entity_dict_builder`` (the fields maturity gates
    use); payload keys win, so request fields such as ``current_status`` keep
    their meaning. Other entity types get the payload unchanged.
    ``before_update`` gates see the entity as it will be after the update
    (``_before_update_object``), as their policy checks do: the payload alone
    is only the proposed change, so ``HAS_TAG`` or the owner of a stored
    entity whose update doesn't resend them would read as missing.

    Raises when the stored entity can't be loaded, or doesn't exist (deleted
    while a workflow waited, or a wrong id): evaluating the rule on the payload
    alone could let it pass on fields the payload doesn't carry, so the step
    fails instead (its handler turns the error into a failed result).
    ``before_create`` gates keep the payload: their entity isn't stored yet.
    ``on_delete`` workflows keep it too: they fire after the row is deleted,
    so there is nothing stored to load.
    """
    from src.controller.entity_dict_builder import (
        build_data_contract_dict,
        build_data_product_dict,
    )

    payload = context.entity if isinstance(context.entity, dict) else {}
    trigger_type = _trigger_type(context)
    if trigger_type == 'before_update':
        return _before_update_object(db, context)
    if trigger_type in ('before_create', 'on_delete'):
        return payload
    builder = {
        'data_product': build_data_product_dict,
        'data_contract': build_data_contract_dict,
    }.get((context.entity_type or '').lower())
    if not builder or not context.entity_id:
        return payload
    try:
        # Savepoint: a failed query must not leave the session that the
        # workflow and its caller keep using in an aborted transaction.
        with db.begin_nested():
            stored = builder(db, context.entity_id)
    except Exception as e:
        # The database error stays in the server log; the step result shows
        # only what failed.
        raise RuleEntityLoadError(context.entity_type, context.entity_id) from e
    if not stored:
        raise RuleEntityNotFoundError(context.entity_type, context.entity_id)
    merged = {**stored, **payload}
    # An assign-tag step puts only the tag it set in ``payload['tags']``: merge it into the
    # stored tags, so later rules still see the others (``HAS_TAG``, ``TAG``)
    if isinstance(stored.get('tags'), dict) and isinstance(payload.get('tags'), dict):
        merged['tags'] = {**stored['tags'], **payload['tags']}
    return merged


def _tag_assignments(
    db: Session, tags: Any, current: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Tag assignments as ``{namespace/name: value}``.

    ``tags`` is a request's list (``AssignedTagCreate`` dicts, or FQN strings as
    the managers also accept) or what assign-tag steps leave in the context
    (``{key: value}``). A name without a namespace is in the default one, and an
    assignment without a value has True; a later assignment of a tag wins.
    In a list, as ``add_tag_to_entity`` stores it, a tag without a value keeps
    its value in ``current`` (the entity's tags by ``namespace/name``) and an
    empty string clears it.
    """
    from src.db_models.tags import TagDb
    from src.models.tags import DEFAULT_NAMESPACE_NAME, TAG_NAMESPACE_SEPARATOR as SEP

    current = current or {}
    if isinstance(tags, dict):
        items = list(tags.items())
    else:
        items = []
        for tag in tags or []:
            if isinstance(tag, str):
                tag = {'tag_fqn': tag}
            if not isinstance(tag, dict):
                continue
            fqn = tag.get('tag_fqn')
            if tag.get('tag_id'):
                # As in AssignedTagCreate, the id wins over the name
                tag_row = db.get(TagDb, tag['tag_id'])
                fqn = f"{tag_row.namespace_name}{SEP}{tag_row.name}" if tag_row else None
            value = tag.get('assigned_value')
            if value is None and fqn:
                key = fqn if SEP in fqn else f"{DEFAULT_NAMESPACE_NAME}{SEP}{fqn}"
                value = current.get(key)
            items.append((fqn, None if value == '' else value))
    assigned: Dict[str, Any] = {}
    for fqn, value in items:
        if not fqn:
            continue
        if SEP not in fqn:
            fqn = f"{DEFAULT_NAMESPACE_NAME}{SEP}{fqn}"
        assigned[fqn] = True if value is None else value
    return assigned


def _tags_as_rules_read_them(assigned: Dict[str, Any]) -> Dict[str, Any]:
    """``{namespace/name: value}`` keyed as AppEntityLoader keys tags (``tag_values``).

    By ``namespace/name`` and, when no other namespace has a tag of that name, by name.
    """
    from src.models.tags import TAG_NAMESPACE_SEPARATOR as SEP

    names = [fqn.split(SEP, 1)[1] for fqn in assigned]
    values: Dict[str, Any] = {}
    for (fqn, value), name in zip(assigned.items(), names):
        values[fqn] = value
        if names.count(name) == 1:
            values[name] = value
    return values


def _deferred_removals(context: 'StepContext') -> List[str]:
    """``namespace/name`` of the tags earlier remove-tag steps will remove.

    Those of the gates that ran before this one (``_carried_gate_tags``), then this
    gate's own.
    """
    carried = _carried_gate_tags(context.trigger_context)
    removed = list((carried or {}).get('removals') or [])
    for entry in (context.step_results or {}).values():
        write = ((entry or {}).get('data') or {}).get('deferred_tag_write') or {}
        if write.get('action') == 'remove' and write.get('tag_fqn'):
            removed.append(write['tag_fqn'])
    return removed


def _carried_gate_tags(trigger_context: Any) -> Optional[Dict[str, Any]]:
    """The tags and pending removals the earlier before_update gates left, else None.

    The update writes the tag changes of every gate (``apply_deferred_tag_writes``),
    so each gate is evaluated on the entity after the earlier gates' changes.
    """
    if getattr(getattr(trigger_context, 'trigger_type', None), 'value', None) != 'before_update':
        return None
    return getattr(trigger_context, '_update_gate_tags', None)


def _start_from_earlier_gates(context: 'StepContext') -> None:
    """Put the tags the earlier before_update gates left on a gate's entity."""
    carried = _carried_gate_tags(context.trigger_context)
    if carried is not None and 'tags' in carried:
        context.entity['tags'] = copy.deepcopy(carried['tags'])


def _carry_to_later_gates(context: 'StepContext') -> None:
    """Keep a before_update gate's tags and pending removals for the next gate."""
    trigger_context = context.trigger_context
    if getattr(getattr(trigger_context, 'trigger_type', None), 'value', None) != 'before_update':
        return
    carried: Dict[str, Any] = {'removals': _deferred_removals(context)}
    if 'tags' in context.entity:
        carried['tags'] = copy.deepcopy(context.entity['tags'])
    trigger_context._update_gate_tags = carried


def _with_listed_tag(
    tags: List[Any], fqn: str, value: Optional[str], tag_id: Optional[str] = None,
) -> List[Any]:
    """An update's tag list with ``fqn`` assigned on top, as an assign-tag step writes it.

    A value replaces the listed one; without a value a listed tag keeps its value
    (``add_tag_to_entity`` keeps a stored value), else it is added key-only.
    """
    if value is None and _listed(tags, fqn, tag_id):
        return tags
    return [*_without_listed_tag(tags, fqn, tag_id), {'tag_fqn': fqn, 'assigned_value': value}]


def _without_listed_tag(tags: List[Any], fqn: str, tag_id: Optional[str] = None) -> List[Any]:
    """An update's tag list without ``fqn`` (by ``namespace/name``, a name alone or its id)."""
    return [tag for tag in tags if not _listed([tag], fqn, tag_id)]


def _listed(tags: List[Any], fqn: str, tag_id: Optional[str] = None) -> bool:
    """Whether a tag list (FQN strings or ``AssignedTagCreate`` dicts) names the tag."""
    from src.models.tags import DEFAULT_NAMESPACE_NAME, TAG_NAMESPACE_SEPARATOR as SEP

    def full(name: Any) -> Optional[str]:
        if not isinstance(name, str) or not name:
            return None
        return name if SEP in name else f"{DEFAULT_NAMESPACE_NAME}{SEP}{name}"

    wanted = full(fqn)
    for tag in tags:
        listed_id = None if isinstance(tag, str) else (tag or {}).get('tag_id')
        if tag_id and listed_id:
            if str(listed_id) == tag_id:
                return True
            continue  # as in AssignedTagCreate, the id wins over the name
        name = tag if isinstance(tag, str) else (tag or {}).get('tag_fqn')
        if full(name) == wanted:
            return True
    return False


def _future_tags(
    db: Session, payload: Dict[str, Any], stored: Optional[Dict[str, Any]],
    removed: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """The tags an entity will have after a before_update gate's update, as assignments.

    A list in the update replaces the stored tags (``[]`` clears them), as
    ``set_tags_for_entity`` does (a listed tag without a value keeps its stored
    value); earlier tag steps of the gate changed the list itself (the update
    writes their changes after it). Without one (no ``tags``, or None) the stored
    tags stay less the ones earlier remove-tag steps remove (``removed``, written
    with the update), and tags earlier assign-tag steps set (a dict) go on
    top. None when the update sends no list and there is no stored entity to
    read the tags from.
    """
    from src.models.tags import TAG_NAMESPACE_SEPARATOR as SEP

    tags = payload.get('tags')
    # Every stored tag is under its namespace/name; names alone are aliases
    current = {
        key: value for key, value in ((stored or {}).get('tags') or {}).items() if SEP in key
    }
    if isinstance(tags, list):
        return _tag_assignments(db, tags, current)
    if stored is None:
        return None
    future = {key: value for key, value in current.items() if key not in (removed or [])}
    if isinstance(tags, dict):
        future.update(_tag_assignments(db, tags))
    return future


def _proposed_values(db: Session, payload: Dict[str, Any]) -> Dict[str, Any]:
    """A before_update payload's values under AppEntityLoader's keys, except tags.

    The payload is the data contract update request (ODCS field names). As
    ``update_contract_with_relations`` does, a null leaves the stored value
    (the key is omitted here); a domain field replaces the primary domain
    (``domain`` its name, ``domain_id`` its id). Tags: ``_future_tags``.
    """
    proposed = {}
    if payload.get('owner_team_id') is not None:
        proposed['owner'] = payload['owner_team_id']
    # As DataContractsManager stores it: descriptionPurpose, else description.purpose
    description = payload.get('description')
    purpose = description.get('purpose') if isinstance(description, dict) else description
    purpose = payload.get('descriptionPurpose') or purpose
    if purpose is not None:
        proposed['description'] = purpose
    if any(payload.get(key) is not None for key in _DOMAIN_FIELDS):
        proposed['domain_id'], proposed['domain'] = _proposed_primary_domain(db, payload)
    return proposed


# The update fields that replace a contract's domains, as update_contract_with_relations
# reads them (DataContractUpdate dumps the first ones; the assistant tool sends ``domain``,
# a business-domain name).
_DOMAIN_FIELDS = (
    'domain_ids', 'domainIds', 'primary_domain_id', 'primaryDomainId', 'domainId', 'domain',
)


def _proposed_primary_domain(
    db: Session, payload: Dict[str, Any],
) -> Tuple[Optional[str], Optional[str]]:
    """The primary domain an update leaves, as ``_resolve_domain_assignment`` picks it.

    ``(id, name)``, the keys the compliance loader gives an entity's primary
    domain (``domain_id``, ``domain``). The ids with the primary id (else the
    first id), else the legacy ``domainId``, else ``domain``: a name, resolved
    to its domain as the manager does (an unknown name leaves the contract
    unassigned). ``(None, None)`` when none of them has a value (the update
    unassigns the contract); an id that matches no domain has no name.
    """
    from src.db_models.data_domains import DataDomain

    ids = payload.get('domain_ids') or payload.get('domainIds')
    if isinstance(ids, list) and ids:
        primary = payload.get('primary_domain_id') or payload.get('primaryDomainId')
        domain_id = primary if primary in ids else ids[0]
    elif payload.get('domainId'):
        domain_id = payload['domainId']
    elif payload.get('domain'):
        row = db.query(DataDomain.id, DataDomain.name).filter(
            DataDomain.name == payload['domain'],
        ).first()
        return (str(row[0]), row[1]) if row else (None, None)
    else:
        return None, None
    row = db.query(DataDomain.name).filter(DataDomain.id == domain_id).first()
    return domain_id, row[0] if row else None


# Derived fields of a contract an update can change (see _future_contract_fields)
_FUTURE_CONTRACT_FIELDS = ('has_owner', 'has_purpose', 'has_description', 'schema_object_count')


def _future_contract_fields(
    db: Session, context: 'StepContext', payload: Dict[str, Any],
    stored: Optional[Dict[str, Any]], proposed: Dict[str, Any],
) -> Dict[str, Any]:
    """A data contract's derived fields (``build_data_contract_dict``) after an update.

    What the rules of the other triggers see (``_rule_object``): the
    relationship and quality item counts, certification and publication flags
    stay as stored (a contract update doesn't write them: ``quality_check_count``
    counts quality items from the quality API, not the ODCS ``qualityRules`` an
    update replaces); ``has_owner``,
    ``has_purpose`` / ``has_description`` and ``schema_object_count`` are
    computed from the update when it sends the field (a ``contract_schema``
    list replaces the schema objects), else from the stored row. Empty for
    other types and without a stored contract.
    """
    if (context.entity_type or '').lower() != 'data_contract' or not stored:
        return {}
    from src.controller.entity_dict_builder import build_data_contract_dict
    from src.db_models.data_contracts import DataContractDb

    row = build_data_contract_dict(db, context.entity_id)
    if not row:
        return {}
    columns = set(DataContractDb.__table__.columns.keys())
    derived = {
        key: value for key, value in row.items()
        if key not in columns and key not in ('entity_type', 'tags', 'tag_count', 'has_tags')
    }
    owner = proposed.get('owner', stored.get('owner'))
    purpose = proposed.get('description', stored.get('description'))
    description = payload.get('description')
    usage = payload.get('descriptionUsage') or (
        description.get('usage') if isinstance(description, dict) else None
    ) or row.get('description_usage')
    derived['has_owner'] = bool(owner)
    derived['has_purpose'] = bool(purpose)
    derived['has_description'] = bool(purpose or usage)
    if payload.get('contract_schema') is not None or payload.get('schema') is not None:
        # As the manager picks the list it writes
        schema = payload.get('contract_schema') or payload.get('schema') or []
        derived['schema_object_count'] = len(schema) if isinstance(schema, list) else 0
    return derived


def _with_stored_primary_domain(
    db: Session, context: 'StepContext', stored: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """A stored contract with its primary domain as ``domain`` (name) and ``domain_id``.

    The keys ``_proposed_values`` gives an update that sends a domain, so a rule
    reads the same keys whether or not the update changes the domain. Kept as
    loaded when the loader already gives ``domain_id`` (#1540) or for other types.
    """
    if (context.entity_type or '').lower() != 'data_contract' or not stored \
            or 'domain_id' in stored:
        return stored
    from src.repositories.entity_domain_association_repository import entity_domain_repo

    assigned = entity_domain_repo.get_domains_for_entity(
        db, entity_type='data_contract', entity_id=str(context.entity_id),
    )
    # Primary first; the first one when none is primary, as the update picks it
    primary = assigned[0] if assigned else None
    return {
        **stored,
        'domain_id': str(primary.domain_id) if primary else None,
        'domain': primary.domain_name if primary else None,
    }


def _before_update_object(db: Session, context: 'StepContext') -> Dict[str, Any]:
    """The entity as it will be after a before_update gate's update.

    What both WHERE and ASSERT of its policy check see: the stored entity as
    AppEntityLoader gives it, with the update's fields over it (also under the
    loader's keys), and the future tags (``_future_tags``) with their
    ``tag_count`` / ``has_tags``, so ``HAS_TAG`` and the count agree. A data
    contract also gets the derived fields the other triggers' rules see
    (``_future_contract_fields``: ``has_owner``, ``schema_object_count``...),
    for the entity after the update. A type the loader doesn't read, or a step
    without an entity id, gets the payload with the update's values; a stored
    entity that isn't found fails the step (``_compliance_entity``).

    Other request fields (``contract_schema``, ``servers``, ``team``, ``sla``...)
    are overlaid in the request's shape, which isn't the shape other triggers
    see: rules should read the loader's keys and the derived fields.
    """
    payload = context.entity if isinstance(context.entity, dict) else {}
    stored = _compliance_entity(db, context)
    try:
        # Savepoint and coded error as in _rule_object (tags by id, a domain by name)
        with db.begin_nested():
            tags = _future_tags(db, payload, stored, _deferred_removals(context))
            proposed = _proposed_values(db, payload)
            derived = _future_contract_fields(db, context, payload, stored, proposed)
            stored = _with_stored_primary_domain(db, context, stored)
    except Exception as e:
        raise RuleEntityLoadError(context.entity_type, context.entity_id) from e
    stored = stored or {}
    # A null in the update leaves the stored value, as the manager does. The request's
    # description object never replaces the stored purpose: _proposed_values maps it
    sent = {
        key: value for key, value in payload.items()
        if key not in stored or (value is not None and key != 'description')
    }
    state = {**derived, **stored, **sent, **proposed}
    # The derived fields describe the entity after the update, not the request
    state.update({key: derived[key] for key in _FUTURE_CONTRACT_FIELDS if key in derived})
    if state.get('tags') is None:
        state.pop('tags', None)  # a null, with no stored tags to keep: none known
    if tags is not None:
        state['tags'] = _tags_as_rules_read_them(tags)
        state['tag_count'] = len(tags)
        state['has_tags'] = bool(tags)
    return state


def _policy_rule_object(db: Session, context: 'StepContext') -> Dict[str, Any]:
    """What a policy check's rule (WHERE and ASSERT) sees as ``obj``.

    For the types AppEntityLoader reads, the dict it gives a run
    (``description``, ``owner``, ``tags``...) over ``_rule_object``: the
    other triggers fire on the stored entity, and their payload's
    ``description`` / ``tags`` have the request's shape, not the run's.
    Payload keys the loader doesn't have stay. ``before_update`` gates see
    the entity as it will be after the update (``_before_update_object``);
    ``before_create`` and ``on_delete`` have no stored entity. As in
    ``_rule_object``, an entity the loader doesn't find raises
    ``RuleEntityNotFoundError`` (the step fails) instead of falling back to
    the payload.
    """
    trigger_type = getattr(getattr(context, 'trigger_context', None), 'trigger_type', None)
    trigger_type = getattr(trigger_type, 'value', trigger_type)
    if trigger_type == 'before_update':
        return _before_update_object(db, context)
    obj = _rule_object(db, context)
    payload = context.entity if isinstance(context.entity, dict) else {}
    if trigger_type in ('before_create', 'on_delete'):
        return obj
    loaded = _compliance_entity(db, context)
    if loaded is None:
        return obj
    merged = {**obj, **loaded}
    # Tags an earlier assign-tag step set only in the context stay over the stored ones
    if isinstance(payload.get('tags'), dict):
        merged['tags'] = {**(loaded.get('tags') or {}), **payload['tags']}
    return merged


def _compliance_entity(db: Session, context: 'StepContext') -> Optional[Dict[str, Any]]:
    """The stored entity as AppEntityLoader gives it to a run.

    None for a type the loader doesn't read and a step without an entity id.
    As in ``_rule_object``, a failed load raises ``RuleEntityLoadError`` and
    a missing entity ``RuleEntityNotFoundError`` (the step fails): the
    payload alone could let the rule pass.
    """
    from src.common.compliance_entities import AppEntityLoader, normalize_match_type

    # The workflow name of a type as AppEntityLoader names it (data_asset_review: review)
    entity_type = normalize_match_type(context.entity_type or '')
    if entity_type not in AppEntityLoader.SUPPORTED_TYPES or not context.entity_id:
        return None
    try:
        loaded = AppEntityLoader(db).load_entity(entity_type, str(context.entity_id))
    except Exception as e:
        # As in _rule_object: the cause stays in the server log
        raise RuleEntityLoadError(context.entity_type, context.entity_id) from e
    if not loaded:
        raise RuleEntityNotFoundError(context.entity_type, context.entity_id)
    return loaded


class ValidationStepHandler(StepHandler):
    """Handler for validation steps using compliance DSL."""

    def execute(self, context: StepContext) -> StepResult:
        from src.common.compliance_dsl import evaluate_rule_on_object
        
        rule = self._config.get('rule', '')
        if not rule:
            return StepResult(passed=False, error="No rule configured")
        
        try:
            passed, message = evaluate_rule_on_object(rule, _rule_object(self._db, context))
            # A failed rule's message is the step's error, so it is stored with
            # the step and shown under it in the execution dialog.
            return StepResult(
                passed=passed,
                message=message,
                error=None if passed else message,
                data={'rule': rule}
            )
        except Exception as e:
            logger.exception(f"Validation step failed: {e}")
            return _rule_step_error(e)


# Trigger entities that stand in for the real entity owners are assigned to.
# on_request_access fires on entity_type=access_grant, where context.entity_id
# is the request's UUID; the trigger firer puts the underlying entity under
# context.entity['entity_type'] / ['entity_id']. on_subscribe already fires on
# the data product itself, so the list is intentionally narrow.
_PROXY_ENTITY_TYPES = {'access_grant'}


def _underlying_entity(context: 'StepContext') -> Tuple[str, str]:
    """(entity_type, entity_id) that owners and Business Owners are assigned to."""
    entity = context.entity if isinstance(context.entity, dict) else {}
    if (context.entity_type or '').lower() not in _PROXY_ENTITY_TYPES or not entity:
        return context.entity_type, context.entity_id
    underlying_id = entity.get('entity_id')
    underlying_type = entity.get('entity_type')
    if not (underlying_id and underlying_type):
        logger.warning(
            "Proxy entity_type=%s has no entity.entity_type/entity_id to traverse to; "
            "falling back to context.entity_id=%s (owner lookups will likely be empty)",
            context.entity_type, context.entity_id,
        )
        return context.entity_type, context.entity_id
    logger.info(
        "Traversing proxy entity_type=%s entity_id=%s -> underlying %s=%s",
        context.entity_type, context.entity_id, underlying_type, underlying_id,
    )
    return underlying_type, underlying_id


class ClarifyNotSupportedError(CodedValueError):
    """A clarification asked of an approval step with no on_clarify branch."""

    code = 'clarify_not_supported'


CLARIFY_NOT_SUPPORTED = ClarifyNotSupportedError.code


def _step_clarify_target(step: 'WorkflowStep') -> Optional[str]:
    """The step a clarification of this approval step goes to (config.on_clarify), if any."""
    config = getattr(step, 'config', None) or {}
    target = config.get('on_clarify') if isinstance(config, dict) else None
    return target if isinstance(target, str) and target else None


# An access request has no state for "waiting for the requester" (it is pending, approved,
# denied, expired or cancelled): a clarification there would leave it pending and unrecorded
_NO_CLARIFY_ENTITY_TYPES = frozenset({'access_grant'})


def _takes_clarification(entity_type: Optional[str]) -> bool:
    """Whether a request of this entity type can be answered with a clarification."""
    return (entity_type or '').lower() not in _NO_CLARIFY_ENTITY_TYPES


def _execution_takes_clarification(db_execution: Any) -> bool:
    """Whether the execution's trigger entity can be answered with a clarification."""
    try:
        context = json.loads(getattr(db_execution, 'trigger_context', None) or '{}') or {}
    except (TypeError, ValueError):
        return True
    return _takes_clarification(context.get('entity_type') if isinstance(context, dict) else None)


# The (entity type, trigger) pairs whose request is closed when its review is clarified: the
# run has no step left to decide it. Other reviews keep no request state of their own.
_CLARIFICATION_CLOSES_REQUEST = frozenset({
    ('data_product', 'on_request_status_change'),
    ('data_contract', 'on_request_status_change'),
    ('metric_view', 'on_request_definition_change'),
})


def _clarification_closes_request(entity_type: Optional[str], trigger_type: Any) -> bool:
    """Whether a clarified review of this entity and trigger still closes its request."""
    trigger = str(getattr(trigger_type, 'value', trigger_type) or '').lower()
    return ((entity_type or ''), trigger) in _CLARIFICATION_CLOSES_REQUEST


def _approval_result(step_result: bool, clarify: bool, decision: bool = False) -> str:
    """The approval's outcome: the approval_result (or, with decision, the decision) text."""
    if clarify:
        return 'clarify' if decision else 'clarification_requested'
    return 'approved' if step_result else 'rejected'


def _status_change_target(context: 'StepContext') -> Optional[str]:
    """The status a status change request asks for (the trigger's to_status)."""
    trigger_context = getattr(context, 'trigger_context', None)
    to_status = getattr(trigger_context, 'to_status', None)
    if to_status:
        return to_status
    entity_data = getattr(trigger_context, 'entity_data', None) or {}
    return entity_data.get('target_status') if isinstance(entity_data, dict) else None


def _requester_email(context: 'StepContext') -> Optional[str]:
    """The user who made the request the workflow handles.

    After an approval, ``resume_workflow`` sets ``context.user_email`` to the
    approver (the user acting now); the requester stays in the trigger context.
    """
    trigger_context = getattr(context, 'trigger_context', None)
    requester = getattr(trigger_context, 'user_email', None)
    if requester:
        return requester
    if _started_by_no_user(trigger_context):
        # A scheduled run: nobody made the request. After an approval the acting
        # user is the approver, who must not stand in for the requester.
        return None
    if context.user_email:
        _log_requester_fallback(context)
    return context.user_email


def _started_by_no_user(trigger_context: Optional[TriggerContext]) -> bool:
    """True for a run no user started (a ``scheduled`` trigger without a user)."""
    if trigger_context is None or getattr(trigger_context, 'user_email', None):
        return False
    trigger_type = getattr(trigger_context, 'trigger_type', None)
    return getattr(trigger_type, 'value', trigger_type) == TriggerType.SCHEDULED.value


def _log_requester_fallback(context: 'StepContext') -> None:
    """Warn, once per step, that the acting user stands in for the requester.

    The trigger context has no requester, so recipients, owner exclusion and
    requester-sourced grants use the acting user, which may be someone else.
    Emails are left out of the log; the ids locate the execution.
    """
    step_id = getattr(context, 'step_id', None)
    if getattr(context, '_requester_fallback_step', None) == (step_id,):
        return
    context._requester_fallback_step = (step_id,)
    logger.warning(
        "No requester in the trigger context (workflow=%s, execution=%s, step=%s); "
        "using the acting user as the requester",
        getattr(context, 'workflow_id', None),
        getattr(context, 'execution_id', None),
        step_id,
    )


def _entity_owner_emails(db: Session, context: 'StepContext') -> List[str]:
    """Owners of the trigger entity (see ``resolve_owner_emails``), group owners expanded."""
    from src.repositories.entity_owners_repository import resolve_owner_emails

    entity_type, entity_id = _underlying_entity(context)
    return _with_group_owner_members(
        db, entity_type, entity_id, resolve_owner_emails(db, entity_type, entity_id),
    )


def _scim_quote(value: str) -> str:
    """``value`` as a quoted SCIM string literal (backslash and double quote escaped)."""
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


# After a failed business-owner group lookup (#1795), the workspace isn't asked again
# for this long
_GROUP_LOOKUP_BACKOFF_SECONDS = 60.0
# The whole expansion (every group and member) gives up after this long
_GROUP_LOOKUP_DEADLINE_SECONDS = 15.0
# time.monotonic() until which business-owner group lookups are skipped
_group_lookup_down_until = 0.0


def _reset_group_lookup_backoff() -> None:
    """Forget an earlier failed lookup (tests)."""
    global _group_lookup_down_until
    _group_lookup_down_until = 0.0


def _group_lookup_failed(reason: str, group_names: List[str]) -> List[str]:
    """Back off after a failed lookup; the groups add nobody (``[]``)."""
    global _group_lookup_down_until
    _group_lookup_down_until = time.monotonic() + _GROUP_LOOKUP_BACKOFF_SECONDS
    logger.warning(
        "Owner groups %s not expanded: %s (not asked again for %ss)",
        group_names, reason, _GROUP_LOOKUP_BACKOFF_SECONDS, exc_info=True,
    )
    return []


class _GroupLookupFailed(Exception):
    """A group of an owner expansion can't be read: the expansion adds nobody."""


def _group_member_user_names(group_names: List[str]) -> List[str]:
    """User names of the direct members of the owner team's groups, read by name (#1784).

    All or nothing, as ``_owner_group_user_names``.
    """
    return _owner_group_user_names(group_names, [])


def _group_member_user_names_by_id(group_ids: List[str]) -> List[str]:
    """User names of the direct members of the groups with these workspace ids (#1795).

    All or nothing, as ``_owner_group_user_names``.
    """
    return _owner_group_user_names([], group_ids)


def _owner_group_user_names(group_names: List[str], group_ids: List[str]) -> List[str]:
    """User names of the direct members of owner groups (#1784, #1795).

    The owner team's groups are read by name and the entity's business-owner groups by
    their workspace id, in the workspace (``ws.groups`` then ``ws.users``: the same lookup as
    a role's reviewer). It is one all-or-nothing expansion: when any group can't be read,
    it adds nobody, from either kind. A part would leave the other members without the
    approval, and it would skip the steward and admin fallback.

    This runs while recipients resolve, holding the step's DB session, so it must not
    wait for long: the client gives up after a few seconds
    (``get_directory_lookup_client``), the whole expansion after
    ``_GROUP_LOOKUP_DEADLINE_SECONDS``, and after a failure the lookup is skipped for
    ``_GROUP_LOOKUP_BACKOFF_SECONDS``. A member the workspace doesn't have (``NotFound``)
    is only skipped, and so is a group not found by name or deleted (by id).
    """
    from src.common.workspace_client import get_directory_lookup_client

    labels = [*group_names, *group_ids]
    if not labels:
        return []
    started = time.monotonic()
    if started < _group_lookup_down_until:
        logger.info("Owner groups %s not expanded: an earlier lookup failed", labels)
        return []
    try:
        ws = get_directory_lookup_client()
    except Exception:
        return _group_lookup_failed('no workspace client', labels)
    try:
        return _read_owner_group_members(
            ws, group_names, group_ids, started + _GROUP_LOOKUP_DEADLINE_SECONDS,
        )
    except _GroupLookupFailed as failure:
        return _group_lookup_failed(str(failure), labels)


def _read_owner_group_members(
    ws: Any, group_names: List[str], group_ids: List[str], deadline: float,
) -> List[str]:
    """The members' user names of each group; raises ``_GroupLookupFailed`` on a failed read."""
    from databricks.sdk.errors import NotFound

    user_names: List[str] = []
    for group_name in group_names:
        try:
            groups = list(ws.groups.list(
                filter=f'displayName eq {_scim_quote(group_name)}', attributes='members',
            ))
        except Exception as exc:
            raise _GroupLookupFailed('the group lookup failed') from exc
        if not groups:
            logger.info("Owner group %s not found in the workspace: it adds nobody", group_name)
        for group in groups[:1]:
            user_names += _group_user_names(ws, group, group_name, deadline)
    for group_id in group_ids:
        try:
            group = ws.groups.get(group_id)
        except NotFound:
            logger.warning("Owner group %s was deleted in the workspace: it adds nobody", group_id)
            continue
        except Exception as exc:
            raise _GroupLookupFailed('the group lookup failed') from exc
        user_names += _group_user_names(ws, group, group_id, deadline)
    return user_names


def _group_user_names(ws: Any, group: Any, label: str, deadline: float) -> List[str]:
    """The user names of a group's direct members; raises ``_GroupLookupFailed``."""
    from databricks.sdk.errors import NotFound

    names: List[str] = []
    for member in getattr(group, 'members', None) or []:
        member_id = getattr(member, 'value', None)
        if not member_id:
            continue
        if time.monotonic() > deadline:
            raise _GroupLookupFailed('the lookup ran out of time')
        try:
            user = ws.users.get(member_id)
        except NotFound:
            logger.warning("A member of owner group %s was not found", label)
            continue
        except Exception as exc:
            raise _GroupLookupFailed('a member lookup failed') from exc
        if user and user.user_name:
            names.append(user.user_name)
    return names


def _with_group_owner_members(
    db: Session, entity_type: str, entity_id: str, emails: List[str],
) -> List[str]:
    """``emails`` plus the direct members of the owner team's groups (#1784) and of the
    groups that are the entity's Business Owners (#1795), all or nothing.

    A group is not a user: the approval addressed to it would reach nobody, and
    ``resolve_owner_emails`` skips it. Its members are the owners instead.
    """
    from src.repositories.entity_owners_repository import (
        resolve_owner_group_ids,
        resolve_owner_group_names,
    )

    group_names = resolve_owner_group_names(db, entity_type, entity_id)
    group_ids = resolve_owner_group_ids(db, entity_type, entity_id)
    if not group_names and not group_ids:
        return list(emails)
    return _with_members(emails, _owner_group_user_names(group_names, group_ids))


def _with_members(emails: List[str], user_names: List[str]) -> List[str]:
    """``emails`` plus the ``user_names`` not among them (case-insensitive)."""
    merged = list(emails)
    seen = {email.lower() for email in merged}
    for user_name in user_names:
        if user_name.lower() not in seen:
            seen.add(user_name.lower())
            merged.append(user_name)
    return merged


def _with_domain_group_owner_members(
    db: Session, entity_type: str, entity_id: str, emails: List[str],
) -> List[str]:
    """``emails`` plus the members of the group owners of the entity's domain (#1795)."""
    from src.repositories.entity_owners_repository import resolve_domain_owner_group_ids

    group_ids = resolve_domain_owner_group_ids(db, entity_type, entity_id)
    if not group_ids:
        return list(emails)
    return _with_members(emails, _group_member_user_names_by_id(group_ids))


# Approver tokens used by the default workflows that have no app role in a
# default install (normalized: lowercase, no spaces or underscores).
_OWNER_APPROVER_TOKENS = {
    'domainowner': 'DomainOwner',
    'domainowners': 'DomainOwner',
    'contractapprover': 'ContractApprover',
    'assetowner': 'AssetOwner',
    'assetowners': 'AssetOwner',
}


def _owner_approvers(
    db: Session, role_name: str, context: 'StepContext', token: Optional[str] = None,
) -> List[tuple]:
    """Approvers for the 'DomainOwner' / 'ContractApprover' tokens.

    An app role with that name wins (an admin may have created one).
    Otherwise 'DomainOwner' resolves to the owners of the entity's domain, and
    'ContractApprover' and 'AssetOwner' to the owners of the entity itself (the
    data contract, the asset), leaving out the requester. When nobody is left, the request
    goes to the Data Steward and Admin roles instead of a recipient no user
    matches; handle-approval refuses the requester's own decision.
    """
    from src.db_models.settings import AppRoleDb
    from src.repositories.entity_owners_repository import (
        resolve_domain_owner_emails,
        resolve_owner_emails,
    )

    role = db.query(AppRoleDb).filter(AppRoleDb.name == role_name).first()
    if role:
        return [(role.name, role.id)]
    # Also the token as written (e.g. an app role named 'Domain Owners')
    names = {role_name.lower(), (token or '').lower().replace(' ', '').replace('_', '')}
    for r in db.query(AppRoleDb).all():
        if r.name.lower().replace(' ', '').replace('_', '') in names:
            return [(r.name, r.id)]

    entity_type, entity_id = _underlying_entity(context)
    if role_name == 'DomainOwner':
        emails = _with_domain_group_owner_members(
            db, entity_type, entity_id, resolve_domain_owner_emails(db, entity_type, entity_id),
        )
    else:
        emails = _with_group_owner_members(
            db, entity_type, entity_id, resolve_owner_emails(db, entity_type, entity_id),
        )
    # The requester is often an owner; they must not approve their own request.
    requester = (_requester_email(context) or '').lower()
    emails = [email for email in emails if email.lower() != requester]
    if emails:
        return [(email, None) for email in emails]

    # Fallback: the Data Stewards, and the admins, who are told that no owner
    # other than the requester was found. The requester may be a steward or an
    # admin; handle-approval refuses their own decision on an owner approval.
    logger.warning(
        "No %s other than the requester found for %s %s; "
        "requesting approval from Data Stewards and admins",
        role_name, entity_type, entity_id,
    )
    return (
        _resolve_role_to_users(db, 'data_stewards', context)
        + _resolve_role_to_users(db, 'admins', context)
    )


# Explicit principal forms in an approvers / recipients spec (see
# ``_resolve_role_to_users``)
_USER_PREFIX = 'user:'
_GROUP_PREFIX = 'group:'


# A comma separates principals, so the designer writes a group name's ``,`` as
# ``%2C`` (and ``%`` as ``%25``) after ``group:``
_GROUP_NAME_ESCAPE_RE = re.compile(r'%(2[cC]|25)')


def _decode_group_name(name: str) -> str:
    """A ``group:`` name as the designer escaped it, with its commas back."""
    return _GROUP_NAME_ESCAPE_RE.sub(lambda m: '%' if m.group(1) == '25' else ',', name)


def _strip_user_prefix(identifier: str) -> str:
    """``identifier`` without a ``user:`` marker (``group:`` ones are kept)."""
    return identifier[len(_USER_PREFIX):] if identifier.startswith(_USER_PREFIX) else identifier


_UUID_RE = re.compile(
    r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
)


def _resolve_role_to_users(
    db: Session,
    role_spec: str,
    context: 'StepContext',
) -> List[tuple]:
    """Resolve a role specification to a list of (identifier, role_id_or_None) tuples.

    Explicit forms are resolved first, so a principal named like a token or a
    role (a group called 'reviewer' or 'admins') is never read as one:
    - 'user:<x>' → the user ``x``: 'user:<x>' (an email: bare)
    - 'group:<name>' → the group ``name``: 'group:<name>' (what the Workflow
      Designer's PrincipalPicker emits for a group; a ``,`` in the name is
      written ``%2C``, a ``%`` ``%25``)
    - 'user@email.com' → direct email
    - '<uuid>' of an app role → that role

    Then:
    - 'requester' / 'trigger_user' → original user email
    - 'reviewer' → the ``reviewer_email`` the request names (its trigger's
      ``entity_data``), else as below
    - 'entity_owner' → owners of the trigger entity (``resolve_owner_emails``)
    - 'owner' → ``owner`` field of the trigger entity, else as 'entity_owner'
    - 'reviewer' → entity reviewer_email (else the domain owners, else the Data Stewards and admins)
    - 'domain_owners' / 'DomainOwner' / 'ContractApprover' → see ``_owner_approvers``
    - 'business:<uuid>' → business role → look up entity owners from business_owners table
    - Legacy aliases like 'data_stewards', 'admins', etc.
    - Any other name: an app role id or name, else the name as written (a bare
      group name, as stored before the picker sent the prefix)
    - **Comma-separated list of any of the above** → recurse on each
      segment, flatten results. This is what the Workflow Designer's
      "Custom principals" toggle emits: a role/literal token from the
      Select plus any users / groups picked from the PrincipalPicker.
    """
    from src.db_models.settings import AppRoleDb
    from src.db_models.business_roles import BusinessRoleDb
    from src.db_models.business_owners import BusinessOwnerDb

    # Recursion gate for the mixed-shape list. We check for ``,`` first
    # so each segment hits the rest of this function in isolation and
    # role tokens / aliases / business: prefixes still resolve.
    if ',' in role_spec:
        out: List[tuple] = []
        seen: Dict[tuple, int] = {}
        for segment in role_spec.split(','):
            seg = segment.strip()
            if not seg:
                continue
            for identifier, role_uuid in _resolve_role_to_users(db, seg, context):
                if not identifier:
                    continue
                # One principal, one row: emails and names ignore case and
                # ``user:alice`` is ``alice``, as on delivery (``is_user``)
                key = (principal_identity(identifier) if not role_uuid else identifier,
                       role_uuid)
                if key not in seen:
                    seen[key] = len(out)
                    out.append((identifier, role_uuid))
                elif out[seen[key]][0].startswith(_USER_PREFIX) and not role_uuid \
                        and not identifier.startswith(_USER_PREFIX):
                    # The bare name also reaches a group of that name: keep it
                    out[seen[key]] = (identifier, role_uuid)
        return out

    # The explicit forms keep their prefix in what is stored, so the delivery
    # (NotificationsManager) never reads them as a role name; an email can't
    # be one and stays bare.
    if role_spec.startswith(_USER_PREFIX):
        user = role_spec[len(_USER_PREFIX):].strip()
        if not user:
            return []
        return [(user if '@' in user else _USER_PREFIX + user, None)]

    if role_spec.startswith(_GROUP_PREFIX):
        # The stored ids (``;id=..;ext=..``, #1789) stay with the group: the
        # notification's recipient carries them, so membership is read by id
        from src.common.group_principals import GroupRef, format_group_principal, split_group_ids

        ref = split_group_ids(role_spec[len(_GROUP_PREFIX):])
        group = _decode_group_name(ref.name).strip()
        if not group:
            return []
        return [(format_group_principal(GroupRef(group, ref.group_id, ref.external_id)), None)]

    if '@' in role_spec:
        # Pre-comma-split single email -- treat as a direct recipient.
        return [(role_spec, None)]

    if _UUID_RE.match(role_spec):
        role_by_id = db.query(AppRoleDb).filter(AppRoleDb.id == role_spec).first()
        if role_by_id:
            return [(role_by_id.name, role_by_id.id)]

    # Map shorthand names to role names (legacy support)
    role_aliases = {
        'project_owners': 'ProjectOwner',
        'data_stewards': 'DataSteward',
        'data_steward': 'DataSteward',
        'admins': 'Admin',
    }

    # 'trigger_user' is the name the default workflows use for the requester.
    if role_spec in ('requester', 'trigger_user'):
        requester = _requester_email(context)
        return [(requester, None)] if requester else []

    if role_spec == 'reviewer':
        # The reviewer the request names (e.g. a Generation Run's review
        # assignee). Without one, the entity's reviewer below, else the
        # fallback there (#1895's rule, for every request)
        tc = getattr(context, 'trigger_context', None)
        reviewer = (getattr(tc, 'entity_data', None) or {}).get('reviewer_email')
        if reviewer:
            return [(reviewer, None)]

    if role_spec == 'entity_owner':
        return [(email, None) for email in _entity_owner_emails(db, context)]

    if role_spec == 'owner':
        # Most trigger payloads (e.g. on_publish / on_unpublish) carry no
        # `owner`; fall back to the entity's owners.
        owner = context.entity.get('owner') if context.entity else None
        if owner:
            return [(owner, None)]
        return [(email, None) for email in _entity_owner_emails(db, context)]

    owner_approver = _OWNER_APPROVER_TOKENS.get(role_spec.lower().replace(' ', '').replace('_', ''))
    if owner_approver:
        return _owner_approvers(db, owner_approver, context, token=role_spec)

    if role_spec == 'reviewers':
        # Every named reviewer of an Authority Relation review (entity_data.reviewers)
        reviewers = (context.entity or {}).get('reviewers') or []
        return [(r['principal'], None) for r in reviewers if isinstance(r, dict) and r.get('principal')]

    if role_spec == 'reviewer':
        # Reviewer chosen by the requester (e.g. concept submit-for-review puts
        # it on entity_data.reviewer_email). Without one, the fallback below,
        # so the approval is never left without an approver.
        reviewer = context.entity.get('reviewer_email') if context.entity else None
        if reviewer:
            return [(reviewer, None)]
        # No reviewer was picked (#1783): the owners of the entity's domain, else
        # the Data Stewards and admins (_owner_approvers), so the approval reaches
        # someone who can decide it
        return _owner_approvers(db, 'DomainOwner', context)

    if role_spec in role_aliases:
        role_name = role_aliases[role_spec]
        role = db.query(AppRoleDb).filter(AppRoleDb.name == role_name).first()
        if not role:
            # Try normalized match
            normalized = role_name.lower().replace(' ', '')
            for r in db.query(AppRoleDb).all():
                if r.name.lower().replace(' ', '') == normalized:
                    return [(r.name, r.id)]
        return [(role_name, role.id if role else None)]

    # Business role: prefixed with "business:"
    if role_spec.startswith('business:'):
        br_id = role_spec[len('business:'):]
        br = db.query(BusinessRoleDb).filter(BusinessRoleDb.id == br_id).first()
        if not br:
            logger.warning(f"Business role {br_id} not found")
            return []

        _, lookup_object_id = _underlying_entity(context)

        # Runtime resolution: look up who holds this business role for this entity
        owners = (
            db.query(BusinessOwnerDb)
            .filter(
                BusinessOwnerDb.role_id == br.id,
                BusinessOwnerDb.object_id == lookup_object_id,
                BusinessOwnerDb.is_active.is_(True),
            )
            .all()
        )

        if not owners:
            # No one assigned this role for this entity
            logger.warning(
                f"No active {br.name} assigned to object_id={lookup_object_id} "
                f"(triggered on {context.entity_type} {context.entity_id} / "
                f"{context.entity_name})"
            )
            return []

        # A group owner (#1795) gives its members: they are the holders of the role
        out = [(o.user_email, str(br.id)) for o in owners if o.principal_type != 'group']
        group_ids = [o.group_id for o in owners if o.principal_type == 'group' and o.group_id]
        if group_ids:
            out += [(name, str(br.id)) for name in _group_member_user_names_by_id(group_ids)]
        return out

    # App role UUID (preferred new format)
    role_by_id = db.query(AppRoleDb).filter(AppRoleDb.id == role_spec).first()
    if role_by_id:
        return [(role_by_id.name, role_by_id.id)]

    # Fallback: role name (legacy), ignoring case, spaces and underscores so
    # 'data_steward' matches 'Data Steward'
    normalized = role_spec.lower().replace(' ', '').replace('_', '')
    for r in db.query(AppRoleDb).all():
        if r.name.lower().replace(' ', '').replace('_', '') == normalized:
            return [(r.name, r.id)]

    return [(role_spec, None)]


# Map raw entity_type strings to human-friendly labels used in approval
# notification subtitles/descriptions. Anything not listed falls back to a
# title-cased version of the raw string.
_ENTITY_TYPE_LABELS: Dict[str, str] = {
    "data_product": "Data Product",
    "data_contract": "Data Contract",
    "data_domain": "Data Domain",
    "data_asset_review": "Data Asset Review",
    "metadata_generation_run": "Generation Run",
    "access_grant": "Access Grant",
    "asset": "Asset",
    "ontology_concept": "Concept",
    "ontology_collection": "Concept Scheme",
    "concept_changeset": "Concept Changeset",
    "metric_view": "Metric View",
}


def _humanize_entity_type(entity_type: Optional[str]) -> str:
    if not entity_type:
        return "Entity"
    label = _ENTITY_TYPE_LABELS.get(entity_type.lower())
    if label:
        return label
    return entity_type.replace("_", " ").title()


def _server_entity_name(db: Optional[Session], entity_type: Any, entity_id: Any) -> Optional[str]:
    """The name Ontos stores for a data product or contract; None when it can't say.

    Approvers see this name, never one sent with the request (#1615 review): a requester
    could otherwise make an approval read as being for another entity.
    """
    if db is None or not entity_id:
        return None
    kind = str(entity_type or '').lower().replace(' ', '')
    try:
        if kind in ('data_product', 'dataproduct'):
            from src.db_models.data_products import DataProductDb as model
        elif kind in ('data_contract', 'datacontract'):
            from src.db_models.data_contracts import DataContractDb as model
        else:
            return None
        # a savepoint: a failed SELECT aborts the whole transaction on Postgres, and
        # this session is the step's own
        with db.begin_nested():
            name = db.query(model.name).filter(model.id == str(entity_id)).scalar()
    except SQLAlchemyError:
        logger.warning(f"Could not read the name of {kind} {entity_id}", exc_info=True)
        return None
    return str(name) if name else None


def _extract_approval_facets(
    context: "StepContext", db: Optional[Session] = None,
) -> Dict[str, Any]:
    """Pull readable request facets out of the trigger entity_data.

    The approval step is generic, but the most common payload — access
    grant requests — carries the underlying resource + permission/duration/
    reason inside ``context.entity`` (which is the splatted ``entity_data``
    from ``AccessGrantsManager.create_request``). We surface these so the
    notification subtitle/description and the Approve/Reject dialog can
    show meaningful context instead of bare UUIDs.

    Returns a dict of optional keys. Callers should ``dict.get`` defensively
    because non-access-grant triggers won't populate any of these.
    """
    facets: Dict[str, Any] = {}
    entity = context.entity if isinstance(context.entity, dict) else {}

    # For ``access_grant`` triggers the proxy ``entity_type`` is
    # ``access_grant``; the underlying object (data product, contract, …)
    # is carried inside ``entity_data`` and is what an approver actually
    # wants to inspect / link to.
    if context.entity_type and context.entity_type.lower() == "access_grant":
        underlying_type = entity.get("entity_type")
        underlying_id = entity.get("entity_id")
        # From the database, never the request's own entity_name / data_product_name
        underlying_name = _server_entity_name(db, underlying_type, underlying_id)
        if underlying_type:
            facets["underlying_entity_type"] = str(underlying_type)
        if underlying_id:
            facets["underlying_entity_id"] = str(underlying_id)
        if underlying_name:
            facets["underlying_entity_name"] = str(underlying_name)

        permission = entity.get("permission_level")
        if permission:
            facets["permission_level"] = str(permission)

        duration = entity.get("requested_duration_days")
        if isinstance(duration, (int, float)):
            facets["requested_duration_days"] = int(duration)
        elif isinstance(duration, str) and duration.strip().isdigit():
            facets["requested_duration_days"] = int(duration.strip())

        reason = entity.get("reason")
        if reason:
            facets["reason"] = str(reason)

        request_id = entity.get("request_id") or context.entity_id
        if request_id:
            facets["request_id"] = str(request_id)

    # --- Universal extras (all trigger types) ---

    on_behalf_of = entity.get("on_behalf_of")
    if isinstance(on_behalf_of, dict) and on_behalf_of.get("type") and on_behalf_of.get("value"):
        facets["on_behalf_of"] = {
            "type": str(on_behalf_of["type"]),
            "value": str(on_behalf_of["value"]),
        }

    step_results = entity.get("step_results") or entity.get("required_fields_answers")
    if isinstance(step_results, dict) and step_results:
        facets["step_results"] = step_results

    # Full entity_data for the frontend's generic key→value detail section.
    if entity:
        facets["full_payload"] = dict(entity)

    return facets


def _build_approval_subtitle(
    context: "StepContext",
    facets: Dict[str, Any],
    entity_display: str,
) -> str:
    """Readable subtitle for the approval notification card.

    Examples:
        - "Read access to Data Product: Sales Pipeline"
        - "Data Contract: orders-v1"
    """
    if context.entity_type and context.entity_type.lower() == "access_grant":
        permission = facets.get("permission_level")
        underlying_type_label = _humanize_entity_type(
            facets.get("underlying_entity_type")
        )
        if permission and facets.get("underlying_entity_name"):
            return (
                f"{permission.title()} access to {underlying_type_label}: "
                f"{facets['underlying_entity_name']}"
            )
        if facets.get("underlying_entity_name"):
            return (
                f"Access to {underlying_type_label}: "
                f"{facets['underlying_entity_name']}"
            )
        # Fallback: no underlying entity resolved — at least avoid showing
        # the raw access_grant UUID.
        return f"Access request from {_requester_email(context) or 'unknown user'}"

    return f"{_humanize_entity_type(context.entity_type)}: {entity_display}"


def _build_approval_description(
    *,
    context: "StepContext",
    facets: Dict[str, Any],
    approval_message: Optional[str],
) -> str:
    """Multi-line, label/value description for the approval notification.

    Mirrors what the dialog renders but as plain text so the bell card and
    email recipients see the same information.
    """
    lines: List[str] = []

    requester = _requester_email(context) or "Unknown"
    lines.append(f"Requester: {requester}")

    underlying_type = facets.get("underlying_entity_type")
    if underlying_type:
        resource_label = _humanize_entity_type(underlying_type)
        resource_name = (
            facets.get("underlying_entity_name")
            or facets.get("underlying_entity_id")
            or ""
        )
        if resource_name:
            lines.append(f"Resource: {resource_label} · {resource_name}")
        else:
            lines.append(f"Resource: {resource_label}")
    elif context.entity_name or context.entity_id:
        resource_label = _humanize_entity_type(context.entity_type)
        resource_name = context.entity_name or context.entity_id
        lines.append(f"Resource: {resource_label} · {resource_name}")

    permission = facets.get("permission_level")
    if permission:
        lines.append(f"Permission: {permission}")

    duration = facets.get("requested_duration_days")
    if isinstance(duration, int):
        lines.append(f"Duration: {duration} day{'s' if duration != 1 else ''}")

    reason = facets.get("reason")
    if reason:
        lines.append(f"Reason: {reason}")

    if approval_message:
        lines.append(f"Workflow message: {approval_message}")

    # Optional free-form fields carried on the entity. Mirrors the legacy
    # behaviour for non-access-grant approval payloads.
    entity = context.entity if isinstance(context.entity, dict) else {}
    msg = entity.get("message")
    if msg and msg != approval_message:
        lines.append(f"Message: {msg}")
    justification = entity.get("justification")
    if justification and justification != reason:
        lines.append(f"Justification: {justification}")

    return "\n".join(lines)


class ApprovalStepHandler(StepHandler):
    """Handler for approval steps - creates actionable notifications and pauses workflow."""

    def execute(self, context: StepContext) -> StepResult:
        from uuid import uuid4
        from src.models.notifications import Notification, NotificationType
        from src.repositories.notification_repository import notification_repo
        
        # Default workflows loaded before 'approvers' was used in the YAML
        # store the approver under 'approver_role'; accept it so existing
        # databases keep working without reloading the defaults.
        approvers = self._config.get('approvers') or self._config.get('approver_role', '')
        timeout_days = self._config.get('timeout_days', 7)
        require_all = self._config.get('require_all', False)
        approval_message = self._config.get('message', '')
        
        if not approvers:
            return StepResult(passed=False, error="No approvers configured")

        # Render ${entity_name} etc., as notification steps do.
        if approval_message:
            approval_message = substitute_template(approval_message, context)

        try:
            # Resolve approvers - returns list of (identifier, role_id or None)
            resolved_approvers = self._resolve_approvers(approvers, context)

            # An approver spec can legitimately resolve to nobody (e.g. a
            # business role with no owner assigned on this entity). Route to
            # the Admin role rather than dead-ending the request silently.
            if not resolved_approvers and approvers != 'admins':
                logger.warning(
                    f"Approval step: no approvers resolved for '{approvers}' on "
                    f"{context.entity_type}:{context.entity_id}; falling back to Admin role"
                )
                resolved_approvers = self._resolve_approvers('admins', context)

            if not resolved_approvers:
                return StepResult(passed=False, error="Could not resolve any approvers")
            
            # Extract human-readable facets from the trigger's entity_data so
            # the notification + approval dialog can show the underlying
            # request (requester, resource, permission, duration, reason)
            # instead of just the proxy ``access_grant`` UUID. Best-effort —
            # the approval step is generic and only access-grant triggers
            # populate these fields today.
            facets = _extract_approval_facets(context, self._db)

            # An access request's proxy name is the requester's: not shown to approvers
            proxy = (context.entity_type or '').lower() in _PROXY_ENTITY_TYPES
            entity_display = (
                facets.get("underlying_entity_name")
                or (None if proxy else context.entity_name)
                or facets.get("underlying_entity_id")
                or context.entity_id
            )

            # Create actionable notification for each approver
            created_count = 0
            # The targets told about the approval: only they decide it (#1119)
            notified: List[tuple] = []
            for approver_id, role_uuid in resolved_approvers:
                try:
                    subtitle = _build_approval_subtitle(context, facets, entity_display)
                    description = _build_approval_description(
                        context=context,
                        facets=facets,
                        approval_message=approval_message,
                    )
                    # Keys of its texts, so the bell shows them in the user's language
                    i18n_data = approval_notification_i18n(
                        description, self._config.get('message'), approval_message,
                        lambda name: substitute_template('${' + name + '}', context),
                        _ENTITY_TYPE_LABELS,
                    )

                    notification = Notification(
                        id=str(uuid4()),
                        created_at=utc_now(),
                        type=NotificationType.ACTION_REQUIRED,
                        title="Approval Required",
                        subtitle=subtitle,
                        description=description,
                        recipient=approver_id,  # Keep for backwards compat / email recipients
                        recipient_role_id=role_uuid,  # Store role UUID if this is a role
                        action_type="workflow_approval",
                        action_payload={
                            "execution_id": context.execution_id,
                            # The approval step this notification is for, so
                            # only its approvers can answer it
                            "step_id": context.step_id,
                            "workflow_id": context.workflow_id,
                            "workflow_name": context.workflow_name,
                            "entity_type": context.entity_type,
                            "entity_id": context.entity_id,
                            "entity_name": entity_display if proxy else context.entity_name,
                            # The name the requester gave: only for texts to the requester
                            **({"requester_entity_name": context.entity_name}
                               if proxy and context.entity_name else {}),
                            "requester_email": _requester_email(context),
                            "timeout_days": timeout_days,
                            # Structured request context for the approval
                            # dialog. All optional; only access-grant
                            # triggers populate the underlying_* / request_*
                            # fields today.
                            **facets,
                            "workflow_message": approval_message or None,
                            # The step has an on_clarify branch: the dialog offers
                            # "Request clarification" (config.on_clarify)
                            "can_clarify": bool(
                                self._config.get('on_clarify')
                                and _takes_clarification(context.entity_type)
                            ),
                        },
                        can_delete=False,  # Must respond to this notification
                        read=False,
                        data=i18n_data,
                    )
                    notification_repo.create(db=self._db, obj_in=notification)
                    created_count += 1
                    notified.append((approver_id, role_uuid))
                    logger.info(f"Approval notification created for {approver_id}" + (f" (role: {role_uuid})" if role_uuid else ""))
                except Exception as e:
                    logger.warning(f"Failed to create approval notification for {approver_id}: {e}")
            
            if created_count == 0:
                return StepResult(
                    passed=False,
                    error="Failed to create approval notifications",
                    data={'approvers': [a[0] for a in resolved_approvers]}
                )
            
            # Return blocking=True to pause workflow and wait for approval
            return StepResult(
                passed=True,  # Initial pass, actual result comes when approval is handled
                message=f"Approval requested from: {', '.join(a[0] for a in resolved_approvers)}",
                data={
                    'approvers': [a[0] for a in resolved_approvers],
                    # With require_all, each target decides once (#1119): those
                    # whose notification was created, a target nobody told
                    # about the approval would keep it waiting
                    'resolved_targets': [
                        {'target': a[0], 'role_id': a[1]} for a in notified
                    ],
                    'timeout_days': timeout_days,
                    'require_all': require_all,
                    'status': 'pending',
                    'notifications_created': created_count,
                },
                blocking=True,  # Pause workflow until resume_workflow() is called
            )
        except Exception as e:
            logger.exception(f"Approval step failed: {e}")
            return StepResult(passed=False, error=str(e))

    def _resolve_approvers(self, approvers: str, context: StepContext) -> List[tuple]:
        """Resolve approver specification to list of (identifier, role_uuid) tuples."""
        return _resolve_role_to_users(self._db, approvers, context)


def _notification_subtitle(
    context: StepContext, name: Optional[str] = None,
) -> Optional[str]:
    """Subtitle of a notification step: the entity's type and name (else its id).

    An access request runs on the proxy ``access_grant`` whose id is the request's: the
    subtitle names the requested entity instead (#1615), by ``name`` (the caller picks it
    per recipient, see ``_recipient_entity_name``), else its id.
    """
    if (context.entity_type or '').lower() in _PROXY_ENTITY_TYPES:
        entity = context.entity if isinstance(context.entity, dict) else {}
        underlying_type = entity.get('entity_type')
        ref = name or entity.get('entity_id') or context.entity_id
        if underlying_type and ref:
            return f"{_humanize_entity_type(str(underlying_type))}: {ref}"
    ref = context.entity_name or context.entity_id
    return f"{context.entity_type}: {ref}" if ref else None


def _recipient_entity_name(
    context: StepContext, recipient: Optional[str], server_name: Optional[str],
) -> Optional[str]:
    """The requested entity's name a recipient of an access request's notice sees.

    The requester: the name they sent (what they saw), so nothing new becomes readable to
    them. Anyone else: the stored name (``_server_entity_name``), never the sent one.
    """
    entity = context.entity if isinstance(context.entity, dict) else {}
    requester = (_requester_email(context) or '').strip().lower()
    if requester and (recipient or '').strip().lower() == requester:
        return entity.get('entity_name') or context.entity_name
    return server_name


class NotificationStepHandler(StepHandler):
    """Handler for notification steps - sends notifications via NotificationsManager."""

    def execute(self, context: StepContext) -> StepResult:
        from uuid import uuid4
        from src.models.notifications import Notification, NotificationType
        from src.repositories.notification_repository import notification_repo
        
        recipients = self._config.get('recipients', '')
        template = self._config.get('template', '')
        custom_message = self._config.get('custom_message')
        
        if not recipients:
            return StepResult(passed=False, error="No recipients configured")
        
        try:
            # Resolve recipients
            resolved_recipients = self._resolve_recipients(recipients, context)
            
            # The decision of a status change request (approved / denied /
            # clarification): the product, target status, approver and the
            # approver's message, built from params (translated by the frontend)
            decision_notice = None if custom_message else status_change_decision_notice(
                template, context.entity_type, context.entity_name, context.entity_id,
                _status_change_target(context), context.user_email,
                list((context.step_results or {}).values()),
            )
            if decision_notice:
                title, message, i18n_data = decision_notice
            else:
                # Build notification message with variable substitution
                raw_message = custom_message or self._get_template_message(template, context)
                message = substitute_template(raw_message, context)
                title = substitute_template(self._get_template_title(template, context), context)
                # Keys of the built-in texts, so the bell shows them in the user's language
                i18n_data = notification_step_i18n(
                    template, custom_message, context.entity_type,
                    context.entity_name or context.entity_id,
                    lambda name: substitute_template('${' + name + '}', context),
                )
            link = None
            if not custom_message and template in LIFECYCLE_TEMPLATES:
                # Reason, sunset date and replacement, each on its own line when set
                message, i18n_data, link = lifecycle_notice(
                    template, context.entity_type, context.entity_id,
                    context.entity_name or context.entity_id, context.entity or {},
                )
            
            # Determine notification type based on template
            notification_type = self._get_notification_type(template)
            
            # Determine if this is an actionable notification (for approvals)
            action_type = None
            action_payload = None
            can_delete = True
            
            if template in ('approval_requested', 'request_submitted'):
                # This will be handled by the approval step, not notification
                pass
            elif template in ('request_approved', 'request_rejected'):
                can_delete = True
            
            # Resolve channels: step config overrides global defaults
            channels = self._config.get('channels') or self._get_default_channels()

            # Non-blocking: strip 'email' if present in legacy/saved configs.
            # Email is out of scope in v1 (non-portable across customer environments).
            if channels and 'email' in channels:
                logger.warning(
                    "'email' channel is not supported in v1 (non-portable across customer environments). "
                    "Stripping from channels — use 'webhook' to your own email provider instead."
                )
                channels = [c for c in channels if c != 'email']
            
            # Typed-ID manual runs have no entity name: fall back to the id and
            # leave the subtitle out when neither is known.
            proxy = (context.entity_type or '').lower() in _PROXY_ENTITY_TYPES
            entity = context.entity if isinstance(context.entity, dict) else {}
            server_name = _server_entity_name(
                self._db, entity.get('entity_type'), entity.get('entity_id'),
            ) if proxy else None
            subtitle = _notification_subtitle(context)

            created_count = 0
            email_count = 0
            # The in-app notices, so a later step can withdraw one (see
            # WorkflowExecutor._withdraw_approval_notices)
            notices: List[Dict[str, str]] = []

            # --- in_app channel ---
            if 'in_app' in channels:
                for recipient_id, role_uuid in resolved_recipients:
                    try:
                        notification = Notification(
                            id=str(uuid4()),
                            created_at=utc_now(),
                            type=notification_type,
                            title=title,
                            subtitle=_notification_subtitle(
                                context, _recipient_entity_name(
                                    context, recipient_id, server_name),
                            ) if proxy else subtitle,
                            description=message,
                            link=link,
                            recipient=recipient_id,
                            recipient_role_id=role_uuid,
                            action_type=action_type,
                            action_payload=action_payload,
                            can_delete=can_delete,
                            read=False,
                            data=i18n_data,
                        )
                        notification_repo.create(db=self._db, obj_in=notification)
                        created_count += 1
                        notices.append({'id': notification.id, 'recipient': recipient_id})
                        logger.info(f"Notification created for {recipient_id}: {title}")
                    except Exception as e:
                        logger.warning(f"Failed to create notification for {recipient_id}: {e}")

            # --- email channel ---
            if 'email' in channels:
                try:
                    from src.common.email_service import EmailService
                    email_svc = EmailService.from_settings(self._db)
                    if email_svc:
                        email_addrs = [
                            a for a in (_strip_user_prefix(r[0]) for r in resolved_recipients)
                            if '@' in a
                        ]
                        if email_addrs:
                            sent = email_svc.send(
                                to=email_addrs,
                                subject=title,
                                body_text=message,
                            )
                            if sent:
                                email_count = len(email_addrs)
                    else:
                        logger.debug("Email channel requested but email not configured")
                except Exception as e:
                    logger.warning(f"Email channel failed: {e}")

            # --- webhook channel delegates to WebhookStepHandler internally ---
            if 'webhook' in channels:
                webhook_url = self._config.get('webhook_url')
                if webhook_url:
                    try:
                        import json as _json
                        import urllib.request
                        payload = _json.dumps({
                            'title': title,
                            'message': message,
                            'entity_type': context.entity_type,
                            'entity_id': context.entity_id,
                            'entity_name': context.entity_name,
                        }).encode()
                        req = urllib.request.Request(
                            webhook_url,
                            data=payload,
                            headers={'Content-Type': 'application/json'},
                            method='POST',
                        )
                        with urllib.request.urlopen(req, timeout=10):
                            pass
                    except Exception as e:
                        logger.warning(f"Webhook notification failed: {e}")

            total = created_count + email_count
            if total == 0:
                return StepResult(
                    passed=False,
                    error="Failed to create any notifications",
                    data={'recipients': [r[0] for r in resolved_recipients], 'template': template}
                )
            
            return StepResult(
                passed=True,
                message=f"Notification sent to: {', '.join(r[0] for r in resolved_recipients)}",
                data={
                    'recipients': [r[0] for r in resolved_recipients],
                    'template': template,
                    'message': message,
                    'created_count': created_count,
                    'email_count': email_count,
                    'channels': channels,
                    'notices': notices,
                }
            )
        except Exception as e:
            logger.exception(f"Notification step failed: {e}")
            return StepResult(passed=False, error=str(e))

    def _get_default_channels(self) -> List[str]:
        """Read global default notification channels from settings."""
        try:
            import json as _json
            from src.db_models.app_settings import AppSettingDb as SettingDb
            row = self._db.query(SettingDb).filter(SettingDb.key == "notification_channel_defaults").first()
            if row:
                cfg = _json.loads(row.value) if isinstance(row.value, str) else row.value
                return cfg.get("channels", ["in_app"])
        except Exception:
            pass
        return ["in_app"]

    def _resolve_recipients(self, recipients: str, context: StepContext) -> List[tuple]:
        """Resolve recipient specification to list of (identifier, role_uuid) tuples."""
        return _resolve_role_to_users(self._db, recipients, context)

    def _get_template_title(self, template: str, context: StepContext) -> str:
        """Get notification title from template."""
        return TEMPLATE_TITLES.get(template, DEFAULT_TEMPLATE_TITLE)

    def _get_template_message(self, template: str, context: StepContext) -> str:
        """Get message from template."""
        entity_display = context.entity_name or context.entity_id
        return TEMPLATE_MESSAGES.get(template, DEFAULT_TEMPLATE_MESSAGE).format(
            entity_type=context.entity_type, entity_name=entity_display,
        )

    def _get_notification_type(self, template: str) -> 'NotificationType':
        """Get notification type based on template."""
        from src.models.notifications import NotificationType
        
        if template in ('validation_failed', 'request_rejected', 'product_rejected', 'pii_detected',
                         'status_change_denied'):
            return NotificationType.ERROR
        elif template in ('approval_requested',):
            return NotificationType.ACTION_REQUIRED
        elif template in LIFECYCLE_TEMPLATES:
            return NotificationType.WARNING
        elif template in ('validation_passed', 'request_approved', 'product_approved',
                          'status_change_approved'):
            return NotificationType.SUCCESS
        else:
            return NotificationType.INFO


class TagNotFoundError(CodedValueError):
    """An assign-tag step names a tag that is not in the catalog."""

    code = 'tag_not_found'

    def __init__(self, tag: str):
        super().__init__(
            f"Tag '{tag}' not found; create it in the tag catalog first", tag=tag,
        )


class AssignTagStepHandler(StepHandler):
    """Handler for tag assignment steps — persists via TagsManager."""

    def execute(self, context: StepContext) -> StepResult:
        key = self._config.get('key', '')
        value = self._config.get('value')
        value_source = self._config.get('value_source')
        
        if not key:
            return StepResult(passed=False, error="No tag key configured")
        
        try:
            if value_source:
                resolved_value = self._resolve_value_source(value_source, context)
                if not resolved_value:
                    return StepResult(passed=False, error="Could not resolve tag value")
            else:
                # No fixed value assigns the tag key-only (None, not '').
                resolved_value = value if value not in (None, '') else None

            logger.info(
                "Assigning tag %s%s to %s %s", key,
                f"={resolved_value}" if resolved_value is not None else " (no value)",
                context.entity_type, context.entity_id,
            )

            # Persist via TagsManager. ``effective_value`` is what the entity holds
            # afterwards: a key-only assign keeps a value the entity already has.
            # A before_update gate only records the write (``deferred``): the step
            # records are committed as the gate runs, so a tag written here would
            # stay when a later step blocks the update. The update writes it
            # (``apply_deferred_tag_writes``), after its own tags and in its commit.
            persisted = False
            wrote = False
            deferred = None
            effective_value = resolved_value
            tag = None
            try:
                from src.controller.tags_manager import TagsManager
                tags_mgr = TagsManager()
                # Savepoint: a database error in the lookup or the write rolls back
                # only the tag operation. On PostgreSQL a failed statement aborts the
                # whole transaction, and the run could not record this failed step.
                with self._db.begin_nested():
                    tag_entity_type, tag_entity_id = _tag_target(self._db, context)
                    tag = tags_mgr.get_tag_by_fqn(db=self._db, fqn=key)
                    if tag:
                        existing = None
                        # A tag an earlier remove-tag step of this gate removes isn't there
                        # any more: assign it again (recorded after the removal)
                        removed = tag.fully_qualified_name in _deferred_removals(context)
                        if resolved_value is None and not removed:
                            existing = next(
                                (t for t in tags_mgr.list_assigned_tags(
                                    self._db, entity_id=tag_entity_id,
                                    entity_type=tag_entity_type,
                                ) if t.tag_id == tag.id),
                                None,
                            )
                        if existing is not None:
                            # Already assigned: nothing to write (and no change-log entry).
                            effective_value = existing.assigned_value
                        if _trigger_type(context) == 'before_update':
                            # Recorded even when the tag is stored: a ``tags`` list in
                            # the update may drop it, and the update writes this after it
                            deferred = {
                                'action': 'assign',
                                'seq': len(context.step_results or {}),
                                'entity_type': tag_entity_type,
                                'entity_id': tag_entity_id,
                                'tag_id': str(tag.id),
                                'assigned_value': resolved_value,
                            }
                        elif existing is None:
                            tags_mgr.add_tag_to_entity(
                                db=self._db,
                                entity_id=tag_entity_id,
                                entity_type=tag_entity_type,
                                tag_id=tag.id,
                                assigned_value=resolved_value,
                                user_email=context.user_email,
                                commit=False,
                            )
                            wrote = True
                        persisted = deferred is None
                if not tag:
                    # Nothing was assigned, so the step must not pass
                    return _rule_step_error(TagNotFoundError(key))
                if wrote:
                    # Flushed with the run, which commits the step records. The asset's
                    # search entry is refreshed once the run commits
                    tags_mgr.refresh_asset_search_after_commit(self._db, tag_entity_type, tag_entity_id)
            except Exception:
                # Same false success as a missing tag: nothing was assigned.
                logger.exception("TagsManager failed assigning tag %s", key)
                return StepResult(passed=False, error=f"Could not assign tag '{key}'")

            if isinstance(context.entity.get('tags'), list):
                # A before_update request's tag list (the tags after the update):
                # this tag goes on top of it, as the update writes it
                context.entity['tags'] = _with_listed_tag(
                    context.entity['tags'], tag.fully_qualified_name if tag else key,
                    resolved_value, str(tag.id) if tag else None,
                )
            else:
                if context.entity.get('tags') is None:
                    context.entity['tags'] = {}  # none yet, or an update request's null
                if effective_value is not None:
                    context.entity['tags'][key] = effective_value
                else:
                    # Key-only, with no stored value: rules see the tag as true, like
                    # the compliance loader shows key-only tags.
                    context.entity['tags'].setdefault(key, True)

            label = f"{key}={resolved_value}" if resolved_value is not None else key
            if deferred is not None:
                suffix = " (written when the update passes its gates)"
            else:
                suffix = " (persisted)" if persisted else " (context only)"
            data = {'key': key, 'value': resolved_value, 'persisted': persisted}
            if deferred is not None:
                data['deferred_tag_write'] = deferred
            return StepResult(passed=True, message=f"Assigned tag {label}{suffix}", data=data)
        except Exception as e:
            logger.exception(f"Assign tag step failed: {e}")
            return StepResult(passed=False, error=str(e))

    def _resolve_value_source(self, source: str, context: StepContext) -> Optional[str]:
        """Resolve dynamic value source."""
        if source == 'current_user':
            return context.user_email
        elif source == 'project_name':
            return context.entity.get('project_name') or context.entity.get('project_id')
        elif source == 'entity_name':
            return context.entity_name
        elif source == 'timestamp':
            return utc_now().isoformat()
        else:
            return None


class RemoveTagStepHandler(StepHandler):
    """Handler for tag removal steps — persists via TagsManager."""

    def execute(self, context: StepContext) -> StepResult:
        key = self._config.get('key', '')
        
        if not key:
            return StepResult(passed=False, error="No tag key configured")
        
        try:
            logger.info(f"Removing tag {key} from {context.entity_type} {context.entity_id}")

            # Persist via TagsManager; a before_update gate only records the
            # removal, as an assign-tag step does (``apply_deferred_tag_writes``)
            persisted = False
            deferred = None
            tag = None
            try:
                from src.controller.tags_manager import TagsManager
                tags_mgr = TagsManager()
                # Savepoint as in AssignTagStepHandler: a database error here must
                # not leave the run unable to record the step
                with self._db.begin_nested():
                    tag_entity_type, tag_entity_id = _tag_target(self._db, context)
                    tag = tags_mgr.get_tag_by_fqn(db=self._db, fqn=key)
                    if tag and _trigger_type(context) == 'before_update':
                        deferred = {
                            'action': 'remove',
                            'seq': len(context.step_results or {}),
                            'entity_type': tag_entity_type,
                            'entity_id': tag_entity_id,
                            'tag_id': str(tag.id),
                            'tag_fqn': tag.fully_qualified_name,
                        }
                    elif tag:
                        persisted = tags_mgr.remove_tag_from_entity(
                            db=self._db,
                            entity_id=tag_entity_id,
                            entity_type=tag_entity_type,
                            tag_id=tag.id,
                            user_email=context.user_email,
                            commit=False,
                        )
                if persisted:
                    # Flushed with the run (as the assign step); the search entry is
                    # refreshed once the run commits
                    tags_mgr.refresh_asset_search_after_commit(self._db, tag_entity_type, tag_entity_id)
                elif not tag:
                    logger.warning(f"Tag '{key}' not found by FQN — context updated only")
            except Exception as e:
                persisted = False
                logger.warning(f"TagsManager integration failed (context still updated): {e}")
            
            if isinstance(context.entity.get('tags'), dict) and key in context.entity['tags']:
                del context.entity['tags'][key]
            elif isinstance(context.entity.get('tags'), list):
                # A before_update request's tag list: the update removes it after the list
                context.entity['tags'] = _without_listed_tag(
                    context.entity['tags'], tag.fully_qualified_name if tag else key,
                    str(tag.id) if tag else None,
                )

            if deferred is not None:
                suffix = " (written when the update passes its gates)"
            else:
                suffix = " (persisted)" if persisted else " (context only)"
            data = {'key': key, 'persisted': persisted}
            if deferred is not None:
                data['deferred_tag_write'] = deferred
            return StepResult(passed=True, message=f"Removed tag {key}{suffix}", data=data)
        except Exception as e:
            logger.exception(f"Remove tag step failed: {e}")
            return StepResult(passed=False, error=str(e))


class ConditionalStepHandler(StepHandler):
    """Handler for conditional branching steps."""

    def execute(self, context: StepContext) -> StepResult:
        from src.common.compliance_dsl import Lexer, Parser, Evaluator
        
        condition = self._config.get('condition', '')
        if not condition:
            return StepResult(passed=False, error="No condition configured")
        
        try:
            # Parse and evaluate condition
            lexer = Lexer(condition)
            tokens = lexer.tokenize()
            parser = Parser(tokens)
            ast = parser.parse_expression()
            evaluator = Evaluator(_rule_object(self._db, context))
            result = evaluator.evaluate(ast)
            
            # The condition was evaluated, so the step succeeded; its result only
            # picks the branch. A false condition is not a failure.
            branch = bool(result)
            return StepResult(
                passed=True,
                branch=branch,
                message=f"Condition evaluated to: {result}",
                data={'condition': condition, 'result': _json_safe(result), 'branch': 'true' if branch else 'false'},
            )
        except Exception as e:
            logger.exception(f"Conditional step failed: {e}")
            return _rule_step_error(e)


def _resolved_variable(name: str, context: StepContext) -> Optional[str]:
    """The value of one template variable (``substitute_template``), None when unresolved."""
    # The {{ }} form is substituted last, so a value is not substituted again
    placeholder = '{{' + name + '}}'
    resolved = substitute_template(placeholder, context)
    return None if resolved == placeholder else resolved


def _coded_step_failure(code: str, message: str, **params: Any) -> StepResult:
    """A failed step with ``error_code`` / ``error_params`` in its data (the UI's text)."""
    return StepResult(
        passed=False, error=message, data={'error_code': code, 'error_params': params},
    )


class ScriptStepHandler(StepHandler):
    """Handler for script execution steps: SQL only.

    Python steps are refused (``script_python_disabled``): ``exec()`` in the app's
    process can't be sandboxed (a restricted ``__builtins__`` is escaped through
    attribute access), so a stored one fails instead of running. A step without a
    ``language`` was a Python step (the old default).
    """

    def execute(self, context: StepContext) -> StepResult:
        from src.common.workflow_step_config import (
            SCRIPT_PYTHON_DISABLED,
            script_language_of,
        )

        language = script_language_of(self._config)
        code = self._config.get('code', '')

        if not code:
            return StepResult(passed=False, error="No code configured")

        try:
            if language == 'python':
                return _coded_step_failure(
                    SCRIPT_PYTHON_DISABLED,
                    "Python script steps are disabled: rewrite the step in SQL or remove it",
                )
            elif language == 'sql':
                result = self._execute_sql(code, context)
            else:
                return StepResult(passed=False, error=f"Unsupported language: {language}")
            
            return result
        except Exception as e:
            logger.exception(f"Script step failed: {e}")
            return StepResult(passed=False, error=str(e))

    def _execute_sql(self, code: str, context: StepContext) -> StepResult:
        """Execute SQL via Databricks statement_execution API."""
        from src.common.workflow_sql_params import (
            bind_sql_placeholders,
            check_sql_placeholders,
        )

        # A step stored before the placeholder rules: refused before it runs
        issues = check_sql_placeholders(code)
        if issues:
            return _coded_step_failure(
                issues[0]['code'], issues[0]['message'], **issues[0]['params'],
            )
        try:
            # Resolve SQL warehouse ID from settings (before building a workspace client)
            from src.db_models.app_settings import AppSettingDb as SettingDb
            wh_row = self._db.query(SettingDb).filter(SettingDb.key == "sql_warehouse_id").first()
            if not wh_row or not wh_row.value:
                return StepResult(passed=False, error="No SQL warehouse configured in Settings")
            warehouse_id = wh_row.value.strip().strip('"')

            from src.common.workspace_client import get_workspace_client
            ws = get_workspace_client()

            # Values are bound as named parameters, never pasted into the SQL text
            from databricks.sdk.service.sql import StatementParameterListItem
            resolved_sql, bound = bind_sql_placeholders(
                code, lambda name: _resolved_variable(name, context),
            )
            parameters = [
                StatementParameterListItem(name=name, value=value) for name, value in bound
            ]

            resp = ws.statement_execution.execute_statement(
                statement=resolved_sql,
                warehouse_id=warehouse_id,
                parameters=parameters or None,
                wait_timeout="50s",
            )

            status_state = resp.status.state.value if resp.status else "UNKNOWN"
            if status_state in ("SUCCEEDED",):
                row_count = resp.manifest.total_row_count if resp.manifest else 0
                return StepResult(
                    passed=True,
                    message=f"SQL executed successfully ({row_count} rows)",
                    data={
                        'sql': resolved_sql,
                        'row_count': row_count,
                        'state': status_state,
                    },
                )
            else:
                error_msg = ""
                if resp.status and resp.status.error:
                    error_msg = resp.status.error.message or str(resp.status.error)
                return StepResult(
                    passed=False,
                    error=f"SQL execution {status_state}: {error_msg}",
                    data={'sql': resolved_sql, 'state': status_state},
                )
        except Exception as e:
            logger.exception(f"SQL execution failed: {e}")
            return StepResult(passed=False, error=str(e))


class PassStepHandler(StepHandler):
    """Handler for terminal success steps."""

    def execute(self, context: StepContext) -> StepResult:
        return StepResult(passed=True, message="Workflow completed successfully")


class FailStepHandler(StepHandler):
    """Handler for terminal failure steps."""

    def execute(self, context: StepContext) -> StepResult:
        message = self._config.get('message', 'Workflow failed')
        return StepResult(passed=False, message=message)


class DeliveryStepHandler(StepHandler):
    """Handler for delivery steps - triggers change delivery via DeliveryService.
    
    Config options:
        change_type: Type of change (grant, revoke, tag_assign, etc.)
        modes: Optional list of delivery modes (direct, indirect, manual)
                If not specified, uses configured defaults
    """

    def execute(self, context: StepContext) -> StepResult:
        from src.controller.delivery_service import (
            get_delivery_service, 
            DeliveryPayload, 
            DeliveryChangeType,
            DeliveryMode,
        )
        
        change_type_str = self._config.get('change_type', 'grant')
        modes_str = self._config.get('modes', [])  # Empty = use defaults
        
        try:
            # Parse change type
            try:
                change_type = DeliveryChangeType(change_type_str)
            except ValueError:
                change_type = DeliveryChangeType.GRANT  # Default
            
            # Parse modes if specified
            modes = None
            if modes_str:
                modes = []
                for m in modes_str:
                    try:
                        modes.append(DeliveryMode(m))
                    except ValueError:
                        logger.warning(f"Unknown delivery mode: {m}")
            
            # Build payload from context
            payload = DeliveryPayload(
                change_type=change_type,
                entity_type=context.entity_type,
                entity_id=context.entity_id,
                data={
                    'entity': context.entity,
                    **self._config.get('data', {}),
                },
                user=context.user_email,
            )
            
            # Get delivery service and execute
            try:
                delivery_service = get_delivery_service()
            except RuntimeError:
                return StepResult(
                    passed=False,
                    error="Delivery service not initialized"
                )
            
            results = delivery_service.deliver(payload, modes=modes)
            
            if results.all_success:
                return StepResult(
                    passed=True,
                    message=f"Delivered via {len(results.results)} mode(s)",
                    data=results.to_dict()
                )
            elif results.any_success:
                return StepResult(
                    passed=True,
                    message=f"Partially delivered ({len([r for r in results.results if r.success])}/{len(results.results)} modes succeeded)",
                    data=results.to_dict()
                )
            else:
                return StepResult(
                    passed=False,
                    error="; ".join(results.errors) if results.errors else "All delivery modes failed",
                    data=results.to_dict()
                )
                
        except Exception as e:
            logger.exception(f"Delivery step failed: {e}")
            return StepResult(passed=False, error=str(e))


class PolicyCheckStepHandler(StepHandler):
    """Handler for policy check steps - evaluates existing compliance policy by UUID.

    As a compliance run does, the policy's MATCH and WHERE select the
    entities it applies to: a policy that doesn't select the step's entity
    passes it with ``not_applicable`` and ``reason`` (``match_type`` /
    ``where``) in the result data. Unlike a run, a WHERE that can't be
    evaluated fails the step (``rule_where_evaluation_failed``).
    """

    def execute(self, context: StepContext) -> StepResult:
        from src.db_models.compliance import CompliancePolicyDb
        from src.common.compliance_dsl import evaluate_rule_on_object
        from src.common.workflow_step_config import policy_id_of

        # Read as activation reads it (policy_reference_errors), so both agree
        policy_id = policy_id_of(self._config)
        if not policy_id:
            return StepResult(passed=False, error="No policy_id configured")
        
        try:
            # Look up policy by UUID
            policy = self._db.get(CompliancePolicyDb, policy_id)
            if not policy:
                return StepResult(
                    passed=False, 
                    error=f"Policy not found: {policy_id}",
                    data={'policy_id': policy_id}
                )
            
            # Skip inactive policies (treated as pass)
            if not policy.is_active:
                return StepResult(
                    passed=True, 
                    message=f"Policy '{policy.name}' is inactive, skipped",
                    data={'policy_id': policy_id, 'policy_name': policy.name, 'skipped': True}
                )
            
            parsed = self._parsed_rule(policy)
            if not self._match_selects(parsed, context):
                return self._not_applicable(policy, context, 'match_type')
            rule_object = _policy_rule_object(self._db, context)
            # The same object as ASSERT: for before_update, the entity after the update
            if not self._where_selects(parsed, policy, context, rule_object):
                return self._not_applicable(policy, context, 'where')

            # Evaluate the policy's rule against the entity
            passed, technical_message = evaluate_rule_on_object(policy.rule, rule_object)
            
            # Combine human-readable failure message with technical details
            if passed:
                message = technical_message
            else:
                # Show human-readable message first, then technical details
                if policy.failure_message:
                    message = f"{policy.failure_message}\n\nTechnical: {technical_message}"
                else:
                    message = technical_message
            
            return StepResult(
                passed=passed,
                message=message,
                data={
                    'policy_id': policy_id, 
                    'policy_name': policy.name, 
                    'rule': policy.rule,
                    'severity': policy.severity,
                    'failure_message': policy.failure_message,
                    'technical_message': technical_message,
                }
            )
        except Exception as e:
            logger.exception(f"Policy check step failed: {e}")
            return _rule_step_error(e, {'policy_id': policy_id})

    # MATCH and WHERE select the entities a compliance run checks; a policy
    # doesn't apply to an entity they don't select. A rule without MATCH
    # applies to any entity, and so does MATCH (obj:Object).

    @staticmethod
    def _parsed_rule(policy) -> Optional[Dict[str, Any]]:
        """The parsed rule, or None if it doesn't parse (ASSERT then fails it, as before)."""
        from src.common.compliance_dsl import parse_rule

        try:
            return parse_rule(policy.rule, source=f"policy {policy.id}")
        except ValueError:
            return None

    @staticmethod
    def _match_selects(parsed: Optional[Dict[str, Any]], context: StepContext) -> bool:
        # Both sides resolve as a compliance run does: any case and underscores, and
        # both names of a type (MATCH (p:DataProduct), (r:data_asset_review) or (r:review))
        from src.common.compliance_entities import normalize_match_type

        match_type = normalize_match_type((parsed or {}).get('match_type') or '')
        entity_type = normalize_match_type(context.entity_type or '')
        return match_type in ('', 'object', entity_type)

    @staticmethod
    def _where_selects(
        parsed: Optional[Dict[str, Any]], policy, context: StepContext,
        obj: Dict[str, Any],
    ) -> bool:
        """Whether WHERE selects the entity.

        One it can't evaluate raises ``RuleWhereEvaluationError`` (the step
        fails): a run only leaves such an entity unchecked, but here "not
        applicable" would let the workflow follow ``on_pass``.
        """
        from src.common.compliance_dsl import Evaluator

        where = (parsed or {}).get('where_clause')
        if where is None:
            return True
        try:
            return bool(Evaluator(obj).evaluate(where))
        except Exception as e:
            # The cause stays in the server log (execute logs it with the chain)
            raise RuleWhereEvaluationError(
                policy.name, context.entity_type, context.entity_id,
            ) from e

    @staticmethod
    def _not_applicable(policy, context: StepContext, reason: str) -> StepResult:
        return StepResult(
            passed=True,
            message=f"Policy '{policy.name}' does not apply to this {context.entity_type}",
            data={
                'policy_id': policy.id,
                'policy_name': policy.name,
                'not_applicable': True,
                'reason': reason,
            },
        )


class CreateAssetReviewStepHandler(StepHandler):
    """Handler for creating data asset review requests.
    
    This step creates a formal DataAssetReview record for tracking purposes,
    useful when workflows need to integrate with the data asset review system.
    
    Config options:
        reviewer_role: Who reviews (default: 'DataSteward'): any approver
            spec ``_resolve_role_to_users`` accepts (e.g. 'DomainOwner', an
            email), or a role name / UUID whose group members are looked up.
            A ``reviewer_email`` in the request wins.
        review_type: Type of review (default: 'standard')  
        notes: Additional notes for the review
        use_entity_as_asset: If true, uses the trigger entity as the asset to review
    """

    def execute(self, context: StepContext) -> StepResult:
        # Imports moved to where they're used below
        
        reviewer_role = self._config.get('reviewer_role', 'DataSteward')
        review_type = self._config.get('review_type', 'standard')
        notes = self._config.get('notes', '')
        use_entity_as_asset = self._config.get('use_entity_as_asset', True)
        
        try:
            # Get requester from trigger context (TriggerContext is a Pydantic model, not a dict)
            tc = context.trigger_context
            requester_email = tc.user_email if tc else None
            if not requester_email:
                # No user fired the trigger (a scheduled run, or any other trigger
                # without a user): a review needs a requester, and a made-up
                # identity must not end up in the review record.
                return StepResult(
                    passed=False,
                    error="A run no user started has no requester to create an asset review for",
                )
            
            reviewer_email = self._resolve_reviewer(reviewer_role, context, requester_email)
            if not reviewer_email:
                # Nobody but the requester: they must not review their own request.
                # No asset review is created; the approval step that follows decides.
                logger.warning(
                    "No reviewer other than the requester found for role %s; "
                    "no asset review created", reviewer_role,
                )
                return StepResult(
                    passed=True,
                    message=(
                        f"No reviewer other than the requester found for {reviewer_role}; "
                        "no asset review created"
                    ),
                    data={'review_id': None, 'reviewer_email': None},
                )
            
            # Determine asset FQN
            asset_fqns = []
            title = None
            if use_entity_as_asset:
                # Try to get FQN from entity (TriggerContext attributes)
                entity_type = tc.entity_type if tc else ''
                entity_id = tc.entity_id if tc else ''
                entity_name = tc.entity_name if tc else ''
                
                # Debug logging
                logger.info(f"CreateAssetReview: entity_type={entity_type}, entity_id={entity_id}, entity_name={entity_name}")
                logger.info(f"CreateAssetReview: context.entity={context.entity}")
                logger.info(f"CreateAssetReview: tc.entity_data={tc.entity_data if tc else None}")
                
                # Build FQN based on entity - check both context.entity and trigger context entity_data
                entity_data = tc.entity_data if tc and tc.entity_data else {}
                
                if entity_type in ['asset', 'table', 'view']:
                    # For assets/tables/views, try to get fqn from entity data
                    fqn = (context.entity.get('fqn') or context.entity.get('table_fqn') or 
                           entity_data.get('fqn') or entity_data.get('table_fqn') or 
                           entity_name or entity_id)
                    if fqn:
                        asset_fqns.append(fqn)
                elif entity_type in ('data_contract', 'data_product'):
                    # App entities are reviewed by id (names change and aren't unique)
                    prefix = 'contract' if entity_type == 'data_contract' else 'product'
                    if entity_id:
                        asset_fqns.append(f"{prefix}:{entity_id}")
                        title = f"Review of {entity_name or entity_id}"[:200]
                else:
                    # Generic fallback
                    fqn = entity_name or entity_id
                    if fqn:
                        asset_fqns.append(f"{entity_type}:{fqn}")
            
            if not asset_fqns:
                return StepResult(
                    passed=False,
                    error="Could not determine asset FQN for review. Ensure entity has a name or fqn."
                )
            
            # Construct notes with review type
            full_notes = f"[{review_type}] {notes}".strip() if notes else f"[{review_type}] Created by workflow"
            
            # Create the review request using repository with proper API models
            from src.repositories.data_asset_reviews_repository import data_asset_review_repo
            from src.models.data_asset_reviews import (
                DataAssetReviewRequest, ReviewedAsset, 
                ReviewRequestStatus, ReviewedAssetStatus, AssetType, app_entity_asset_type,
            )
            from uuid import uuid4
            
            review_id = str(uuid4())
            
            # Build assets list
            assets_to_review = []
            for fqn in asset_fqns:
                # Contracts and products by their prefix; datasets and UC assets are tables
                asset_type = app_entity_asset_type(fqn) or AssetType.TABLE
                
                assets_to_review.append(ReviewedAsset(
                    id=str(uuid4()),
                    asset_fqn=fqn,
                    asset_type=asset_type,
                    status=ReviewedAssetStatus.PENDING,
                    updated_at=utc_now(),
                ))
            
            # Create full request model
            now = utc_now()
            full_request = DataAssetReviewRequest(
                id=review_id,
                requester_email=requester_email,
                reviewer_email=reviewer_email,
                title=title,
                status=ReviewRequestStatus.QUEUED,
                notes=full_notes,
                created_at=now,
                updated_at=now,
                assets=assets_to_review,
            )
            
            # Use repository to create
            review = data_asset_review_repo.create_with_assets(db=self._db, obj_in=full_request)
            
            logger.info(f"Created asset review {review.id} for {asset_fqns} by {reviewer_email}")

            # Make the review findable in search, as reviews created through the manager are
            from src.common.app_state import get_app_state_manager
            from src.controller.data_asset_reviews_manager import index_stored_review
            index_stored_review(review, get_app_state_manager('search_manager'))
            
            return StepResult(
                passed=True,
                message=f"Asset review created: {review.id}",
                data={
                    'review_id': review.id,
                    'reviewer_email': reviewer_email,
                    'asset_fqns': asset_fqns,
                    'review_type': review_type,
                }
            )
            
        except Exception as e:
            logger.exception(f"Failed to create asset review: {e}")
            return StepResult(passed=False, error=str(e))
    
    def _resolve_reviewer(
        self, reviewer_role: str, context: StepContext, requester_email: Optional[str],
    ) -> Optional[str]:
        """The reviewer's email: the one named in the request, else the first
        person ``reviewer_role`` resolves to other than the requester (as the
        approval steps resolve it), else a member of the groups of the role it
        resolves to (or of ``reviewer_role`` itself), else an admin."""
        tc = context.trigger_context
        # No requester (a run no user started): nobody is left out
        requester = (requester_email or '').lower()
        requested = (tc.entity_data or {}).get('reviewer_email') if tc else None
        if requested and requested.lower() != requester:
            return requested
        if requested:
            logger.warning("Ignoring reviewer_email: the requester can't review their own request")
        roles = []
        for recipient, role_id in _resolve_role_to_users(self._db, reviewer_role, context):
            if role_id is not None:
                roles.append(recipient)
            elif '@' in recipient and recipient.lower() != requester:
                return recipient
        # A role (e.g. Data Stewards when a domain has no owner): one of its members,
        # and the admins last, as for owner approvals (``_owner_approvers``)
        roles = roles or [reviewer_role]
        if not any(r.lower().replace(' ', '').replace('_', '') == 'admin' for r in roles):
            roles.append('Admin')
        for role_name in roles:
            reviewer = self._resolve_reviewer_from_role(role_name, exclude=requester_email)
            if reviewer:
                return reviewer
        return None

    def _resolve_reviewer_from_role(
        self, role_identifier: str, exclude: Optional[str] = None,
    ) -> Optional[str]:
        """Resolve a reviewer email from a role name or UUID.
        
        Returns the email of the first user in the role's assigned groups
        other than ``exclude`` (the requester), or None if no users are found.
        """
        from src.db_models.settings import AppRoleDb
        from uuid import UUID
        
        try:
            # Try to find role by UUID first, then by name
            role = None
            try:
                # Check if it's a valid UUID
                UUID(role_identifier)
                role = self._db.query(AppRoleDb).filter(AppRoleDb.id == role_identifier).first()
            except ValueError:
                # Not a UUID, try by name (flexible matching)
                role = self._db.query(AppRoleDb).filter(AppRoleDb.name == role_identifier).first()
                if not role:
                    # Try normalized matching
                    normalized = role_identifier.lower().replace(' ', '').replace('_', '')
                    all_roles = self._db.query(AppRoleDb).all()
                    for r in all_roles:
                        r_normalized = r.name.lower().replace(' ', '').replace('_', '')
                        if r_normalized == normalized:
                            role = r
                            break
            
            if not role:
                logger.warning(f"Role not found: {role_identifier}")
                return None
            
            # Both columns hold JSON lists of strings: iterating the raw text would
            # look up one group per character and never find a member
            def _names(raw: Any, column: str) -> List[str]:
                if isinstance(raw, str):
                    try:
                        raw = json.loads(raw or '[]')
                    except (TypeError, ValueError):
                        logger.warning(f"Role {role.name}: {column} is not a JSON list; ignored")
                        return []
                if raw is None:
                    return []
                if isinstance(raw, str):
                    raw = [raw]  # a single name stored as a JSON string
                if not isinstance(raw, (list, tuple)):
                    logger.warning(f"Role {role.name}: {column} is not a list; ignored")
                    return []
                return [str(n).strip() for n in raw if n and str(n).strip()]

            excluded = (exclude or '').strip().lower()
            # A user assigned to the role directly is a member too
            direct_users = _names(getattr(role, 'assigned_users', None), 'assigned_users')
            for email in direct_users:
                if '@' in email and email.lower() != excluded:
                    return email

            group_names = _names(role.assigned_groups, 'assigned_groups')
            if not group_names:
                if any(email.lower() == excluded for email in direct_users):
                    logger.warning(f"Role {role.name} has no member other than the requester")
                elif direct_users:
                    logger.warning(f"Role {role.name} has no assigned user with an email address")
                else:
                    logger.warning(f"Role {role.name} has no assigned groups")
                return None
            
            # Get first user from first assigned group
            try:
                from src.common.workspace_client import get_workspace_client
                ws = get_workspace_client()
                
                for group_name in group_names:
                    # List group members
                    members = list(ws.groups.list(filter=f'displayName eq "{group_name}"'))
                    if members:
                        group = members[0]
                        if hasattr(group, 'members') and group.members:
                            for member in group.members:
                                if hasattr(member, 'value'):
                                    # Get user by ID
                                    try:
                                        user = ws.users.get(member.value)
                                        if (
                                            user and user.user_name
                                            and user.user_name.strip().lower() != excluded
                                        ):
                                            return user.user_name
                                    except Exception:
                                        continue
                
            except Exception as e:
                logger.warning(f"Failed to resolve users from groups: {e}")
            
            # Fallback: return None if we couldn't resolve
            return None
            
        except Exception as e:
            logger.exception(f"Failed to resolve reviewer from role: {e}")
            return None



def resolve_reviewer_email(
    db: Session, reviewer_role: str, requester_email: str,
    *, entity_type: str = '', entity_id: str = '',
) -> Optional[str]:
    """The reviewer a ``create_asset_review`` step would assign for ``reviewer_role``:
    someone other than ``requester_email``, else None. ``entity_type`` / ``entity_id``
    name the entity the review is for (its domain, for the 'DomainOwner' token)."""
    # The requester named in a trigger context, as in a workflow run: the owner and
    # role lookups leave them out without falling back to the acting user
    trigger_context = TriggerContext(
        entity_type=entity_type or 'unknown', entity_id=entity_id or '',
        trigger_type=TriggerType.ON_REQUEST_REVIEW, user_email=requester_email,
    )
    context = StepContext(
        entity={}, entity_type=entity_type, entity_id=entity_id, entity_name=None,
        user_email=requester_email, trigger_context=trigger_context, execution_id='',
        workflow_id='', workflow_name='', step_results={},
    )
    return CreateAssetReviewStepHandler(db, {})._resolve_reviewer(reviewer_role, context, requester_email)

class WebhookStepHandler(StepHandler):
    """Handler for webhook steps - calls external HTTP endpoints.
    
    Supports two modes:
    1. UC Connection mode: Uses Unity Catalog HTTP Connection via SDK
    2. Inline mode: Direct HTTP calls using httpx
    """

    def execute(self, context: StepContext) -> StepResult:
        import re
        
        connection_name = self._config.get('connection_name')
        url = self._config.get('url')
        method = self._config.get('method', 'POST').upper()
        path = self._config.get('path', '')
        headers = self._config.get('headers', {}) or {}
        body_template = self._config.get('body_template')
        timeout_seconds = self._config.get('timeout_seconds', 30)
        success_codes = self._config.get('success_codes')
        retry_count = self._config.get('retry_count', 0)

        # Caller-supplied extras forwarded into the UC HTTPConnection call
        # (issue #401). All support the same template substitution as
        # body_template / headers; absent or empty fields are no-ops, so
        # legacy configs are unaffected.
        additional_headers = self._config.get('additional_headers', {}) or {}
        additional_query_params = self._config.get('additional_query_params', {}) or {}
        path_suffix = self._config.get('path_suffix')

        # Validate configuration
        if not connection_name and not url:
            return StepResult(
                passed=False,
                error="Webhook requires either 'connection_name' (UC Connection) or 'url' (inline mode)"
            )

        # Substitute template variables in body
        body = None
        if body_template:
            body = self._substitute_template(body_template, context)

        # Substitute template variables in headers
        resolved_headers = {}
        for key, value in headers.items():
            resolved_headers[key] = self._substitute_template(value, context)

        # Merge additional_headers (caller-supplied extras win on key collision).
        for key, value in additional_headers.items():
            resolved_headers[key] = self._substitute_template(value, context)

        # Resolve additional_query_params (values, not keys, are templated).
        resolved_query_params: Dict[str, str] = {}
        for key, value in additional_query_params.items():
            resolved_query_params[key] = self._substitute_template(value, context)

        # Resolve path_suffix and merge with the configured path.
        resolved_path_suffix = (
            self._substitute_template(path_suffix, context) if path_suffix else ''
        )
        effective_path = self._compose_path(
            base_path=path or '',
            suffix=resolved_path_suffix,
            query_params=resolved_query_params,
        )

        try:
            if connection_name:
                # UC Connection mode
                result = self._execute_via_uc_connection(
                    connection_name=connection_name,
                    method=method,
                    path=effective_path,
                    headers=resolved_headers,
                    body=body,
                    timeout_seconds=timeout_seconds,
                    success_codes=success_codes,
                    retry_count=retry_count,
                )
            else:
                # Inline mode — append path_suffix and query params to the URL.
                effective_url = self._compose_url(
                    base_url=url,
                    suffix=resolved_path_suffix,
                    query_params=resolved_query_params,
                )
                result = self._execute_direct(
                    url=effective_url,
                    method=method,
                    headers=resolved_headers,
                    body=body,
                    timeout_seconds=timeout_seconds,
                    success_codes=success_codes,
                    retry_count=retry_count,
                )

            return result

        except Exception as e:
            logger.exception(f"Webhook step failed: {e}")
            return StepResult(passed=False, error=str(e))

    @staticmethod
    def _compose_path(base_path: str, suffix: str, query_params: Dict[str, str]) -> str:
        """Combine `base_path`, optional `suffix`, and optional `query_params` into
        a single path string for the UC HTTPConnection call.

        - If both `base_path` and `suffix` are empty, returns '/' (existing behavior).
        - Avoids duplicated slashes at the join.
        - Query string is appended last, URL-encoded.
        """
        from urllib.parse import urlencode

        # Strip surrounding whitespace to forgive UI input.
        base = (base_path or '').strip()
        suf = (suffix or '').strip()

        if base and suf:
            # Ensure exactly one slash between base and suffix.
            if base.endswith('/') and suf.startswith('/'):
                combined = base + suf[1:]
            elif not base.endswith('/') and not suf.startswith('/'):
                combined = base + '/' + suf
            else:
                combined = base + suf
        else:
            combined = base or suf

        if not combined:
            combined = '/'

        if query_params:
            sep = '&' if '?' in combined else '?'
            combined = f"{combined}{sep}{urlencode(query_params, doseq=True)}"

        return combined

    @staticmethod
    def _compose_url(base_url: str, suffix: str, query_params: Dict[str, str]) -> str:
        """Combine `base_url` with optional path `suffix` and `query_params`.

        Inline-mode counterpart to ``_compose_path``. The suffix is inserted into
        the URL's path component (before any existing query string) with single
        normalizing slashes, then ``query_params`` are appended last.
        """
        from urllib.parse import urlencode, urlsplit, urlunsplit

        url = base_url
        suf = (suffix or '').strip()
        if suf:
            parts = urlsplit(url)
            base_path = parts.path or ''
            if base_path and suf:
                if base_path.endswith('/') and suf.startswith('/'):
                    combined = base_path + suf[1:]
                elif not base_path.endswith('/') and not suf.startswith('/'):
                    combined = base_path + '/' + suf
                else:
                    combined = base_path + suf
            else:
                combined = base_path or suf
            url = urlunsplit((parts.scheme, parts.netloc, combined, parts.query, parts.fragment))
        if query_params:
            sep = '&' if '?' in url else '?'
            url = f"{url}{sep}{urlencode(query_params, doseq=True)}"
        return url

    def _substitute_template(self, template: str, context: StepContext) -> str:
        """Delegate to module-level substitute_template."""
        return substitute_template(template, context)

    def _execute_via_uc_connection(
        self,
        connection_name: str,
        method: str,
        path: str,
        headers: Dict[str, str],
        body: Optional[str],
        timeout_seconds: int,
        success_codes: Optional[List[int]],
        retry_count: int,
    ) -> StepResult:
        """Execute HTTP request via Unity Catalog Connection."""
        from src.common.workspace_client import get_workspace_client
        from databricks.sdk.service.serving import ExternalFunctionRequestHttpMethod
        
        try:
            ws = get_workspace_client()
            
            # Map method string to enum
            method_map = {
                'GET': ExternalFunctionRequestHttpMethod.GET,
                'POST': ExternalFunctionRequestHttpMethod.POST,
                'PUT': ExternalFunctionRequestHttpMethod.PUT,
                'PATCH': ExternalFunctionRequestHttpMethod.PATCH,
                'DELETE': ExternalFunctionRequestHttpMethod.DELETE,
            }
            http_method = method_map.get(method, ExternalFunctionRequestHttpMethod.POST)
            
            # Parse body as JSON if provided
            json_body = None
            if body:
                try:
                    import json
                    json_body = json.loads(body)
                except json.JSONDecodeError:
                    # If not valid JSON, treat as raw string
                    logger.warning(f"Body is not valid JSON, sending as-is")
                    json_body = {"data": body}
            
            # Execute with retry
            last_error = None
            for attempt in range(retry_count + 1):
                try:
                    response = ws.serving_endpoints.http_request(
                        conn=connection_name,
                        method=http_method,
                        path=path or '/',
                        headers=headers if headers else None,
                        json=json_body,
                    )
                    
                    # Check success based on status code
                    status_code = getattr(response, 'status_code', 200)
                    if self._is_success(status_code, success_codes):
                        return StepResult(
                            passed=True,
                            message=f"Webhook succeeded via UC Connection '{connection_name}'",
                            data={
                                'connection_name': connection_name,
                                'method': method,
                                'path': path,
                                'status_code': status_code,
                                'response': str(response)[:500],  # Truncate for safety
                            }
                        )
                    else:
                        last_error = f"HTTP {status_code}"
                        
                except Exception as e:
                    last_error = str(e)
                    if attempt < retry_count:
                        logger.warning(f"Webhook attempt {attempt + 1} failed: {e}, retrying...")
                        continue
            
            return StepResult(
                passed=False,
                error=f"Webhook failed after {retry_count + 1} attempt(s): {last_error}",
                data={'connection_name': connection_name, 'method': method, 'path': path}
            )
            
        except ImportError as e:
            logger.warning(f"UC Connection HTTP not available: {e}")
            return StepResult(
                passed=False,
                error=f"UC Connection HTTP feature not available: {e}"
            )
        except Exception as e:
            logger.exception(f"UC Connection webhook failed: {e}")
            return StepResult(passed=False, error=str(e))

    def _execute_direct(
        self,
        url: str,
        method: str,
        headers: Dict[str, str],
        body: Optional[str],
        timeout_seconds: int,
        success_codes: Optional[List[int]],
        retry_count: int,
    ) -> StepResult:
        """Execute HTTP request directly using httpx."""
        try:
            import httpx
        except ImportError:
            # Fallback to urllib if httpx not available
            return self._execute_direct_urllib(
                url, method, headers, body, timeout_seconds, success_codes, retry_count
            )
        
        # Parse body as JSON if possible
        json_body = None
        content = None
        if body:
            try:
                import json
                json_body = json.loads(body)
            except json.JSONDecodeError:
                content = body
        
        last_error = None
        for attempt in range(retry_count + 1):
            try:
                with httpx.Client(timeout=timeout_seconds) as client:
                    response = client.request(
                        method=method,
                        url=url,
                        headers=headers if headers else None,
                        json=json_body,
                        content=content if not json_body else None,
                    )
                    
                    if self._is_success(response.status_code, success_codes):
                        return StepResult(
                            passed=True,
                            message=f"Webhook succeeded: {method} {url}",
                            data={
                                'url': url,
                                'method': method,
                                'status_code': response.status_code,
                                'response': response.text[:500],  # Truncate for safety
                            }
                        )
                    else:
                        last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                        
            except Exception as e:
                last_error = str(e)
                if attempt < retry_count:
                    logger.warning(f"Webhook attempt {attempt + 1} failed: {e}, retrying...")
                    continue
        
        return StepResult(
            passed=False,
            error=f"Webhook failed after {retry_count + 1} attempt(s): {last_error}",
            data={'url': url, 'method': method}
        )

    def _execute_direct_urllib(
        self,
        url: str,
        method: str,
        headers: Dict[str, str],
        body: Optional[str],
        timeout_seconds: int,
        success_codes: Optional[List[int]],
        retry_count: int,
    ) -> StepResult:
        """Fallback HTTP execution using urllib (no external deps)."""
        import urllib.request
        import urllib.error
        
        last_error = None
        for attempt in range(retry_count + 1):
            try:
                req = urllib.request.Request(
                    url,
                    data=body.encode('utf-8') if body else None,
                    headers=headers or {},
                    method=method,
                )
                
                with urllib.request.urlopen(req, timeout=timeout_seconds) as response:
                    status_code = response.getcode()
                    response_body = response.read().decode('utf-8')[:500]
                    
                    if self._is_success(status_code, success_codes):
                        return StepResult(
                            passed=True,
                            message=f"Webhook succeeded: {method} {url}",
                            data={
                                'url': url,
                                'method': method,
                                'status_code': status_code,
                                'response': response_body,
                            }
                        )
                    else:
                        last_error = f"HTTP {status_code}"
                        
            except urllib.error.HTTPError as e:
                if self._is_success(e.code, success_codes):
                    return StepResult(
                        passed=True,
                        message=f"Webhook succeeded: {method} {url}",
                        data={'url': url, 'method': method, 'status_code': e.code}
                    )
                last_error = f"HTTP {e.code}: {e.reason}"
            except Exception as e:
                last_error = str(e)
                if attempt < retry_count:
                    logger.warning(f"Webhook attempt {attempt + 1} failed: {e}, retrying...")
                    continue
        
        return StepResult(
            passed=False,
            error=f"Webhook failed after {retry_count + 1} attempt(s): {last_error}",
            data={'url': url, 'method': method}
        )

    def _is_success(self, status_code: int, success_codes: Optional[List[int]]) -> bool:
        """Check if status code indicates success."""
        if success_codes:
            return status_code in success_codes
        # Default: 2xx is success
        return 200 <= status_code < 300


class EntityActionStepHandler(StepHandler):
    """Performs lifecycle actions (certify, publish, etc.) on the trigger entity.

    Config:
        action: certify | decertify | publish | unpublish | set_publication_scope
        level_source: from_request | fixed | from_approval  (certify only)
        fixed_level: int  (when level_source == fixed)
        scope_source: from_request | fixed | from_approval  (publish only)
        fixed_scope: str  (when scope_source == fixed)
    """

    # Same rules as the set-publication-scope routes.
    PUBLISHABLE_STATUSES = {
        'data_product': {'active'},
        'data_contract': {'approved', 'active'},
    }

    def execute(self, context: StepContext) -> StepResult:
        from datetime import datetime, timezone

        action = self._config.get('action')
        if not action:
            return StepResult(passed=False, error="No action configured for entity_action step")
        entity_type = context.entity_type
        entity_id = context.entity_id

        # Concepts are NOT repo rows: they are RDF triples keyed by IRI, mutated
        # via the SemanticModelsManager singleton (holds the in-memory graph).
        # Route concept actions here BEFORE the repo-based _get_db_entity path,
        # since concepts have no repo row. entity_id IS the concept IRI.
        if entity_type == 'ontology_concept':
            return self._handle_concept_action(action, entity_id, context)

        try:
            if action in ('certify', 'decertify'):
                return self._handle_certification(action, entity_type, entity_id, context)
            elif action in ('publish', 'set_publication_scope'):
                return self._handle_publication(entity_type, entity_id, context)
            elif action == 'unpublish':
                return self._handle_unpublish(entity_type, entity_id, context)
            else:
                return StepResult(passed=False, error=f"Unknown entity_action: {action}")
        except Exception as e:
            logger.exception(f"entity_action step failed: {e}")
            return StepResult(passed=False, error=str(e))

    def _resolve_level(self, context: StepContext) -> Optional[int]:
        source = self._config.get('level_source', 'from_request')
        if source == 'fixed':
            return self._config.get('fixed_level')
        elif source == 'from_approval':
            for step_data in reversed(list(context.step_results.values())):
                if isinstance(step_data, dict) and 'certification_level' in step_data:
                    return step_data['certification_level']
            return None
        else:  # from_request
            entity = context.entity or {}
            return entity.get('requested_certification_level') or entity.get('certification_level')

    def _resolve_scope(self, context: StepContext) -> str:
        source = self._config.get('scope_source', 'from_request')
        if source == 'fixed':
            return self._config.get('fixed_scope', 'organization')
        elif source == 'from_approval':
            for step_data in reversed(list(context.step_results.values())):
                if isinstance(step_data, dict) and 'publication_scope' in step_data:
                    return step_data['publication_scope']
            return 'organization'
        else:  # from_request
            entity = context.entity or {}
            return entity.get('requested_scope') or entity.get('publication_scope') or 'organization'

    def _get_db_entity(self, entity_type: str, entity_id: str):
        if entity_type in ('data_product', 'DataProduct'):
            from src.repositories.data_products_repository import data_product_repo
            return data_product_repo.get(db=self._db, id=entity_id), 'data_product'
        elif entity_type in ('data_contract', 'DataContract'):
            from src.repositories.data_contracts_repository import data_contract_repo
            return data_contract_repo.get(db=self._db, id=entity_id), 'data_contract'
        elif entity_type in ('asset', 'Asset', 'dataset', 'Dataset'):
            from src.repositories.assets_repository import asset_repo
            return asset_repo.get(db=self._db, id=entity_id), 'asset'
        return None, entity_type

    def _handle_concept_action(self, action: str, entity_id: str, context: StepContext) -> StepResult:
        """Act on a SKOS concept. Concepts route through the SemanticModelsManager
        SINGLETON (which owns the in-memory RDF graph), NOT a repository row;
        entity_id IS the concept IRI."""
        from src.common.app_state import get_app_state_manager

        smm = get_app_state_manager('semantic_models_manager')
        if smm is None:
            return StepResult(passed=False, error="SemanticModelsManager unavailable")

        entity = context.entity or {}

        if action == 'publish_version':
            try:
                changes = entity.get('changes') or entity.get('proposed') or None
                result = smm.publish_concept_version(
                    concept_iri=entity_id,
                    changes=changes,
                    published_by=context.user_email,
                    bypass_editable_gate=True,
                )
                new_version = result.get('new_version') if isinstance(result, dict) else None
                return StepResult(passed=True, data={'new_version': new_version})
            except Exception as e:
                return StepResult(passed=False, error=str(e))
        elif action == 'deprecate':
            try:
                smm.deprecate_concept(
                    concept_iri=entity_id,
                    deprecated_by=context.user_email,
                    replaced_by=entity.get('replaced_by') or None,
                    bypass_editable_gate=True,
                )
                return StepResult(passed=True)
            except Exception as e:
                return StepResult(passed=False, error=str(e))
        elif action == 'set_status':
            try:
                new_status = self._config.get('target_status') or entity.get('to_status')
                smm.update_concept_status(
                    concept_iri=entity_id,
                    new_status=new_status,
                    updated_by=context.user_email,
                )
                return StepResult(passed=True, data={'status': new_status})
            except Exception as e:
                return StepResult(passed=False, error=str(e))
        return StepResult(passed=False, error=f"Unknown concept entity_action: {action}")

    def _handle_certification(self, action: str, entity_type: str, entity_id: str, context: StepContext) -> StepResult:
        from datetime import datetime, timezone
        db_entity, resolved_type = self._get_db_entity(entity_type, entity_id)
        if not db_entity:
            return StepResult(passed=False, error=f"{entity_type} {entity_id} not found")

        if action == 'certify':
            level = self._resolve_level(context)
            if level is None:
                return StepResult(passed=False, error="Could not resolve certification level")
            db_entity.certification_level = level
            db_entity.certified_at = datetime.now(timezone.utc)
            db_entity.certified_by = context.user_email
            db_entity.certification_notes = (context.entity or {}).get('certification_notes') or \
                                            (context.entity or {}).get('message')
            self._db.add(db_entity)
            self._db.commit()
            logger.info(f"entity_action: certified {entity_type} {entity_id} at level {level}")
            return StepResult(passed=True, message=f"Certified at level {level}",
                              data={'certification_level': level})
        else:  # decertify
            db_entity.certification_level = None
            db_entity.inherited_certification_level = None
            db_entity.certified_at = None
            db_entity.certified_by = None
            db_entity.certification_notes = None
            if hasattr(db_entity, 'certification_expires_at'):
                db_entity.certification_expires_at = None
            self._db.add(db_entity)
            self._db.commit()
            logger.info(f"entity_action: decertified {entity_type} {entity_id}")
            return StepResult(passed=True, message="Certification removed")

    def _handle_publication(self, entity_type: str, entity_id: str, context: StepContext) -> StepResult:
        from datetime import datetime, timezone
        db_entity, resolved_type = self._get_db_entity(entity_type, entity_id)
        if not db_entity:
            return StepResult(passed=False, error=f"{entity_type} {entity_id} not found")

        scope = self._resolve_scope(context)
        # Approval can come days after the request: re-check the live status
        # with the same rules as the set-publication-scope routes.
        allowed = self.PUBLISHABLE_STATUSES.get(resolved_type)
        status = (getattr(db_entity, 'status', None) or '').lower()
        if scope != 'none' and allowed and status not in allowed:
            return StepResult(
                passed=False,
                error=f"Cannot publish {resolved_type} in status '{status}' "
                      f"(allowed: {', '.join(sorted(allowed))})",
            )
        if scope != 'none':
            # The publish gate of set_publication_scope / publish_product: mandatory
            # compliance fields must be set (no-op when no template is active)
            from src.common.api_errors import CodedValueError
            from src.controller.compliance_templates_manager import (
                compliance_templates_manager, raise_if_incomplete,
            )
            try:
                raise_if_incomplete(compliance_templates_manager.check_completeness(
                    self._db, entity_type=resolved_type, entity_id=entity_id,
                ))
            except CodedValueError as e:
                return _rule_step_error(e)
        if scope != 'none' and resolved_type == 'data_product':
            # The same rule as set_publication_scope: every output port needs an
            # approved / active contract (approval can come after the contract changed)
            from src.common.output_port_contracts import validate_output_port_contracts
            from src.common.api_errors import CodedValueError
            try:
                validate_output_port_contracts(db_entity, self._db)
            except CodedValueError as e:
                return _rule_step_error(e)
        was_published = (getattr(db_entity, 'publication_scope', None) or 'none').lower() != 'none'
        if scope != 'none' and not was_published:
            blocked = self._publish_gates_refusal(resolved_type, entity_id, db_entity, context)
            if blocked is not None:
                return blocked
        db_entity.publication_scope = scope
        if scope == 'none':
            # Unpublishing: clear the publication metadata, as unpublish does
            db_entity.published_at = None
            db_entity.published_by = None
        elif not was_published:
            # Only a real unpublished -> published change is stamped; a scope
            # change keeps who published it and when
            db_entity.published_at = datetime.now(timezone.utc)
            db_entity.published_by = context.user_email
        self._db.add(db_entity)
        self._db.commit()
        logger.info(f"entity_action: published {entity_type} {entity_id} with scope={scope}")
        failed_trigger = self._fire_publication_trigger(
            resolved_type, entity_id, db_entity, scope, was_published, context,
        )
        message = f"Published with scope {scope}"
        data = {'publication_scope': scope}
        if failed_trigger:
            # The publication stands; say in the step result that its workflows didn't run
            message += f"; the {failed_trigger} workflows did not run"
            data['trigger_failed'] = failed_trigger
        return StepResult(passed=True, message=message, data=data)

    def _publish_gates_refusal(
        self, entity_type: str, entity_id: str, db_entity: Any, context: StepContext,
    ) -> Optional[StepResult]:
        """A failed step when the ``before_publish`` gates (#996) refuse the publication.

        The same gates as every other publish path, so a Publication Request Review
        that is approved still waits for them: the step fails with their reasons
        (``publish_blocked``, e.g. a gate's approval still open), nothing is written.
        """
        from src.common.workflow_triggers import publish_gate_inputs, run_publish_gates
        from src.models.process_workflows import EntityType as WFEntityType

        if _trigger_type(context) == TriggerType.BEFORE_PUBLISH.value:
            # Saving such a gate is refused; this stops one stored before that rule
            return StepResult(
                passed=False,
                error="A before_publish gate can't publish: it would wait for its own run",
                data={'error_code': PUBLISH_GATE_STEP_NOT_ALLOWED, 'error_params': {}},
            )
        wf_type = {
            'data_product': WFEntityType.DATA_PRODUCT,
            'data_contract': WFEntityType.DATA_CONTRACT,
        }.get(entity_type)
        if wf_type is None:
            return None
        inputs = {**publish_gate_inputs(db_entity), 'entity_id': str(entity_id)}
        # For the requester (#996): after an approval, resume_workflow puts the
        # approver in ``context.user_email``; the trigger keeps who asked
        trigger = getattr(context, 'trigger_context', None)
        requester = getattr(trigger, 'user_email', None) or context.user_email
        try:
            run_publish_gates(self._db, entity_type=wf_type, user_email=requester, **inputs)
        except ValueError as e:
            return _rule_step_error(e)
        return None

    def _fire_publication_trigger(
        self, entity_type: str, entity_id: str, db_entity: Any, scope: str,
        was_published: bool, context: StepContext,
    ) -> Optional[str]:
        """Fire ``on_publish`` / ``on_unpublish`` when the publication changed.

        Same rule as the set-publication-scope routes: ``on_publish`` only when
        the entity wasn't published yet, ``on_unpublish`` only when it was.
        The publication is already committed, so a trigger error doesn't undo
        it; it is logged as an error because those workflows didn't run, and
        the failed trigger (``'on_publish'`` / ``'on_unpublish'``) is returned
        so the step result says so. Returns None otherwise.
        """
        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType as WFEntityType

        wf_type = {
            'data_product': WFEntityType.DATA_PRODUCT,
            'data_contract': WFEntityType.DATA_CONTRACT,
        }.get(entity_type)
        publishing = scope != 'none'
        if not wf_type or publishing == was_published:
            return None
        name = getattr(db_entity, 'name', None) or context.entity_name
        try:
            registry = get_trigger_registry(self._db)
            if publishing:
                registry.on_publish(
                    entity_type=wf_type,
                    entity_id=entity_id,
                    entity_name=name,
                    entity_data={
                        'name': name,
                        'status': getattr(db_entity, 'status', None),
                        'publication_scope': scope,
                        'published_by': context.user_email,
                    },
                    user_email=context.user_email,
                )
            else:
                registry.on_unpublish(
                    wf_type, entity_id, entity_name=name, user_email=context.user_email,
                )
        except Exception:
            trigger = 'on_publish' if publishing else 'on_unpublish'
            logger.exception(
                "Publication trigger failed for %s %s; its %s workflows did not run",
                entity_type, entity_id, trigger,
            )
            return trigger
        return None

    def _handle_unpublish(self, entity_type: str, entity_id: str, context: StepContext) -> StepResult:
        db_entity, resolved_type = self._get_db_entity(entity_type, entity_id)
        if not db_entity:
            return StepResult(passed=False, error=f"{entity_type} {entity_id} not found")

        was_published = (getattr(db_entity, 'publication_scope', None) or 'none').lower() != 'none'
        db_entity.publication_scope = 'none'
        db_entity.published_at = None
        db_entity.published_by = None
        self._db.add(db_entity)
        self._db.commit()
        logger.info(f"entity_action: unpublished {entity_type} {entity_id}")
        failed_trigger = self._fire_publication_trigger(
            resolved_type, entity_id, db_entity, 'none', was_published, context,
        )
        if failed_trigger:
            # The unpublish stands; say in the step result that its workflows didn't run
            return StepResult(
                passed=True,
                message=f"Unpublished; the {failed_trigger} workflows did not run",
                data={'trigger_failed': failed_trigger},
            )
        return StepResult(passed=True, message="Unpublished")


class GrantPermissionsStepHandler(StepHandler):
    """Handler for grant_permissions steps — grants UC permissions via the SP workspace client."""

    # Map Ontos entity types to Databricks SecurableType values
    _ENTITY_TYPE_TO_SECURABLE = {
        'table': 'TABLE',
        'view': 'TABLE',       # Views use TABLE securable type in UC
        'schema': 'SCHEMA',
        'catalog': 'CATALOG',
    }

    def execute(self, context: StepContext) -> StepResult:
        from src.models.process_workflows import GrantPermissionsStepConfig

        try:
            config = GrantPermissionsStepConfig(**self._config)
        except Exception as e:
            return StepResult(passed=False, error=f"Invalid grant_permissions config: {e}")

        permission_type = config.permission_type

        # --- Resolve target (securable object) ---
        target_full_name: Optional[str] = None
        securable_type_str: Optional[str] = None

        if config.target_source == 'from_entity':
            # Build full name from entity context.
            # For UC objects the fully-qualified name (catalog.schema.table) is
            # required.  entity_id typically carries the full name while
            # entity.name / entity_name may only hold the short leaf name, so
            # prefer entity_id and full_name over the short name fields.
            target_full_name = (
                context.entity.get('full_name')
                or context.entity_id
                or context.entity.get('name')
                or context.entity_name
            )
            # Determine securable type from entity_type
            et = context.entity_type.lower().replace(' ', '_')
            securable_type_str = self._ENTITY_TYPE_TO_SECURABLE.get(et)
        elif config.target_source == 'from_variable':
            if not config.target_variable:
                return StepResult(passed=False, error="target_variable is required when target_source=from_variable")
            target_full_name = self._resolve_variable(config.target_variable, context)
        else:
            return StepResult(passed=False, error=f"Unknown target_source: {config.target_source}")

        if not target_full_name:
            return StepResult(passed=False, error="Could not resolve target securable object")

        # Infer securable type from dot-segment count if not already determined
        if not securable_type_str:
            securable_type_str = self._infer_securable_type(target_full_name)

        if not securable_type_str:
            return StepResult(
                passed=False,
                error=(
                    f"Cannot determine SecurableType for entity_type='{context.entity_type}' "
                    f"and target='{target_full_name}'. grant_permissions is only supported for "
                    "UC objects (catalog, schema, table, view)."
                ),
            )

        # --- Resolve principal (who to grant to) ---
        principal: Optional[str] = None

        if config.principal_source == 'requester':
            principal = _requester_email(context)
        elif config.principal_source == 'from_variable':
            if not config.principal_variable:
                return StepResult(passed=False, error="principal_variable is required when principal_source=from_variable")
            principal = self._resolve_variable(config.principal_variable, context)
        elif '@' in config.principal_source:
            # Literal email / group name
            principal = config.principal_source
        else:
            return StepResult(passed=False, error=f"Unknown principal_source: {config.principal_source}")

        if not principal:
            return StepResult(passed=False, error="Could not resolve principal for permission grant")

        # --- Call Databricks grants API via SP workspace client ---
        try:
            from src.common.workspace_client import get_workspace_client
            ws = get_workspace_client()
        except Exception as e:
            logger.warning(f"grant_permissions: workspace client unavailable, skipping grant: {e}")
            return StepResult(
                passed=True,
                message=f"Workspace client unavailable — grant skipped ({e})",
                data={
                    'skipped': True,
                    'target': target_full_name,
                    'principal': principal,
                    'permission': permission_type,
                    'securable_type': securable_type_str,
                },
            )

        try:
            # Use the UC REST API directly instead of ws.grants.update() because
            # newer SDK versions (>=0.95) route through a managed-catalog RPC
            # that rejects TABLE as a securable type.  The REST endpoint
            # PATCH /api/2.1/unity-catalog/permissions/{type}/{full_name} works
            # reliably across all SDK versions.
            import urllib.parse

            from src.controller.grant_manager import permissions_securable_type

            securable_lower = permissions_securable_type(securable_type_str)  # e.g. "table", "schema"
            encoded_name = urllib.parse.quote(target_full_name, safe='')
            path = f"/api/2.1/unity-catalog/permissions/{securable_lower}/{encoded_name}"

            body = {
                "changes": [
                    {
                        "add": [permission_type],
                        "principal": principal,
                    }
                ]
            }

            # CachingWorkspaceClient delegates unknown attrs to the inner SDK
            # client; api_client.do() issues a raw HTTP request.
            ws.api_client.do("PATCH", path, body=body)

            msg = f"Granted {permission_type} on {securable_type_str} '{target_full_name}' to {principal}"
            logger.info(f"grant_permissions: {msg}")
            return StepResult(
                passed=True,
                message=msg,
                data={
                    'target': target_full_name,
                    'principal': principal,
                    'permission': permission_type,
                    'securable_type': securable_type_str,
                },
            )
        except Exception as e:
            logger.exception(f"grant_permissions: failed to grant {permission_type} on '{target_full_name}' to {principal}: {e}")
            return StepResult(
                passed=False,
                error=f"Grant failed: {e}",
                data={
                    'target': target_full_name,
                    'principal': principal,
                    'permission': permission_type,
                    'securable_type': securable_type_str,
                },
            )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_variable(path: str, context: 'StepContext') -> Optional[str]:
        """Walk a dot-separated path into the step context.

        Supported namespaces:
          step_results.<step_id>.<field>[.<sub>...]
          context.<attr>[.<sub>...]   e.g. context.on_behalf_of.value
                                            
          entity.<field>[.<sub>...]
        Bare paths default to step_results for backward compatibility with
        existing GrantPermissions configs.
        """
        if not path:
            return None
        parts = path.split('.')
        head = parts[0]

        if head == 'context':
            obj: Any = context
            for part in parts[1:]:
                if obj is None:
                    return None
                if isinstance(obj, dict):
                    obj = obj.get(part)
                else:
                    obj = getattr(obj, part, None)
            return str(obj) if obj is not None else None

        if head == 'entity':
            obj = context.entity
            for part in parts[1:]:
                if isinstance(obj, dict):
                    obj = obj.get(part)
                else:
                    return None
                if obj is None:
                    return None
            return str(obj) if obj is not None else None

        # default: step_results. Strip leading 'step_results' prefix if present.
        if head == 'step_results':
            parts = parts[1:]
        obj = context.step_results
        for part in parts:
            if isinstance(obj, dict):
                obj = obj.get(part)
            else:
                return None
            if obj is None:
                return None
        return str(obj) if obj is not None else None

    @staticmethod
    def _infer_securable_type(full_name: str) -> Optional[str]:
        """Infer SecurableType from the number of dot-separated segments.

        catalog              → CATALOG
        catalog.schema       → SCHEMA
        catalog.schema.table → TABLE
        """
        segments = full_name.split('.')
        if len(segments) == 1:
            return 'CATALOG'
        elif len(segments) == 2:
            return 'SCHEMA'
        elif len(segments) >= 3:
            return 'TABLE'
        return None


class EvaluateAssetMaturityStepHandler(StepHandler):
    """Runs the bulk maturity evaluation of table and view assets (#1414) and waits for it.

    Config: optional ``catalog`` and ``schema_name`` (a schema needs its catalog); none
    evaluates every table, view and metric view asset. The run is the one
    ``POST /api/maturity-evaluations/assets`` starts, in this step's thread, with the
    app's identity reading the UC tables. The result data has the run's counts. While
    another run is going the step fails with ``maturity_bulk_run_in_progress``.
    """

    SUMMARY_KEYS = ('state', 'scope', 'total', 'processed', 'evaluated', 'changed', 'skipped',
                    'error_count')

    def execute(self, context: StepContext) -> StepResult:
        from src.controller import maturity_bulk_evaluator as bulk
        from src.controller.workflow_scheduler import SCHEDULER_USER

        # The run takes minutes and this session would sit idle in the transaction its
        # last read opened (the execution row's refresh); Lakebase ends such sessions
        self._db.commit()
        try:
            scope = bulk.normalize_scope(self._config.get('catalog'),
                                         self._config.get('schema_name'))
            summary = bulk.run_now(scope, started_by=context.user_email or SCHEDULER_USER)
        except (bulk.MaturityBulkScopeError, bulk.MaturityBulkRunInProgressError) as e:
            return StepResult(passed=False, error=str(e),
                              data={'error_code': e.code, 'error_params': e.params})
        data = {'run_id': summary.get('id'), **{key: summary.get(key) for key in self.SUMMARY_KEYS}}
        skipped = sum((summary.get('skipped') or {}).values())
        message = (
            f"Evaluated {summary.get('evaluated', 0)} of {summary.get('total', 0)} assets: "
            f"{summary.get('changed', 0)} changed level, {skipped} skipped, "
            f"{summary.get('error_count', 0)} errors"
        )
        if summary.get('state') != 'completed':
            data.update(error_code=bulk.ERROR_RUN_FAILED, error_params={})
            return StepResult(passed=False, message=message, data=data,
                              error="The bulk maturity evaluation failed")
        return StepResult(passed=True, message=message, data=data)


class WorkflowExecutor:
    """Executes process workflows."""

    # Step handler registry
    HANDLERS: Dict[str, type] = {
        'validation': ValidationStepHandler,
        'approval': ApprovalStepHandler,
        'notification': NotificationStepHandler,
        'assign_tag': AssignTagStepHandler,
        'remove_tag': RemoveTagStepHandler,
        'conditional': ConditionalStepHandler,
        'script': ScriptStepHandler,
        'pass': PassStepHandler,
        'fail': FailStepHandler,
        'policy_check': PolicyCheckStepHandler,
        'delivery': DeliveryStepHandler,
        'create_asset_review': CreateAssetReviewStepHandler,
        'webhook': WebhookStepHandler,
        'entity_action': EntityActionStepHandler,
        'grant_permissions': GrantPermissionsStepHandler,
        'evaluate_asset_maturity': EvaluateAssetMaturityStepHandler,
    }

    def __init__(self, db: Session):
        self._db = db

    def execute_workflow(
        self,
        workflow: ProcessWorkflow,
        entity: Dict[str, Any],
        *,
        entity_type: str,
        entity_id: str,
        entity_name: Optional[str] = None,
        user_email: Optional[str] = None,
        trigger_context: Optional[TriggerContext] = None,
        blocking: bool = True,
        execution_id: Optional[str] = None,
        triggered_by: Optional[str] = None,
    ) -> WorkflowExecution:
        """Execute a workflow against an entity.
        
        Args:
            workflow: Workflow to execute
            entity: Entity data dictionary
            entity_type: Type of entity
            entity_id: Entity identifier
            entity_name: Entity name (optional)
            user_email: User who triggered the workflow
            trigger_context: Full trigger context
            blocking: If True, run synchronously; if False, queue for async execution
            execution_id: Optional existing execution ID to reuse (for retries)
            triggered_by: Recorded as the execution's ``triggered_by`` instead of
                ``user_email``, for runs no user started (``system:scheduler``);
                ``user_email`` stays the requester the steps resolve
            
        Returns:
            WorkflowExecution with results
        """
        # Reuse existing execution or create new one
        if execution_id:
            db_execution = workflow_execution_repo.get(self._db, execution_id)
            if not db_execution:
                raise ValueError(f"Execution {execution_id} not found")
            # Take the record for this run only while it is still waiting to start
            # (a retry resets a failed run to running before it gets here). One
            # conditional UPDATE, so a cancel that landed after the run was queued
            # is never turned back into running, nor lost to a racing worker.
            claimed = self._db.execute(
                sa_update(WorkflowExecutionDb)
                .where(
                    WorkflowExecutionDb.id == execution_id,
                    WorkflowExecutionDb.status.in_(_STARTABLE_STATUSES),
                )
                .values(
                    status=ExecutionStatus.RUNNING.value,
                    started_at=utc_now(),
                    finished_at=None,
                    error_message=None,
                    current_step_id=None,
                ),
                execution_options={'synchronize_session': False},
            )
            self._db.commit()
            self._db.refresh(db_execution)
            if claimed.rowcount == 0:
                logger.info(
                    "Execution %s is %s, not waiting to start: no step runs",
                    execution_id, db_execution.status,
                )
                return self._db_to_model(db_execution, workflow.name)
        else:
            # Create new execution record
            execution_create = WorkflowExecutionCreate(
                workflow_id=workflow.id,
                trigger_context=trigger_context,
                triggered_by=triggered_by or user_email,
            )
            db_execution = workflow_execution_repo.create(self._db, execution_create)
        
        # : pull on_behalf_of off the trigger entity_data if the caller
        # supplied it (e.g. subscribe-on-behalf-of-group). Falls back to None
        # for self-subscribe / non-subscribe triggers.
        on_behalf_of = None
        if isinstance(entity, dict):
            obo = entity.get('on_behalf_of')
            if isinstance(obo, dict):
                on_behalf_of = obo

        # Build step context with template values
        template_values = None
        try:
            template_values = build_template_values(self._db, entity_type, entity_id)
        except Exception as e:
            logger.warning(f"Failed to build template values: {e}")

        context = StepContext(
            entity=entity.copy(),
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            user_email=user_email,
            trigger_context=trigger_context,
            execution_id=db_execution.id,
            workflow_id=workflow.id,
            workflow_name=workflow.name,
            step_results={},
            on_behalf_of=on_behalf_of,
            template_values=template_values,
        )
        # A before_update gate sees the tag changes of the gates that ran before it
        _start_from_earlier_gates(context)

        # Build step lookup
        steps_by_id = {s.step_id: s for s in workflow.steps}
        
        # Execute steps
        success_count = 0
        failure_count = 0
        current_step_id = workflow.steps[0].step_id if workflow.steps else None
        final_status = ExecutionStatus.RUNNING
        error_message = None
        first_step = True
        
        while current_step_id:
            step = steps_by_id.get(current_step_id)
            if not step:
                error_message = f"Step not found: {current_step_id}"
                final_status = ExecutionStatus.FAILED
                break
            
            # An admin's cancel stops the run before its next step (#2088)
            if not first_step and self._cancelled_mid_run(
                db_execution.id, success_count, failure_count,
            ):
                final_status = ExecutionStatus.CANCELLED
                break
            first_step = False
            
            # Execute step
            start_time = time.time()
            result = self._execute_step(step, context)
            duration_ms = (time.time() - start_time) * 1000
            # Decided before the result is recorded: a failure the run goes on past is marked non_fatal
            route_passed = self._route_after(step, result)
            
            # Record step execution
            step_status = StepExecutionStatus.SUCCEEDED if result.passed else StepExecutionStatus.FAILED
            workflow_execution_repo.add_step_execution(
                self._db,
                execution_id=db_execution.id,
                step_id=step.id,
                step_key=step.step_id,
                step_name=step.name,
                status=step_status.value,
                passed=result.passed,
                result_data=_recorded_data(
                    result, _pause_result_data(result, context) if result.blocking else result.data,
                ),
                error_message=result.error,
                message=result.message,
                duration_ms=duration_ms,
            )
            
            # Store result in context for subsequent steps
            context.step_results[step.step_id] = result.context_entry()
            
            # Update counters
            if result.passed:
                success_count += 1
            else:
                failure_count += 1
            
            # Check for blocking step (e.g., approval)
            if result.blocking:
                final_status = ExecutionStatus.PAUSED
                if not self._write_while_running(
                    db_execution.id,
                    status=final_status.value,
                    current_step_id=current_step_id,
                    success_count=success_count,
                    failure_count=failure_count,
                ):
                    final_status = ExecutionStatus.CANCELLED
                break
            
            # Determine next step
            current_step_id = _next_step_id(
                workflow, step, result, continue_on_failure=route_passed,
            )

            # If no next step, we're done
            if not current_step_id:
                if route_passed:
                    final_status = ExecutionStatus.SUCCEEDED
                else:
                    final_status = ExecutionStatus.FAILED
                    error_message = result.message or result.error
        
        _carry_to_later_gates(context)

        # Finalize execution (a cancelled one keeps what the cancel wrote)
        if final_status not in (ExecutionStatus.PAUSED, ExecutionStatus.CANCELLED):
            self._write_while_running(
                db_execution.id,
                status=final_status.value,
                success_count=success_count,
                failure_count=failure_count,
                error_message=error_message,
                finished_at=utc_now(),
            )
        
        # Return execution with results
        db_execution = workflow_execution_repo.get(self._db, db_execution.id)
        return self._db_to_model(db_execution, workflow.name)

    def _cancelled_mid_run(
        self, execution_id: str, success_count: int, failure_count: int,
    ) -> bool:
        """Whether an admin cancelled the execution since its last step (#2088).

        Read afresh (a column query, not the session's copy of the row). A
        cancelled run stops before its next step; the cancel wrote the status,
        message and ``finished_at``, the counters of the steps that ran are added.
        """
        if (
            workflow_execution_repo.status_of(self._db, execution_id)
            != ExecutionStatus.CANCELLED.value
        ):
            return False
        self._keep_cancelled(execution_id, success_count, failure_count)
        return True

    def _keep_cancelled(self, execution_id: str, success_count: int, failure_count: int) -> None:
        workflow_execution_repo.update_status_if(
            self._db,
            execution_id,
            expected=ExecutionStatus.CANCELLED.value,
            success_count=success_count,
            failure_count=failure_count,
        )
        logger.info("Execution %s was cancelled while running: stopped", execution_id)

    def _write_while_running(self, execution_id: str, **fields: Any) -> bool:
        """Write the pause or final state only while the execution is ``running``.

        One atomic ``UPDATE ... WHERE status = 'running'``, so a cancel that
        lands between the last check and this write is kept (#2088). When it
        lost, the counters are added to the cancelled record. Returns whether
        the write applied.
        """
        if workflow_execution_repo.update_status_if(
            self._db, execution_id, expected=ExecutionStatus.RUNNING.value, **fields,
        ):
            return True
        if (
            workflow_execution_repo.status_of(self._db, execution_id)
            == ExecutionStatus.CANCELLED.value
        ):
            self._keep_cancelled(
                execution_id, fields.get('success_count', 0), fields.get('failure_count', 0),
            )
        return False

    def _approval_pause_record(
        self, execution_id: str, step: Any, *, refresh: bool = False,
    ) -> Optional[Any]:
        """The step execution recorded when the execution paused at ``step``,
        while the step is still undecided.

        Holds the step's data at that time (approvers, ``require_all``,
        ``status: pending``) and, with ``require_all``, the decisions so far.
        The resume that decides the step marks it ``status: decided``
        (``_close_approval_pause``), so when the workflow comes back to the
        same step the new round's record is the only open one, whatever the
        timestamps say (SQLite keeps whole seconds and the ids are random
        UUIDs, so neither orders the rounds). The records of the decisions
        (``approval_result``) don't count. Rounds decided before that marker
        existed: the latest open record, as before. ``refresh`` re-reads rows
        the session already holds (under the execution's lock).
        """
        from src.db_models.process_workflows import WorkflowStepExecutionDb

        query = self._db.query(WorkflowStepExecutionDb).filter(
            WorkflowStepExecutionDb.execution_id == execution_id,
            (WorkflowStepExecutionDb.step_key == step.step_id)
            | (WorkflowStepExecutionDb.step_id == step.id),
        )
        if refresh:
            query = query.populate_existing()
        for record in query.order_by(
            WorkflowStepExecutionDb.started_at.desc(), WorkflowStepExecutionDb.id.desc(),
        ).all():
            data = _json_object(record.result_data)
            # Not a decision's record, nor a decided round's pause record
            if 'approval_result' not in data and data.get('status') != 'decided':
                return record
        return None

    @staticmethod
    def _close_approval_pause(record: Any) -> None:
        """Mark an approval step's pause record decided: a later round of the
        same step pauses with a record of its own (#1119)."""
        data = _json_object(record.result_data)
        record.result_data = json.dumps({**data, 'status': 'decided'})

    def _required_approvers(
        self, execution_id: str, step_key: str, pause_data: Dict[str, Any],
    ) -> List[Tuple[str, Optional[str]]]:
        """The notification targets resolved when the step paused: (target,
        role id).

        Approvals paused before they recorded them fall back to the step's
        approval notifications, one per resolved target.
        """
        stored = pause_data.get('resolved_targets')
        if isinstance(stored, list) and stored:
            return [
                (str(a.get('target')), a.get('role_id'))
                for a in stored if isinstance(a, dict) and a.get('target')
            ]
        from src.db_models.notifications import NotificationDb

        approvers: List[Tuple[str, Optional[str]]] = []
        for row in self._db.query(NotificationDb).filter(
            NotificationDb.action_type == 'workflow_approval',
            NotificationDb.action_payload.contains(json.dumps(execution_id)),
        ).all():
            try:
                payload = json.loads(row.action_payload or '{}')
            except (TypeError, ValueError):
                continue
            if payload.get('execution_id') != execution_id:
                continue
            if payload.get('step_id') not in (None, step_key):
                continue
            if row.recipient or row.recipient_role_id:
                entry = (row.recipient or row.recipient_role_id, row.recipient_role_id)
                if entry not in approvers:
                    approvers.append(entry)
        return approvers

    def _paused_approval(
        self, execution_id: str, *, lock: bool = False,
    ) -> Optional[Tuple[Any, Optional[Any], Dict[str, Any]]]:
        """The approval step an execution is paused at: (step, pause record,
        the record's data), or None when it isn't paused at an approval step.

        ``lock`` locks the execution row until the transaction ends and reads
        it and the pause record afresh, so two decisions (or a decision and a
        cancel) are taken one after the other: the second one sees what the
        first one stored. Nothing commits in between until the step's state
        has changed (``resume_workflow`` claims the execution first).
        """
        if lock:
            execution = workflow_execution_repo.lock(self._db, execution_id)
        else:
            execution = self._db.query(WorkflowExecutionDb).filter(
                WorkflowExecutionDb.id == execution_id,
            ).first()
        if execution is None or execution.status != 'paused' or not execution.current_step_id:
            return None
        step = self._db.query(WorkflowStepDb).filter(
            WorkflowStepDb.workflow_id == execution.workflow_id,
            WorkflowStepDb.step_id == execution.current_step_id,
        ).first()
        if step is None or step.step_type != 'approval':
            return None
        record = self._approval_pause_record(execution_id, step, refresh=lock)
        return step, record, _json_object(record.result_data if record else None)

    @staticmethod
    def _requires_every_approver(step: Any, pause_data: Dict[str, Any]) -> bool:
        """``require_all`` of a paused approval step: from the pause record,
        else from the step's config."""
        if 'require_all' in pause_data:
            require_all = pause_data.get('require_all')
        else:
            try:
                require_all = (json.loads(step.config or '{}') or {}).get('require_all')
            except (TypeError, ValueError, AttributeError):
                require_all = False
        return require_all is True or str(require_all).strip().lower() == 'true'

    def start_execution_record(
        self,
        workflow: ProcessWorkflow,
        *,
        trigger_context: Optional[TriggerContext],
        triggered_by: Optional[str],
    ) -> WorkflowExecution:
        """Record a manual run before its steps run, so the caller has its id (#1716).

        The steps run later through ``execute_workflow(..., execution_id=...)``,
        which reuses the record (as a retry does).
        """
        db_execution = workflow_execution_repo.create(
            self._db,
            WorkflowExecutionCreate(
                workflow_id=workflow.id,
                trigger_context=trigger_context,
                triggered_by=triggered_by,
            ),
        )
        return self._db_to_model(db_execution, workflow.name)

    def paused_at_required_approval(self, execution_id: str) -> bool:
        """Whether the execution waits at a ``require_all`` approval step,
        which only its approvers decide (#1119)."""
        paused = self._paused_approval(execution_id)
        if paused is None:
            return False
        step, record, data = paused
        return record is not None and self._requires_every_approver(step, data)

    def cancel_paused_approval(
        self, execution_id: str, *, cancelled_by: Optional[str],
    ) -> Optional[WorkflowExecution]:
        """An admin cancels an execution paused at an approval step (#1119).

        The admin decides for no approver: the step ends as failed with
        reason ``cancelled_by_admin`` and the execution follows the step's
        ``on_fail``, as after a rejection, so whatever the workflow does then
        (e.g. tell the requester) runs once. The step's decision record keeps
        the approvers' decisions so far and says who cancelled.

        Returns None when the execution isn't paused at an approval step (the
        caller cancels it as before).
        """
        if self._paused_approval(execution_id, lock=True) is None:
            return None
        by = cancelled_by or 'unknown'
        return self.resume_workflow(
            execution_id,
            False,
            result_data={
                'approval_result': 'cancelled',
                'decision': 'cancelled',
                'reason': APPROVAL_CANCELLED_BY_ADMIN,
                'cancelled_by': cancelled_by,
                'responded_by': None,
                # The UI translates the code, the English text stays in error_message
                'error_code': APPROVAL_CANCELLED_BY_ADMIN,
                'error_params': {'by': by},
            },
            user_email=cancelled_by,
            failure_message=f"Cancelled by an admin ({by})",
        )

    def record_required_approval(
        self,
        execution_id: str,
        approved: bool,
        *,
        decides_for: Callable[[str, Optional[str]], bool],
        user_email: Optional[str] = None,
        username: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Record a decision on a ``require_all`` approval step (#1119).

        Every notification target resolved when the step paused must decide:
        a user target needs that user's decision, a group or role target one
        decision from any member. ``decides_for(target, role_id)`` tells which
        targets the caller can fill. One person decides once per step: the
        decision fills every pending user target naming them (their email,
        username or ``user:<x>``: the same person), else the first pending
        group or role target in the order the step resolved them. Only the
        targets decide: a caller who is none of them (an admin, who may act on
        any approval without ``require_all``) is refused. The decisions are
        stored with the step's pause record, one per target: ``target``,
        ``role_id``, ``decided_by``, ``decision``, ``at``, ``reason``.

        Returns None when the execution isn't paused at an approval step with
        ``require_all`` (the decision resumes it, as before). Otherwise a dict
        with ``outcome``: ``rejected`` (a stored decision is a rejection: any
        rejection fails the step, also one stored earlier whose resume didn't
        take effect, whatever the caller decides now), ``approved`` (every
        target approved), ``pending`` (others still have to decide),
        ``already_decided`` (the caller has filled a target of this step),
        ``no_longer_pending`` (others have filled every target the caller
        could) or ``not_an_approver`` (the caller is none of the targets);
        nothing is recorded for the last three. Also ``pending_approvers``
        (how many targets), ``decisions`` and ``rejection`` (the first
        rejected decision, or None).
        """
        paused = self._paused_approval(execution_id, lock=True)
        if paused is None:
            return None
        step, record, data = paused
        if record is None or not self._requires_every_approver(step, data):
            return None

        # One entry per target: the owners of a business role share its id
        # (one notification per recipient_role_id), so any one of them fills it
        resolved = self._required_approvers(execution_id, step.step_id, data)
        targets: Dict[str, Tuple[str, Optional[str]]] = {}
        for target, role_id in resolved:
            targets.setdefault(approver_key(target, role_id), (target, role_id))
        decisions = [d for d in (data.get('decisions') or []) if isinstance(d, dict)]
        decided = {approver_key(d.get('target') or '', d.get('role_id')) for d in decisions}
        pending = [k for k in targets if k not in decided]
        mine: Dict[str, Tuple[str, Optional[str]]] = {}
        for target, role_id in resolved:
            if decides_for(target, role_id):
                mine.setdefault(approver_key(target, role_id), (target, role_id))
        caller = {str(v).strip().lower() for v in (user_email, username) if v}
        if not mine:
            outcome = 'not_an_approver'
        elif any(str(d.get('decided_by') or '').strip().lower() in caller for d in decisions):
            outcome = 'already_decided'
        else:
            open_targets = [(k, t) for k, t in mine.items() if k not in decided]
            if not open_targets:
                outcome = 'no_longer_pending'
            else:
                # Every user target naming them (``user:alice``, ``alice`` and
                # ``alice@x.com`` are one person), else the first group/role
                own = [
                    (k, t) for k, t in open_targets
                    if not t[1] and principal_identity(t[0]) in caller
                ]
                at = utc_now().isoformat()
                for key, (target, role_id) in own or open_targets[:1]:
                    decisions.append({
                        'target': target,
                        'role_id': role_id,
                        'decided_by': user_email or username,
                        'decision': 'approved' if approved else 'rejected',
                        'at': at,
                        'reason': reason,
                    })
                    pending.remove(key)
                record.result_data = json.dumps({**data, 'decisions': decisions})
                self._db.add(record)
                self._db.flush()
                outcome = 'pending' if pending else 'approved'
                logger.info(
                    "Approval of execution %s recorded: %s, %d target(s) pending",
                    execution_id, 'approved' if approved else 'rejected', len(pending),
                )
        # The outcome follows every stored decision, not only this one
        rejection = next((d for d in decisions if d.get('decision') == 'rejected'), None)
        if mine and rejection is not None:
            outcome = 'rejected'
        return {
            'outcome': outcome, 'pending_approvers': len(pending), 'decisions': decisions,
            'rejection': rejection,
        }

    def record_decision_terms(
        self, execution_id: str, decided_by: Optional[str], terms: Dict[str, Any],
    ) -> bool:
        """Keep what an approval grants with its ``require_all`` decision.

        An access request's checked terms (duration, level) are stored on the caller's
        approving decisions of the paused step, so the step's outcome can grant the
        narrowest of every approver's. Call right after ``record_required_approval``.
        Flushed, not committed. Whether a decision was found.
        """
        paused = self._paused_approval(execution_id, lock=True)
        if paused is None or paused[1] is None or not decided_by:
            return False
        _, record, data = paused
        decisions = [d for d in (data.get('decisions') or []) if isinstance(d, dict)]
        who = decided_by.strip().lower()
        found = False
        for decision in decisions:
            if (str(decision.get('decided_by') or '').strip().lower() == who
                    and decision.get('decision') == 'approved' and 'terms' not in decision):
                decision['terms'] = terms
                found = True
        if found:
            record.result_data = json.dumps({**data, 'decisions': decisions})
            self._db.add(record)
            self._db.flush()
        return found

    def _restored_step_results(
        self, execution_id: str, steps_by_id: Dict[str, Any],
    ) -> Dict[str, Dict[str, Any]]:
        """``step_results`` of the steps an execution ran before it paused (#1437).

        Each step's last run gives the entry ``execute_workflow`` built for it:
        ``passed``, ``message`` and ``data``, plus a conditional's ``branch``. A
        decided approval gives the entry ``resume_workflow`` built: ``passed``,
        ``decision`` and the approver's fields. An approval's pause record is
        skipped: its decision, when there is one, is the result later steps saw.
        Rows are read in insertion order (``started_at``, and SQLite keeps whole
        seconds), so a later run of a step replaces an earlier one. Results
        stored before messages were kept have no message. Wizard fields merged
        into an earlier approval's entry are not restored: only the approval
        being resumed merges them.
        """
        from src.db_models.process_workflows import WorkflowStepExecutionDb

        # Only the columns the entries need: result_data can be large, and this
        # runs while the execution's row is locked
        rows = (
            self._db.query(
                WorkflowStepExecutionDb.step_key,
                WorkflowStepExecutionDb.passed,
                WorkflowStepExecutionDb.message,
                WorkflowStepExecutionDb.result_data,
            )
            .filter(WorkflowStepExecutionDb.execution_id == execution_id)
            .order_by(WorkflowStepExecutionDb.started_at.asc())
            .all()
        )
        restored: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            key = row.step_key
            if not key:
                continue
            data = _json_object(row.result_data) if row.result_data else None
            step = steps_by_id.get(key)
            step_type = getattr(step, 'step_type', None) if step is not None else None
            if data and 'approval_result' in data:
                restored[key] = {
                    'passed': row.passed,
                    'decision': data['approval_result'],
                    **{
                        k: v for k, v in data.items()
                        if k not in _APPROVAL_RECORD_KEYS
                    },
                }
                continue
            if step_type == StepType.APPROVAL:
                continue  # the pause record of an undecided round
            entry: Dict[str, Any] = {'passed': row.passed, 'message': row.message, 'data': data}
            if is_conditional_step_type(step_type) and isinstance(data, dict) \
                    and data.get('branch') in ('true', 'false'):
                entry['branch'] = data['branch']
            restored[key] = entry
        return restored

    def clarify_refusal(self, execution_id: str) -> Optional[str]:
        """The code refusing a clarification of the paused step, or None.

        A clarification needs the paused approval step's ``on_clarify`` branch,
        and no ``require_all`` (each approver's decision is then counted).
        """
        from src.repositories.process_workflows_repository import process_workflow_repo
        from src.controller.workflows_manager import WorkflowsManager

        db_execution = workflow_execution_repo.get(self._db, execution_id)
        if not db_execution or db_execution.status != 'paused':
            return None
        db_workflow = process_workflow_repo.get(self._db, db_execution.workflow_id)
        if not db_workflow:
            return None
        workflow = WorkflowsManager(self._db)._db_to_model(db_workflow)
        step = next((s for s in workflow.steps if s.step_id == db_execution.current_step_id), None)
        if step is None or step.step_type != StepType.APPROVAL:
            return None
        if (
            not _step_clarify_target(step)
            or not _execution_takes_clarification(db_execution)
            or self.paused_at_required_approval(execution_id)
        ):
            return CLARIFY_NOT_SUPPORTED
        return None

    def resume_workflow(
        self,
        execution_id: str,
        step_result: bool,
        *,
        result_data: Optional[Dict[str, Any]] = None,
        user_email: Optional[str] = None,
        failure_message: Optional[str] = None,
        clarify: bool = False,
    ) -> Optional[WorkflowExecution]:
        """Resume a paused workflow after approval/external action.
        
        When a workflow pauses at a blocking step (e.g., approval), this method
        resumes execution from where it left off, using the step_result to
        determine which branch (on_pass or on_fail) to follow.
        
        Args:
            execution_id: ID of paused execution
            step_result: Result of the paused step (True=approved, False=rejected)
            result_data: Additional result data from the approval response
            user_email: Email of user who responded to the approval
            failure_message: Error text of a failed step instead of the
                reason (e.g. an admin's cancel)
            
        Returns:
            Updated WorkflowExecution, or None if execution not found/not paused

        Two decisions arriving together resume the step once: the execution's
        row is locked and read afresh (another decision may have changed it
        while this one waited), and the first commit after the lock already
        moves the execution out of ``paused`` (#1119).
        """
        db_execution = workflow_execution_repo.lock(self._db, execution_id)
        if not db_execution or db_execution.status != 'paused':
            logger.warning(f"Cannot resume workflow {execution_id}: not found or not paused")
            return None
        
        # Get workflow
        from src.repositories.process_workflows_repository import process_workflow_repo
        db_workflow = process_workflow_repo.get(self._db, db_execution.workflow_id)
        if not db_workflow:
            logger.error(f"Workflow {db_execution.workflow_id} not found for execution {execution_id}")
            return None
        
        # Convert to ProcessWorkflow model
        from src.controller.workflows_manager import WorkflowsManager
        workflows_manager = WorkflowsManager(self._db)
        workflow = workflows_manager._db_to_model(db_workflow)
        
        # Build step lookup
        steps_by_id = {s.step_id: s for s in workflow.steps}
        
        # Find the current (paused) step
        current_step_id = db_execution.current_step_id
        if not current_step_id or current_step_id not in steps_by_id:
            logger.error(f"Current step {current_step_id} not found in workflow")
            return None
        
        current_step = steps_by_id[current_step_id]
        
        # A clarification is no approval nor rejection: it follows the step's
        # on_clarify target (config), and only a step that has one can take it
        if clarify:
            step_result = False
            if not _step_clarify_target(current_step):
                raise ClarifyNotSupportedError("This approval step has no clarification branch")
            if not _execution_takes_clarification(db_execution):
                raise ClarifyNotSupportedError("An access request takes no clarification")
            # A step that needs every approver (its pause record decides, as for a
            # decision) is not resumed by one approver's clarification
            paused = self._paused_approval(execution_id, lock=True)
            if paused is not None and paused[1] is not None and self._requires_every_approver(
                paused[0], paused[2],
            ):
                raise ClarifyNotSupportedError(
                    "A step that requires every approver takes no clarification"
                )
        
        # Claim the paused step before anything commits: the commit below,
        # which releases the lock, already says the execution has left
        # 'paused', so a decision waiting for the lock finds it decided
        db_execution.status = ExecutionStatus.RUNNING.value

        # Record the approval result for the paused step, with the decisions
        # of a require_all step (#1119); its pause record is closed
        denied_without_reason = not step_result and not (result_data or {}).get('reason')
        decisions: List[Dict[str, Any]] = []
        context_tags = None
        if current_step.step_type == StepType.APPROVAL:
            pause_record = self._approval_pause_record(execution_id, current_step, refresh=True)
            if pause_record is not None:
                pause_data = _json_object(pause_record.result_data)
                context_tags = pause_data.get(_CONTEXT_TAGS_KEY)
                stored = pause_data.get('decisions')
                if isinstance(stored, list):
                    decisions = [d for d in stored if isinstance(d, dict)]
                self._close_approval_pause(pause_record)
        workflow_execution_repo.add_step_execution(
            self._db,
            execution_id=execution_id,
            step_id=current_step.id,
            step_key=current_step.step_id,
            step_name=current_step.name,
            status=StepExecutionStatus.SUCCEEDED.value if step_result else StepExecutionStatus.FAILED.value,
            passed=step_result,
            result_data={
                'approval_result': _approval_result(step_result, clarify),
                'responded_by': user_email,
                **(result_data or {}),
                **({'decisions': decisions} if decisions else {}),
                # A rejection without a reason: the UI translates the code,
                # the English text stays in error_message
                **(
                    {'error_code': APPROVAL_REJECTED, 'error_params': {}}
                    if denied_without_reason else {}
                ),
            },
            # The approve routes send reason None when the approver wrote none
            error_message=None if step_result else (
                failure_message or (result_data or {}).get('reason') or 'Request denied'
            ),
            duration_ms=0,  # Approval duration not tracked this way
        )
        
        # Determine next step based on approval result
        if clarify:
            next_step_id = _step_clarify_target(current_step)
        else:
            next_step_id = current_step.on_pass if step_result else current_step.on_fail
        
        logger.info(
            f"Resuming workflow {execution_id} from step '{current_step_id}' "
            f"({'approved' if step_result else 'rejected'}) -> next step: {next_step_id}"
        )
        
        # Rebuild trigger context
        trigger_context = None
        if db_execution.trigger_context:
            try:
                tc_data = json.loads(db_execution.trigger_context)
                trigger_context = TriggerContext(**tc_data)
            except (ValueError, TypeError):
                pass
        
        # Rebuild step context from execution
        # Get entity data from trigger context or create minimal context
        entity_data = {}
        if trigger_context and trigger_context.entity_data:
            entity_data = trigger_context.entity_data
        
        # Restore on_behalf_of from persisted entity_data (subscribe).
        on_behalf_of = None
        if isinstance(entity_data, dict):
            obo = entity_data.get('on_behalf_of')
            if isinstance(obo, dict):
                on_behalf_of = obo

        # Build template values for resume
        template_values = None
        if trigger_context:
            try:
                template_values = build_template_values(
                    self._db,
                    trigger_context.entity_type,
                    trigger_context.entity_id,
                )
            except Exception as e:
                logger.warning(f"Failed to build template values on resume: {e}")

        context = StepContext(
            entity=entity_data.copy(),
            entity_type=trigger_context.entity_type if trigger_context else 'unknown',
            entity_id=trigger_context.entity_id if trigger_context else execution_id,
            entity_name=trigger_context.entity_name if trigger_context else None,
            user_email=user_email or (trigger_context.user_email if trigger_context else None),
            trigger_context=trigger_context,
            execution_id=execution_id,
            workflow_id=workflow.id,
            workflow_name=workflow.name,
            # The steps that ran before the pause, then this decision (#1437)
            step_results={
                **self._restored_step_results(execution_id, steps_by_id),
                current_step_id: {
                    'passed': step_result,
                    'decision': _approval_result(step_result, clarify, decision=True),
                    # Flatten result_data so ${step_results.approve.reason} works directly
                    **(result_data or {}),
                    # The normalized outcome (approved / rejected / clarify): callers'
                    # own 'decision' texts (denied, cancelled) can't override it
                    'outcome': _approval_result(step_result, clarify, decision=True),
                },
            },
            on_behalf_of=on_behalf_of,
            template_values=template_values,
        )
        # The tags the run had when it paused, with those tag steps set or
        # removed only in the context. Runs paused before they were kept: the
        # trigger's snapshot, as before
        if isinstance(context_tags, dict):
            context.entity['tags'] = dict(context_tags)

        # Concept review ping-pong (O2): when the resumed approval step gates an
        # ontology_concept, the approver's decision drives the concept lifecycle
        # directly — approve -> under_review->approved; reject -> ->draft +
        # the reason as the reviewer comment for the owner. This makes the
        # governing workflow the single source of truth for a governed concept
        # (no separate DataAssetReview needed). Best-effort: a reflection failure
        # must not sink the workflow resume.
        # A clarification is no decision yet: the concept stays as it is
        if context.entity_type == 'ontology_concept' and context.entity_id and not clarify:
            try:
                from src.common.app_state import get_app_state_manager
                smm = get_app_state_manager('semantic_models_manager')
                if smm is not None:
                    decision = 'approved' if step_result else 'changes_requested'
                    comments = (result_data or {}).get('reason') or (result_data or {}).get('message')
                    smm.apply_review_decision(
                        concept_iri=context.entity_id,
                        decision=decision,
                        decided_by=user_email,
                        comments=comments,
                    )
                    logger.info(
                        f"Concept {context.entity_id} {decision} via workflow "
                        f"approval (execution {execution_id})"
                    )
            except Exception as e:
                logger.error(
                    f"Failed to reflect workflow approval onto concept "
                    f"{context.entity_id}: {e}", exc_info=True,
                )

        # Cross-workflow variable propagation (#291):
        # When the approval step was backed by a wizard session (approval flow),
        # the user may have entered data (e.g. workspaceId, reason).  Merge those
        # wizard step_results into context.step_results under the approval step's
        # step_id so subsequent process-workflow steps can reference them via
        # ${step_results.<approval_step_id>.<field>}.
        # Per PR #315 review: the executor goes through AgreementWizardManager
        # rather than the wizard-sessions repo directly. The manager method
        # encapsulates the lookup + step_results extraction.
        if trigger_context and step_result:
            try:
                from src.controller.agreement_wizard_manager import AgreementWizardManager

                wizard_mgr = AgreementWizardManager(self._db)
                wizard_results = wizard_mgr.get_completed_session_step_results(
                    entity_type=trigger_context.entity_type,
                    entity_id=trigger_context.entity_id,
                )
                if wizard_results:
                    # Flatten all wizard-collected fields under the
                    # approval step's ID.  Keys from later wizard steps
                    # override earlier ones if they collide (last-write
                    # wins), which matches user expectation that the most
                    # recent input is authoritative.
                    merged: Dict[str, str] = {}
                    for wr in wizard_results:
                        wizard_payload = wr.get("payload", {})
                        for key, value in wizard_payload.items():
                            if isinstance(value, (str, int, float, bool)):
                                merged[key] = str(value)
                    if merged:
                        approval_entry = context.step_results.setdefault(
                            current_step_id, {}
                        )
                        # The wizard is the requester's: its fields never replace
                        # the approver's decision (passed, decision, message,
                        # reason), which ${step_results.<approval>.reason} names.
                        for key, value in merged.items():
                            if key not in approval_entry:
                                approval_entry[key] = value
                        logger.info(
                            "Merged %d wizard field(s) into step_results.%s",
                            len(merged),
                            current_step_id,
                        )
            except Exception as e:
                # Non-fatal: workflow continues even if propagation fails
                logger.warning(
                    "Failed to propagate wizard results for execution %s: %s",
                    execution_id,
                    e,
                )

        # Continue execution from next step
        success_count = db_execution.success_count
        failure_count = db_execution.failure_count
        
        # Count the approval step. The pause already counted it as passed (the
        # pending approval's result passes), so an approval keeps that count and
        # a rejection moves it to the failures.
        if not step_result:
            success_count = max(success_count - 1, 0)
            failure_count += 1
        
        final_status = ExecutionStatus.RUNNING
        error_message = None
        
        # The approval was the last step for this decision: the execution ends here.
        if not next_step_id:
            if step_result:
                final_status = ExecutionStatus.SUCCEEDED
            else:
                final_status = ExecutionStatus.FAILED
                error_message = (
                    failure_message or (result_data or {}).get('reason') or 'Request denied'
                )
        
        while next_step_id:
            step = steps_by_id.get(next_step_id)
            if not step:
                error_message = f"Step not found: {next_step_id}"
                final_status = ExecutionStatus.FAILED
                break
            
            # An admin's cancel stops the run before its next step (#2088)
            if self._cancelled_mid_run(execution_id, success_count, failure_count):
                final_status = ExecutionStatus.CANCELLED
                break
            
            # Execute step
            start_time = time.time()
            result = self._execute_step(step, context)
            duration_ms = (time.time() - start_time) * 1000
            # Decided before the result is recorded: a failure the run goes on past is marked non_fatal
            route_passed = self._route_after(step, result)
            
            # Record step execution
            step_status = StepExecutionStatus.SUCCEEDED if result.passed else StepExecutionStatus.FAILED
            workflow_execution_repo.add_step_execution(
                self._db,
                execution_id=execution_id,
                step_id=step.id,
                step_key=step.step_id,
                step_name=step.name,
                status=step_status.value,
                passed=result.passed,
                result_data=_recorded_data(
                    result, _pause_result_data(result, context) if result.blocking else result.data,
                ),
                error_message=result.error,
                message=result.message,
                duration_ms=duration_ms,
            )
            
            # Store result in context for subsequent steps
            context.step_results[step.step_id] = result.context_entry()
            
            # Update counters
            if result.passed:
                success_count += 1
            else:
                failure_count += 1
            
            # Check for another blocking step
            if result.blocking:
                final_status = ExecutionStatus.PAUSED
                if not self._write_while_running(
                    execution_id,
                    status=final_status.value,
                    current_step_id=next_step_id,
                    success_count=success_count,
                    failure_count=failure_count,
                ):
                    final_status = ExecutionStatus.CANCELLED
                break
            
            # Determine next step
            next_step_id = _next_step_id(
                workflow, step, result, continue_on_failure=route_passed,
            )

            # If no next step, we're done
            if not next_step_id:
                if route_passed:
                    final_status = ExecutionStatus.SUCCEEDED
                else:
                    final_status = ExecutionStatus.FAILED
                    error_message = result.message or result.error
        
        # Finalize execution if not paused again; a cancelled run keeps what the
        # cancel wrote and its outcome is not applied to the entity
        if final_status not in (ExecutionStatus.PAUSED, ExecutionStatus.CANCELLED):
            if not self._write_while_running(
                execution_id,
                status=final_status.value,
                current_step_id=None,
                success_count=success_count,
                failure_count=failure_count,
                error_message=error_message,
                finished_at=utc_now(),
            ):
                return self._db_to_model(
                    workflow_execution_repo.get(self._db, execution_id), workflow.name,
                )
            
            # Handle entity status updates based on workflow outcome
            self._handle_workflow_completion(
                trigger_context=trigger_context,
                workflow=workflow,
                succeeded=(final_status == ExecutionStatus.SUCCEEDED),
                responded_by=user_email,
                approved=step_result,
                execution_id=execution_id,
                clarified=clarify,
            )
        
        # Return updated execution
        db_execution = workflow_execution_repo.get(self._db, execution_id)
        return self._db_to_model(db_execution, workflow.name)

    def _apply_contract_review_decision(
        self,
        trigger_context: TriggerContext,
        contract_id: str,
        approved: bool,
        responded_by: Optional[str],
        execution_id: Optional[str] = None,
    ) -> None:
        """Set a reviewed contract to ``approved`` or back to ``draft``.

        Goes through ``transition_status``, so the lifecycle rules, the
        before_status_change gates and the on_status_change trigger apply as on
        the contract page. A contract that is no longer under review (decided
        from the contract page meanwhile) is left alone. If the change can't be
        applied, the approver is told: the workflow has already recorded the
        decision.
        """
        from src.controller.data_contracts_manager import get_live_contracts_manager
        from src.repositories.data_contracts_repository import data_contract_repo

        from src.controller.lifecycle_service import NAMED_ACTIONS, lifecycle_service

        contract = data_contract_repo.get(db=self._db, id=contract_id)
        if not contract:
            return
        current_status = (contract.status or '').lower()
        action = 'approve' if approved else 'reject'
        # The approve / reject action's stage (approved / draft by default)
        target_status = NAMED_ACTIONS[action][0]
        if current_status == target_status:
            return
        # A review stage that awaits a decision (proposed / under_review by default)
        if lifecycle_service.awaits_review_decision(self._db, 'data_contract', contract):
            try:
                target_status = lifecycle_service.resolve_action(
                    self._db, 'data_contract', contract, action,
                )
            except ValueError:
                pass  # transition_status below refuses it and the approver is told
        if not lifecycle_service.awaits_review_decision(self._db, 'data_contract', contract):
            reason = f"the contract is not under review (status '{current_status}')"
            logger.warning(
                "Review decision for data contract %s not applied: %s", contract_id, reason,
            )
            self._notify_status_not_changed(
                trigger_context, target_status, reason, responded_by,
                'notUnderReview', {'currentStatus': current_status},
            )
            return
        try:
            get_live_contracts_manager().transition_status(
                db=self._db, contract_id=contract_id, new_status=target_status,
                current_user=responded_by,
            )
        except ValueError as e:
            logger.warning(
                "Review decision for data contract %s not applied: %s", contract_id, e,
            )
            self._notify_status_not_changed(
                trigger_context, target_status, str(e), responded_by,
                'notApplied', {'reason': str(e)}, error=e,
            )
            # The workflow has already told the requester the review was
            # decided; say that the contract's status didn't follow. An
            # "approved" notice of this run would contradict it, so it goes.
            if approved:
                self._withdraw_approval_notices(execution_id, trigger_context.user_email)
            self._notify_status_not_changed(
                trigger_context, target_status, str(e), trigger_context.user_email,
                'requesterNotApplied', {'reason': str(e)}, error=e,
                description=(
                    f"The review of your contract was decided, but the contract was not "
                    f"set to '{target_status}': {e}"
                ),
            )
            return
        logger.info(
            "Data contract %s moved to '%s' after its review was decided",
            contract_id, target_status,
        )

    # Notification templates that tell the requester their request was approved
    _APPROVAL_NOTICE_TEMPLATES = (
        'request_approved', 'product_approved', 'status_change_approved',
    )

    def _withdraw_approval_notices(self, execution_id: Optional[str], recipient: Optional[str]) -> int:
        """Delete the "approved" notices this run sent ``recipient``.

        Used when the approved status change was refused afterwards (e.g. by a
        status gate): the requester then gets only the "not applied" notice
        instead of two that contradict each other. Runs recorded before the
        notification steps kept their notice ids have nothing to withdraw.
        """
        if not execution_id or not recipient:
            return 0
        from src.db_models.notifications import NotificationDb
        from src.db_models.process_workflows import WorkflowStepExecutionDb

        ids = []
        runs = (
            self._db.query(WorkflowStepExecutionDb)
            .filter(WorkflowStepExecutionDb.execution_id == execution_id)
            .filter(WorkflowStepExecutionDb.passed.is_(True))
            .all()
        )
        for run in runs:
            try:
                data = json.loads(run.result_data) if isinstance(run.result_data, str) else run.result_data
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(data, dict) or data.get('template') not in self._APPROVAL_NOTICE_TEMPLATES:
                continue
            ids.extend(
                notice.get('id') for notice in data.get('notices') or []
                if isinstance(notice, dict) and notice.get('recipient') == recipient and notice.get('id')
            )
        if not ids:
            return 0
        removed = (
            self._db.query(NotificationDb)
            .filter(NotificationDb.id.in_(ids))
            .delete(synchronize_session=False)
        )
        self._db.commit()
        logger.info("Withdrew %d approval notice(s) of execution %s", removed, execution_id)
        return removed

    @staticmethod
    def _coded_error_i18n(error: Optional[Exception]) -> Dict[str, Any]:
        """``data.i18n`` entries for the reason a status change was refused.

        A refusal the app raises with a code (a blocking gate, a gate that
        couldn't be evaluated, an invalid transition) is sent as
        ``error = {code, message, params}``, so the bell can show the reason in
        the user's language the same way the status change dialogs do. Any
        other error keeps only its English text in ``params.reason``.
        """
        from src.common.api_errors import CodedValueError

        if not isinstance(error, CodedValueError):
            return {}
        return {'error': {
            'code': error.code, 'message': str(error), 'params': error.params or {},
        }}

    def _notify_status_not_changed(
        self,
        trigger_context: TriggerContext,
        target_status: str,
        reason: str,
        responded_by: Optional[str],
        description_key: str,
        params: Dict[str, str],
        error: Optional[Exception] = None,
        description: Optional[str] = None,
    ) -> None:
        """Warn ``responded_by`` that a review decision didn't change the contract.

        The English texts are stored; ``data.i18n`` carries the keys of the
        frontend's ``notifications`` namespace so the bell can translate them,
        the namespace of the contract status labels, and the coded error of a
        refused transition (see ``_coded_error_i18n``).
        """
        if not responded_by:
            return
        from uuid import uuid4
        from src.models.notifications import Notification, NotificationType
        from src.repositories.notification_repository import notification_repo

        notification_repo.create(db=self._db, obj_in=Notification(
            id=str(uuid4()),
            created_at=utc_now(),
            type=NotificationType.WARNING,
            title="Contract status not changed",
            subtitle=trigger_context.entity_name or trigger_context.entity_id,
            description=description or (
                f"Your review decision was recorded, but the contract was not set to "
                f"'{target_status}': {reason}"
            ),
            recipient=responded_by,
            can_delete=True,
            data={'i18n': {
                'title': 'notifications:contractStatusNotChanged.title',
                'description': f'notifications:contractStatusNotChanged.{description_key}',
                'params': {'toStatus': target_status, **params},
                'statusNamespace': 'data-contracts',
                **self._coded_error_i18n(error),
            }},
        ))
        self._db.commit()

    def _handle_workflow_completion(
        self,
        trigger_context: Optional[TriggerContext],
        workflow: ProcessWorkflow,
        succeeded: bool,
        responded_by: Optional[str] = None,
        approved: Optional[bool] = None,
        execution_id: Optional[str] = None,
        clarified: bool = False,
    ) -> None:
        """Handle entity status updates when a workflow completes.
        
        Based on the trigger type and entity type, update the entity's status
        to reflect the workflow outcome (e.g., asset -> "active" on approval).
        """
        if not trigger_context:
            return
        
        entity_type = trigger_context.entity_type
        entity_id = trigger_context.entity_id
        trigger_type = workflow.trigger.type if workflow.trigger else None
        
        if not entity_type or not entity_id or not trigger_type:
            return
        
        # A clarification is "no decision yet": the entity keeps its status and
        # only the notification goes out. The requests that have a state of
        # their own (_CLARIFICATION_CLOSES_REQUEST) still end it below: a status
        # change request is closed ('workflow_clarified'), a metric view change
        # request goes back to a draft; neither is recorded as rejected.
        if clarified and not _clarification_closes_request(entity_type, trigger_type):
            return

        try:
            # Handle asset review completion (covers former dataset reviews)
            if entity_type in ('asset', 'dataset') and trigger_type in ('on_request_review', 'ON_REQUEST_REVIEW'):
                from src.repositories.assets_repository import asset_repo
                db_asset = asset_repo.get(db=self._db, id=entity_id)
                if db_asset:
                    # Publish on approval, back to the first draft stage on
                    # rejection, as the asset's lifecycle stage group allows
                    from src.controller.lifecycle_service import lifecycle_service
                    action = 'publish' if succeeded else 'reject'
                    try:
                        target = lifecycle_service.resolve_action(
                            self._db, 'asset', db_asset, action,
                        )
                    except ValueError as e:
                        logger.warning(
                            "Asset %s review %s: its lifecycle has no such move from '%s' (%s)",
                            entity_id, 'approved' if succeeded else 'rejected',
                            db_asset.status, e,
                        )
                    else:
                        db_asset.status = target
                        logger.info("Asset %s status set to '%s' after the review", entity_id,
                                    target)
                        self._db.commit()
                        from src.common.search_live_index import reindex_asset
                        reindex_asset(db_asset)
                    
            # Data contract deploy request decided by an approver: record it in
            # the change log, as the legacy handle-deploy flow does. A
            # workflow without an approval step decides nothing, so nothing is
            # recorded. The contract status is left alone: the lifecycle has no
            # "deployed" status, and an approval doesn't deploy anything.
            elif (entity_type == 'data_contract'
                  and trigger_type in ('on_request_deploy', 'ON_REQUEST_DEPLOY')
                  and approved is not None):
                from src.controller.change_log_manager import change_log_manager
                # The approver's choice, not the run's outcome: a later step
                # (e.g. a notification) can fail after an approval.
                decision = 'approve' if approved else 'deny'
                change_log_manager.log_change_with_details(
                    self._db,
                    entity_type='data_contract',
                    entity_id=entity_id,
                    action=f'deploy_{decision}',
                    username=responded_by,
                    details={
                        'approver_email': responded_by,
                        'decision': decision,
                        'workflow': workflow.name,
                        'requester_email': trigger_context.user_email,
                        'summary': f"Deploy request {'approved' if approved else 'denied'} "
                                   f"via workflow '{workflow.name}'",
                    },
                )
                self._db.commit()
                    
            # Data contract review decided by an approver: approve the contract,
            # or return it to draft, as the contract page's approve / reject
            # endpoints do. A workflow without an approval step decides nothing.
            elif (entity_type == 'data_contract'
                  and trigger_type in ('on_request_review', 'ON_REQUEST_REVIEW')
                  and approved is not None):
                self._apply_contract_review_decision(
                    trigger_context, entity_id, approved, responded_by,
                    execution_id=execution_id,
                )
                    
            # Metric view definition change request decided: record the
            # decision and deliver an approved request (#1124)
            elif (entity_type == 'metric_view'
                  and trigger_type in ('on_request_definition_change',
                                       'ON_REQUEST_DEFINITION_CHANGE')):
                from src.controller.metric_view_change_requests_manager import (
                    MetricViewChangeRequestsManager,
                )
                MetricViewChangeRequestsManager(self._db).on_workflow_completed(
                    (trigger_context.entity_data or {}).get('request_id'),
                    approved=approved, responded_by=responded_by, execution_id=execution_id,
                    clarified=clarified,
                )

            # Handle data product activation completion
            elif entity_type == 'data_product' and trigger_type in ('on_request_review', 'ON_REQUEST_REVIEW'):
                self._apply_product_review_outcome(
                    trigger_context, entity_id, succeeded, responded_by,
                    execution_id=execution_id,
                )

            # Approved status change request of a product or contract: apply
            # the requested transition, with the same validation and gates as
            # a direct status change
            elif (entity_type in ('data_product', 'data_contract')
                  and trigger_type in ('on_request_status_change', 'ON_REQUEST_STATUS_CHANGE')):
                approved_request = succeeded if approved is None else approved
                target_status = trigger_context.to_status or (
                    trigger_context.entity_data or {}
                ).get('target_status')
                from src.controller.certified_deprecation_guard import (
                    NO_PENDING_REQUEST, approved_status_change, close_request,
                    request_is_closed, workflow_approval_refusal,
                )
                request_id = (trigger_context.entity_data or {}).get('request_id')
                if approved_request and target_status:
                    # A certified entity is deprecated only by an approver's
                    # decision through handle-approval, not the requester's,
                    # on a request still open (not decided elsewhere, no
                    # transition since); a run without an approval step or a
                    # plain resume doesn't count
                    refusal = workflow_approval_refusal(approved, trigger_context.user_email)
                    if refusal is None and request_id and request_is_closed(
                        self._db, entity_type, entity_id, request_id,
                    ):
                        refusal = NO_PENDING_REQUEST
                    apply = (
                        self._apply_requested_contract_status_change
                        if entity_type == 'data_contract'
                        else self._apply_requested_status_change
                    )
                    with approved_status_change(entity_type, entity_id, refusal):
                        apply(
                            trigger_context, entity_id, target_status, responded_by,
                            execution_id=execution_id,
                        )
                # The run decided the request (approved or rejected): it ends
                # here, so nothing can approve it later
                if request_id and not request_is_closed(
                    self._db, entity_type, entity_id, request_id,
                ):
                    close_request(
                        self._db, entity_type, entity_id, request_id,
                        'workflow_clarified' if clarified else (
                            'workflow_approved' if approved_request else 'workflow_rejected'
                        ),
                        responded_by,
                    )
                    
        except Exception as e:
            logger.error(f"Error updating entity status after workflow completion: {e}", exc_info=True)
            # Don't fail the workflow for status update issues
    
    def _step_fail_flow(self, step: WorkflowStep) -> bool:
        """Whether a failure of this step fails the whole flow.

        ``fail_flow_on_failure: false`` is honoured only on best-effort steps
        (notification, webhook): an approval, gate or script always fails the run
        (#859 review B9). It is read as a boolean, so the string ``"false"`` counts (N7).
        """
        if not is_best_effort_step_type(step.step_type):
            return True
        config = step.config or {}
        if isinstance(config, str):
            try:
                config = json.loads(config)
            except Exception:
                config = {}
        return coerce_flag(config.get("fail_flow_on_failure", True), default=True)

    def _route_after(self, step: WorkflowStep, result: StepResult) -> bool:
        """Whether the run goes on past this step's result.

        A failed best-effort step whose flag is off doesn't fail the run: the result
        is marked ``non_fatal`` and the run continues via its ``on_pass``.
        """
        if result.passed:
            return True
        if is_conditional_step_type(step.step_type) or self._step_fail_flow(step):
            return False
        result.non_fatal = True
        logger.warning(
            f"Step '{step.step_id}' failed but is non-fatal "
            f"(fail_flow_on_failure=false); continuing. Error: {result.error}"
        )
        return True

    # A reviewed product goes active through the lifecycle steps it still
    # needs (lifecycle_service.review_activation_steps), or back to its reject
    # stage; each step is a transition_status call.

    def _apply_product_review_outcome(
        self,
        trigger_context: TriggerContext,
        product_id: str,
        succeeded: bool,
        responded_by: Optional[str],
        execution_id: Optional[str] = None,
    ) -> None:
        """Activate a reviewed data product, or return it to draft.

        The outcome is the run's, as before: a succeeded review activates the
        product, any other ending returns it to draft. Each status step goes
        through ``transition_status``, so the lifecycle rules and the
        before_status_change gates apply to each step as for a change from the
        product page. on_status_change fires once for the whole change (e.g.
        under_review -> active), not once per step, so a workflow on an
        intermediate step (approved -> active, like the default Data Product
        Publish Approval) doesn't start a second approval for a product its
        review just activated. A product that is no longer in review (changed
        meanwhile) is left alone. If a step is refused (e.g. a gate blocks),
        the product stays where it got to (the trigger fires for the part that
        was applied) and the requester is told, since the workflow has
        already ended.
        """
        from src.common.app_state import get_app_state_manager
        from src.controller.data_products_manager import DataProductsManager
        from src.common.search_live_index import reindex_product
        from src.db_models.data_products import DataProductDb

        product = self._db.get(DataProductDb, product_id)
        if product is None:
            return
        from src.controller.lifecycle_service import lifecycle_service

        current_status = (product.status or 'draft').lower()
        # In review (a review-category stage): walk to an active stage, or move to
        # the reject action's stage; by Stage Category, so custom groups work too
        in_review = lifecycle_service.category_of(self._db, 'data_product', product) == 'review'
        steps = None
        if in_review and succeeded:
            steps = lifecycle_service.review_activation_steps(self._db, 'data_product', product)
        elif in_review:
            try:
                steps = [lifecycle_service.resolve_action(
                    self._db, 'data_product', product, 'reject',
                )]
            except ValueError:
                steps = None
        target_status = steps[-1] if steps else ('active' if succeeded else 'draft')
        if not steps:
            logger.warning(
                "Review outcome of data product %s not applied: it is no longer in review "
                "(status '%s')",
                product_id, current_status,
            )
            return

        manager = DataProductsManager(
            db=self._db, notifications_manager=get_app_state_manager('notifications_manager'),
        )
        search_manager = get_app_state_manager('search_manager')
        if search_manager:
            manager.set_search_manager(search_manager)
        applied: List[str] = []
        try:
            self._run_product_review_steps(
                manager, trigger_context, product_id, steps, target_status, responded_by, applied,
            )
        except _ReviewStepRefused:
            # The requester was told the change wasn't applied; an "approved"
            # notice of this run would contradict it, so it goes.
            if succeeded:
                self._withdraw_approval_notices(execution_id, trigger_context.user_email)
        except SQLAlchemyError:
            # The steps before the failed one are committed; the session must
            # be usable again to fire their trigger below
            self._db.rollback()
            raise
        finally:
            # Also after an unexpected error, for the steps already applied
            reached_status = applied[-1] if applied else current_status
            if reached_status != current_status:
                manager.fire_status_change_trigger(
                    product_id, product.name, current_status, reached_status, responded_by,
                )
                # Keep the search entry in step with the status written above
                reindex_product(product, self._db)
        if reached_status == target_status:
            logger.info(
                "Data product %s moved to '%s' after its review",
                product_id, target_status,
            )

    def _run_product_review_steps(
        self,
        manager,
        trigger_context: TriggerContext,
        product_id: str,
        steps: List[str],
        target_status: str,
        responded_by: Optional[str],
        applied: List[str],
    ) -> None:
        """Apply the review's lifecycle steps without per-step triggers.

        Each applied step is appended to ``applied``. Raises
        ``_ReviewStepRefused`` when a step is refused, after telling the
        requester and the approver.
        """
        for step in steps:
            try:
                manager.transition_status(
                    product_id, step, responded_by, fire_status_change_trigger=False,
                )
                applied.append(step)
            except ValueError as e:
                logger.warning(
                    "Review outcome of data product %s: the change to '%s' was refused: %s",
                    product_id, step, e,
                )
                self._notify_status_change_not_applied(
                    trigger_context, product_id,
                    f"The review of the data product was decided, but the change to "
                    f"'{target_status}' could not be applied: {e}",
                    recipients=[trigger_context.user_email, responded_by],
                    description_key='reviewNotApplied',
                    params={'toStatus': target_status, 'reason': str(e)},
                    error=e,
                )
                raise _ReviewStepRefused() from e

    def _apply_requested_status_change(
        self,
        trigger_context: TriggerContext,
        product_id: str,
        target_status: str,
        responded_by: Optional[str],
        execution_id: Optional[str] = None,
    ) -> None:
        """Apply an approved status change request to a data product.

        Uses the app's notifications and search managers, so subscribers are
        notified and the search index is updated as for a direct status
        change. The request is applied only while the product still has the
        status it was made from: if the status changed meanwhile, the approval
        was about a different situation, so nothing is applied and the
        requester and approver are told. A product that already has the
        requested status (e.g. the completion ran twice) is left as is. If the
        transition is refused (e.g. a before_status_change gate blocks), the
        requester is told, since the workflow has already reported the request
        as approved.
        """
        from src.common.app_state import get_app_state_manager
        from src.controller.data_products_manager import DataProductsManager
        from src.db_models.data_products import DataProductDb

        product = self._db.get(DataProductDb, product_id)
        if product is None:
            logger.warning(
                "Approved status change of data product %s: the product no longer exists",
                product_id,
            )
            return
        current_status = (product.status or '').lower()
        if current_status == target_status.lower():
            logger.info(
                "Data product %s already has status '%s'; approved status change not reapplied",
                product_id, target_status,
            )
            return
        if self._requested_status_changed(
            trigger_context, product_id, current_status, target_status, responded_by,
            execution_id,
        ):
            return

        manager = DataProductsManager(
            db=self._db, notifications_manager=get_app_state_manager('notifications_manager'),
        )
        search_manager = get_app_state_manager('search_manager')
        if search_manager:
            manager.set_search_manager(search_manager)
        from src.controller.lifecycle_fields import audit_approved_lifecycle_change

        request_id, deprecation = self._requested_deprecation(
            trigger_context, 'data_product', product_id, target_status,
        )
        try:
            manager.transition_status(
                product_id, target_status, responded_by, deprecation=deprecation,
            )
        except ValueError as e:
            logger.warning(
                "Approved status change of data product %s to '%s' could not be applied: %s",
                product_id, target_status, e,
            )
            self._withdraw_approval_notices(execution_id, trigger_context.user_email)
            self._notify_status_change_not_applied(
                trigger_context, product_id,
                f"Your request to change the status to '{target_status}' was approved, "
                f"but the change could not be applied: {e}",
                recipients=[trigger_context.user_email],
                description_key='refused',
                params={'toStatus': target_status, 'reason': str(e)},
                error=e,
            )
            return
        audit_approved_lifecycle_change(
            self._db, 'data_product', product_id, current_status, target_status,
            request_id, responded_by,
        )
        logger.info(
            "Data product %s moved to '%s' after its status change request was approved",
            product_id, target_status,
        )

    def _requested_deprecation(
        self,
        trigger_context: TriggerContext,
        entity_type: str,
        entity_id: str,
        target_status: str,
    ) -> Tuple[Optional[str], 'DeprecationDetails']:
        """Id of the approved request and the deprecation it asked for.

        A requested deprecation uses the request's justification as its
        reason, as handle-status-change does, and its sunset date and
        replacement when the requester gave them. They come from the run's
        payload, which carries the request's id: a run that completes at once
        (no approval step) does so before the request's change log entry is
        written, so only that request's own entry fills what the payload
        lacks, never an earlier request's. A payload without an id (a run
        started before requests had one) falls back to the latest request.
        """
        from src.controller.lifecycle_fields import (
            DeprecationDetails, deprecation_details_from_strings, requested_deprecation,
        )

        entity_data = trigger_context.entity_data or {}
        request_id, logged = requested_deprecation(
            self._db, entity_type, entity_id, target_status,
            request_id=entity_data.get('request_id') or None,
        )
        justification = entity_data.get('justification') or logged.reason
        sunset_date = entity_data.get('sunset_date') or (
            logged.sunset_date.isoformat() if logged.sunset_date else None
        )
        replacement_id = entity_data.get('replacement_id') or logged.replacement_id
        try:
            deprecation = deprecation_details_from_strings(
                justification, sunset_date, replacement_id,
            )
        except ValueError:
            deprecation = DeprecationDetails(
                reason=justification or None, replacement_id=replacement_id or None,
            )
        return request_id, deprecation

    def _requested_status_changed(
        self,
        trigger_context: TriggerContext,
        entity_id: str,
        current_status: str,
        target_status: str,
        responded_by: Optional[str],
        execution_id: Optional[str],
    ) -> bool:
        """Whether the entity left the status its approved request was made from.

        If so, the approval was about a different situation: nothing is
        applied, this run's "approved" notice is withdrawn, and the requester
        and approver are told.
        """
        requested_from = trigger_context.from_status or (
            trigger_context.entity_data or {}
        ).get('from_status')
        if not requested_from or current_status == requested_from.lower():
            return False
        logger.warning(
            "Approved status change of %s %s from '%s' to '%s' not applied: "
            "its status is now '%s'",
            trigger_context.entity_type, entity_id, requested_from, target_status,
            current_status,
        )
        # The "approved" notice of this run would contradict the one below
        self._withdraw_approval_notices(execution_id, trigger_context.user_email)
        self._notify_status_change_not_applied(
            trigger_context, entity_id,
            f"The request to change the status from '{requested_from}' to "
            f"'{target_status}' was approved, but the status is now "
            f"'{current_status}', so the change was not applied. "
            f"Request it again if it is still needed.",
            recipients=[trigger_context.user_email, responded_by],
            description_key='statusChanged',
            params={
                'fromStatus': requested_from, 'toStatus': target_status,
                'currentStatus': current_status,
            },
        )
        return True

    def _apply_requested_contract_status_change(
        self,
        trigger_context: TriggerContext,
        contract_id: str,
        target_status: str,
        responded_by: Optional[str],
        execution_id: Optional[str] = None,
    ) -> None:
        """Apply an approved status change request to a data contract.

        As ``_apply_requested_status_change`` does for a product: through the
        live ``DataContractsManager.transition_status`` (gates, certified
        guard, on_status_change, search index), only while the contract still
        has the status the request was made from, and a refusal is told to
        the requester.
        """
        from src.controller.data_contracts_manager import get_live_contracts_manager
        from src.db_models.data_contracts import DataContractDb

        contract = self._db.get(DataContractDb, contract_id)
        if contract is None:
            logger.warning(
                "Approved status change of data contract %s: the contract no longer exists",
                contract_id,
            )
            return
        current_status = (contract.status or '').lower()
        target_status = target_status.lower()
        if current_status == target_status:
            logger.info(
                "Data contract %s already has status '%s'; approved status change "
                "not reapplied", contract_id, target_status,
            )
            return
        if self._requested_status_changed(
            trigger_context, contract_id, current_status, target_status, responded_by,
            execution_id,
        ):
            return
        from src.controller.lifecycle_fields import audit_approved_lifecycle_change

        request_id, deprecation = self._requested_deprecation(
            trigger_context, 'data_contract', contract_id, target_status,
        )
        try:
            get_live_contracts_manager().transition_status(
                db=self._db, contract_id=contract_id, new_status=target_status,
                current_user=responded_by, deprecation=deprecation,
            )
        except ValueError as e:
            logger.warning(
                "Approved status change of data contract %s to '%s' could not be "
                "applied: %s", contract_id, target_status, e,
            )
            self._withdraw_approval_notices(execution_id, trigger_context.user_email)
            self._notify_status_change_not_applied(
                trigger_context, contract_id,
                f"Your request to change the status to '{target_status}' was approved, "
                f"but the change could not be applied: {e}",
                recipients=[trigger_context.user_email],
                description_key='refused',
                params={'toStatus': target_status, 'reason': str(e)},
                error=e,
            )
            return
        audit_approved_lifecycle_change(
            self._db, 'data_contract', contract_id, current_status, target_status,
            request_id, responded_by,
        )
        logger.info(
            "Data contract %s moved to '%s' after its status change request was approved",
            contract_id, target_status,
        )

    def _notify_status_change_not_applied(
        self,
        trigger_context: TriggerContext,
        product_id: str,
        description: str,
        recipients: List[Optional[str]],
        description_key: str,
        params: Dict[str, Any],
        error: Optional[Exception] = None,
    ) -> None:
        """Tell the given people that an approved status change was not applied.

        The English texts are stored; ``data.i18n`` carries the keys of the
        ``notifications`` namespace and their parameters, so the UI can show
        them in the user's language.
        """
        from uuid import uuid4
        from src.models.notifications import Notification, NotificationType
        from src.repositories.notification_repository import notification_repo

        sent = set()
        for recipient in recipients:
            if not recipient or recipient in sent:
                continue
            sent.add(recipient)
            notification_repo.create(db=self._db, obj_in=Notification(
                id=str(uuid4()),
                created_at=utc_now(),
                type=NotificationType.WARNING,
                title="Status change not applied",
                subtitle=trigger_context.entity_name or product_id,
                description=description,
                recipient=recipient,
                can_delete=True,
                data={'i18n': {
                    'title': 'notifications:statusChangeNotApplied.title',
                    'description': f'notifications:statusChangeNotApplied.{description_key}',
                    'params': params,
                    'statusNamespace': (
                        'data-contracts' if trigger_context.entity_type == 'data_contract'
                        else 'data-products'
                    ),
                    **self._coded_error_i18n(error),
                }},
            ))
        if sent:
            self._db.commit()

    def _execute_step(self, step: WorkflowStep, context: StepContext) -> StepResult:
        """Execute a single step."""
        step_type = step.step_type.value if hasattr(step.step_type, 'value') else step.step_type
        handler_class = self.HANDLERS.get(step_type)
        
        if not handler_class:
            return StepResult(passed=False, error=f"Unknown step type: {step_type}")
        
        refusal = update_gate_step_refusal(step_type, context)
        if refusal is not None:
            return refusal

        try:
            # Handle config - may be a JSON string from DB or already a dict
            config = step.config or {}
            if isinstance(config, str):
                try:
                    config = json.loads(config)
                except json.JSONDecodeError:
                    config = {}
            
            handler = handler_class(self._db, config)
            context.step_id = step.step_id
            return handler.execute(context)
        except Exception as e:
            logger.exception(f"Step execution failed: {e}")
            return StepResult(passed=False, error=str(e))

    def _db_to_model(self, db_execution: WorkflowExecutionDb, workflow_name: str) -> WorkflowExecution:
        """Convert database execution to model."""
        trigger_context = None
        if db_execution.trigger_context:
            try:
                tc_data = json.loads(db_execution.trigger_context)
                trigger_context = TriggerContext(**tc_data)
            except (ValueError, TypeError):
                pass
        
        step_executions = []
        for se in db_execution.step_executions:
            step_executions.append(WorkflowStepExecutionResult(
                id=se.id,
                step_id=se.step_id,
                step_key=se.step_key,
                step_name=se.step_name,
                status=StepExecutionStatus(se.status),
                passed=se.passed,
                result_data=public_result_data(se.result_data),
                error_message=se.error_message,
                message=se.message,
                duration_ms=se.duration_ms,
                started_at=se.started_at,
                finished_at=se.finished_at,
            ))
        
        return WorkflowExecution(
            id=db_execution.id,
            workflow_id=db_execution.workflow_id,
            trigger_context=trigger_context,
            status=ExecutionStatus(db_execution.status),
            current_step_id=db_execution.current_step_id,
            success_count=db_execution.success_count,
            failure_count=db_execution.failure_count,
            error_message=db_execution.error_message,
            started_at=db_execution.started_at,
            finished_at=db_execution.finished_at,
            triggered_by=db_execution.triggered_by,
            step_executions=step_executions,
            workflow_name=workflow_name,
            entity_type=trigger_context.entity_type if trigger_context else None,
            entity_id=trigger_context.entity_id if trigger_context else None,
            entity_name=trigger_context.entity_name if trigger_context else None,
        )

