"""Read access for the pending reviewers of an entity (#1117).

Whoever can decide an open review of an entity can read that entity, even when
the read gate would otherwise deny it (an unpublished data product they don't
own), and sees it in the approvals queue. Entities: ``data_product`` and
``data_contract``. Two facts count, both created by the server, never by the
caller:

* an open asset review (``queued`` / ``in_review``) of the entity whose
  reviewer is the caller and that a workflow's ``create_asset_review`` step
  created. Reviews created through ``POST /api/data-asset-reviews`` take the
  reviewer and the requester from the request body, so they don't count:
  otherwise anyone allowed to create a review could name themselves and read
  any draft.
* a paused workflow execution for the entity, waiting at an approval step,
  that the caller may decide: the same check as ``POST
  /api/workflows/handle-approval`` (recipient, group or role member of the
  step's approval notification; not the requester of an owner approval).
  An approval notification with neither a recipient nor a role is a broadcast
  (everyone may see it) and grants nothing; nor does one whose role can't be
  resolved (deleted, or the roles can't be read), or one already handled.

This only answers "may read"; it never grants a write. It ends when the review
is closed, and for an approver when their approval notification is handled:
when the step is decided, or, on a step that waits for several approvers,
when they have decided. Every check fails closed, and runs in a savepoint so a
failed lookup doesn't abort the caller's transaction.
"""
import json
from typing import Any, Iterable, Optional, Set

from sqlalchemy.orm import Session

from src.common.logging import get_logger

logger = get_logger(__name__)

# Asset-review statuses in which the reviewer can still decide
_OPEN_REVIEW_STATUSES = ('queued', 'in_review')

# Prefix of the asset FQN of an Authority Relation in an asset review
AUTHORITY_RELATION_FQN_PREFIX = 'authority-relation://'

# Prefix of the asset FQN of an app entity in an asset review
_FQN_PREFIXES = {'data_product': 'product:', 'data_contract': 'contract:'}

# Text filters per query: an OR of LIKEs, kept to a size every database plans well
_TEXT_FILTER_CHUNK = 200


def _chunks(values: list, size: int = _TEXT_FILTER_CHUNK):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _identities(user: Any) -> Set[str]:
    values: Iterable[Optional[str]] = (
        getattr(user, 'email', None), getattr(user, 'username', None),
    )
    return {str(v).strip().lower() for v in values if v and str(v).strip()}


def _created_by_workflow(db: Session, review_id: str) -> bool:
    """Whether a ``create_asset_review`` step execution created ``review_id``.

    Only that step type counts: others store request input in their result
    (an approval step keeps the approver's request body).
    """
    return review_id in _created_by_workflow_ids(db, [review_id])


def _created_by_workflow_ids(db: Session, review_ids: Iterable[str]) -> Set[str]:
    """The ids of ``review_ids`` a ``create_asset_review`` step execution created
    (one query for up to ``_TEXT_FILTER_CHUNK`` of them, #1341)."""
    from sqlalchemy import or_

    from src.db_models.process_workflows import WorkflowStepDb, WorkflowStepExecutionDb

    wanted = sorted({str(i) for i in review_ids if i})
    found: Set[str] = set()
    for chunk in _chunks(wanted):
        # The text filter narrows the rows in SQL; the JSON check is the exact one
        rows = db.query(WorkflowStepExecutionDb.result_data).join(
            WorkflowStepDb, WorkflowStepDb.id == WorkflowStepExecutionDb.step_id,
        ).filter(
            WorkflowStepDb.step_type == 'create_asset_review',
            or_(*(WorkflowStepExecutionDb.result_data.contains(json.dumps(i)) for i in chunk)),
        ).all()
        for (raw,) in rows:
            try:
                data = json.loads(raw) if isinstance(raw, str) else raw
            except (TypeError, ValueError):
                continue
            if isinstance(data, dict) and data.get('review_id') in chunk:
                found.add(data['review_id'])
    return found


def _is_open_asset_reviewer(
    db: Session, user: Any, entity_type: str, entity_id: str,
) -> bool:
    """An open, workflow-created asset review of the entity names the caller."""
    return entity_id in _open_asset_reviewer_ids(db, user, entity_type, [entity_id])


def _open_asset_reviewer_ids(
    db: Session, user: Any, entity_type: str, entity_ids: Iterable[str],
) -> Set[str]:
    """The ids of ``entity_ids`` with an open, workflow-created asset review naming
    the caller (one query for all of them)."""
    from sqlalchemy import func
    from src.db_models.data_asset_reviews import DataAssetReviewRequestDb, ReviewedAssetDb

    prefix = _FQN_PREFIXES.get(entity_type)
    identities = _identities(user)
    ids = [str(i) for i in entity_ids if i]
    if not prefix or not identities or not ids:
        return set()
    rows = db.query(DataAssetReviewRequestDb, ReviewedAssetDb.asset_fqn).join(
        ReviewedAssetDb, ReviewedAssetDb.review_request_id == DataAssetReviewRequestDb.id,
    ).filter(
        ReviewedAssetDb.asset_fqn.in_([f"{prefix}{i}" for i in ids]),
        DataAssetReviewRequestDb.status.in_(_OPEN_REVIEW_STATUSES),
        func.lower(DataAssetReviewRequestDb.reviewer_email).in_(identities),
    ).all()
    # A requester never reviews their own request (the workflow step
    # resolves someone else), so such a row can't come from it.
    candidates = [
        (review, fqn[len(prefix):]) for review, fqn in rows
        if (review.requester_email or '').strip().lower() not in identities
    ]
    created = _created_by_workflow_ids(db, [review.id for review, _ in candidates])
    return {entity_id for review, entity_id in candidates if review.id in created}


def _can_decide_pending_approval(
    db: Session, notifications_manager: Any, user: Any, entity_type: str, entity_id: str,
) -> bool:
    """The caller may decide a paused approval of a workflow run for the entity."""
    return entity_id in _decidable_approval_ids(
        db, notifications_manager, user, entity_type, [entity_id],
    )


def _decidable_approval_ids(
    db: Session, notifications_manager: Any, user: Any, entity_type: str,
    entity_ids: Iterable[str],
) -> Set[str]:
    """The ids of ``entity_ids`` with a paused approval the caller may decide.

    ``_assert_caller_authorized_for_execution`` (``for_read``) only considers
    the open approval notifications of the step the run waits at that have a
    recipient or a role, and checks them with the strict
    ``can_user_access_notification``. One query finds the paused runs of all
    the ids, one their approval notifications, and the caller's roles are read
    once (#1341); the check then runs on those for the runs of these entities.
    """
    from sqlalchemy import or_

    from src.db_models.process_workflows import WorkflowExecutionDb, WorkflowStepDb

    ids = {str(i) for i in entity_ids if i}
    if notifications_manager is None or not ids:
        return set()
    # The text filter narrows the candidates in SQL; the JSON check is the exact one.
    # Refreshed: the step a run waits at is read from these rows.
    paused = []
    for chunk in _chunks(sorted(ids)):
        paused += db.query(WorkflowExecutionDb).join(
            WorkflowStepDb,
            (WorkflowStepDb.workflow_id == WorkflowExecutionDb.workflow_id)
            & (WorkflowStepDb.step_id == WorkflowExecutionDb.current_step_id),
        ).filter(
            WorkflowExecutionDb.status == 'paused',
            WorkflowStepDb.step_type == 'approval',
            or_(*(WorkflowExecutionDb.trigger_context.contains(json.dumps(i)) for i in chunk)),
        ).populate_existing().all()
    runs = []
    for execution in paused:
        try:
            context = json.loads(execution.trigger_context or '{}')
        except (TypeError, ValueError):
            continue
        if not isinstance(context, dict):
            continue
        entity_id = context.get('entity_id')
        if context.get('entity_type') != entity_type or entity_id not in ids:
            continue
        runs.append((execution, entity_id))
    if not runs:
        return set()
    notifications = _approval_notifications_by_execution(db, [e.id for e, _ in runs])
    # The runs' workflows (snapshots: one per run) in one query; the per-run checks
    # then find them in the session (``db.get``). Held here: the session keeps only
    # weak references to the rows it loaded.
    from src.db_models.process_workflows import ProcessWorkflowDb
    workflow_ids = sorted({e.workflow_id for e, _ in runs if e.workflow_id})
    workflows = (db.query(ProcessWorkflowDb).filter(ProcessWorkflowDb.id.in_(workflow_ids)).all()
                 if workflow_ids else [])
    # The caller's app roles, read once for all the runs' checks
    with notifications_manager.roles_read_once():
        return _authorized_runs(db, notifications_manager, user, runs, notifications)


def _authorized_runs(db, notifications_manager, user, runs, notifications) -> Set[str]:
    """The entity ids of ``runs`` (execution, entity id) the caller may decide."""
    from fastapi import HTTPException

    from src.routes.workflows_routes import _assert_caller_authorized_for_execution

    found: Set[str] = set()
    for execution, entity_id in runs:
        if entity_id in found:
            continue
        step = execution.current_step_id
        try:
            _assert_caller_authorized_for_execution(
                db=db,
                notifications_manager=notifications_manager,
                execution_id=execution.id,
                user_info=user,
                for_read=True,
                rows=notifications.get(execution.id, []),
                pending_step=step if isinstance(step, str) else None,
            )
            found.add(entity_id)
        except HTTPException:
            continue
    return found


def _approval_notifications_by_execution(db: Session, execution_ids: Iterable[str]):
    """The ``workflow_approval`` notifications of each of ``execution_ids``, by execution
    id (one query for up to ``_TEXT_FILTER_CHUNK`` of them)."""
    from sqlalchemy import or_

    from src.db_models.notifications import NotificationDb

    wanted = sorted({str(i) for i in execution_ids if i})
    by_execution: dict = {}
    for chunk in _chunks(wanted):
        # The text filter narrows the rows in SQL; the payload is checked exactly
        # (``_find_approval_notifications_for_execution``)
        rows = db.query(NotificationDb).filter(
            NotificationDb.action_type == 'workflow_approval',
            or_(*(NotificationDb.action_payload.contains(json.dumps(i)) for i in chunk)),
        ).all()
        for row in rows:
            try:
                payload = row.action_payload
                if isinstance(payload, str):
                    payload = json.loads(payload)
            except (TypeError, ValueError):
                continue
            execution_id = payload.get('execution_id') if isinstance(payload, dict) else None
            if execution_id in chunk:
                by_execution.setdefault(execution_id, []).append(row)
    return by_execution


def pending_reviewer_ids(
    db: Session,
    user: Any,
    entity_type: str,
    entity_ids: Iterable[str],
    notifications_manager: Any = None,
    *,
    raise_errors: bool = False,
) -> Set[str]:
    """``caller_is_pending_reviewer`` for many entities: the ids the caller may
    read as a pending reviewer. Two queries for all the ids, plus the checks of
    the matching rows. Fails closed (empty set), or with ``raise_errors`` lets the
    error through (after its savepoint is rolled back), for a caller that then
    checks each row on its own, so one failing row doesn't hide the batch."""
    ids = [str(i) for i in entity_ids if i]
    if not user or not ids:
        return set()
    try:
        with db.begin_nested():
            found = _open_asset_reviewer_ids(db, user, entity_type, ids)
            rest = [i for i in ids if i not in found]
            if rest:
                found |= _decidable_approval_ids(
                    db, notifications_manager, user, entity_type, rest,
                )
            return found
    except Exception:
        if raise_errors:
            raise
        logger.exception("Batch reviewer access check failed for %s; denying", entity_type)
        return set()


def caller_is_pending_reviewer(
    db: Session,
    user: Any,
    entity_type: str,
    entity_id: str,
    notifications_manager: Any = None,
) -> bool:
    """Whether ``user`` can decide an open review or approval of the entity.

    Without ``notifications_manager`` only the asset-review fact is checked.
    """
    if not user or not entity_id:
        return False
    try:
        # Savepoint: on Postgres a failed statement would otherwise abort the
        # caller's transaction (the approvals queue checks row after row).
        with db.begin_nested():
            if _is_open_asset_reviewer(db, user, entity_type, entity_id):
                return True
            return _can_decide_pending_approval(
                db, notifications_manager, user, entity_type, entity_id,
            )
    except Exception:
        logger.exception("Reviewer access check failed for %s %s; denying", entity_type, entity_id)
        return False


def authority_relation_fqn(relation_id: str) -> str:
    """The asset FQN of an Authority Relation's asset review."""
    return f"{AUTHORITY_RELATION_FQN_PREFIX}{relation_id}"


def authority_relation_id_of(fqns: Iterable[str]) -> Optional[str]:
    """The Authority Relation id when every FQN is an ``authority-relation://`` reference to one AR."""
    fqns = list(fqns)
    if not fqns or not all(f.startswith(AUTHORITY_RELATION_FQN_PREFIX) for f in fqns):
        return None
    ids = {f[len(AUTHORITY_RELATION_FQN_PREFIX):].split('#')[0] for f in fqns}
    return ids.pop() if len(ids) == 1 else None


def caller_is_named_authority_reviewer(db: Session, user: Any, request_id: str) -> bool:
    """Whether ``user`` is a named reviewer of an Authority Relation Asset Review, in any status.

    The reviewer is recorded on the AR's affirmation that ``start_review`` linked to the
    request, and matched like ``submit_review`` matches (a group member counts). Both
    facts are server-created, so the request body can't name a reviewer (R5, #1306).
    It stays true after the reviewer submits, so they can still open their request.
    Read only; fails closed in a savepoint.
    """
    from src.controller.authority_resolution_manager import principal_matches
    from src.db_models.authority_resolution import AuthorityAffirmationDb
    from src.db_models.data_asset_reviews import DataAssetReviewRequestDb, ReviewedAssetDb

    if user is None or not request_id:
        return False
    try:
        with db.begin_nested():
            if db.query(DataAssetReviewRequestDb.id).filter(DataAssetReviewRequestDb.id == request_id).first() is None:
                return False
            ar_assets = db.query(ReviewedAssetDb).filter(
                ReviewedAssetDb.review_request_id == request_id,
                ReviewedAssetDb.asset_fqn.startswith(AUTHORITY_RELATION_FQN_PREFIX),
            ).all()
            for asset in ar_assets:
                relation_id = authority_relation_id_of([asset.asset_fqn])
                if relation_id is None:
                    continue
                affirmations = db.query(AuthorityAffirmationDb).filter(
                    AuthorityAffirmationDb.relation_id == relation_id,
                    AuthorityAffirmationDb.review_request_id == request_id,
                    AuthorityAffirmationDb.is_reviewer.is_(True),
                ).all()
                if any(principal_matches(a.principal, a.principal_type, user) for a in affirmations):
                    return True
            return False
    except Exception:
        logger.exception("Authority reviewer access check failed for request %s; denying", request_id)
        return False
