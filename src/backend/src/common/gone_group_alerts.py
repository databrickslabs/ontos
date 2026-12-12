"""Tell the admins when a workflow step's approver group is gone (#1789, #1990).

A stored group principal carries the group's workspace id (``group_principals``).
When the workspace answers NotFound for that id, the group was deleted: the step's
approvals reach nobody (fail closed, so a group created later under the same name
doesn't inherit them) and wait until an admin reassigns them. Lars decided on #1990
that this must not stay silent: the admins are told.

For every workflow step whose principals carry the id, and every step with pending
approvals addressed to it:

- a bell notification to the admins (the app role ``Admin``), with the workflow, the
  step, the group's name and its stored id, linking to the workflow;
- an audit entry (``process-workflows`` / ``APPROVER_GROUP_GONE``) saying the step's
  group is gone and its pending approvals need reassigning.

Each (workflow, step, group id) is alerted once: the alert notification's id is
derived from it (so two processes can't both insert it), and an existing alert (in any
state) or audit entry for it means it was alerted. Neither repeats on every request
that checks the group, nor after a restart.

``GroupDirectory`` calls ``report_gone_group`` when it reads a NotFound for an id (at
most once per ``FAILURE_TTL_SECONDS`` and group per process, as it caches the
answer). The alert is written in its own session, so a request that is refused (and
rolled back) doesn't take it along, and on a daemon thread, so the request doesn't
wait for it (nor does the app's shutdown).
"""

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.exc import IntegrityError

from src.common.group_principals import (
    GROUP_PRINCIPAL_PREFIX, PRINCIPAL_CONFIG_KEYS, parse_group_principal,
)
from src.common.logging import get_logger

logger = get_logger(__name__)

ALERT_ACTION_TYPE = 'workflow_group_gone'
AUDIT_FEATURE = 'process-workflows'
AUDIT_ACTION = 'APPROVER_GROUP_GONE'
AUDIT_USERNAME = 'system'
# The alert notification's id is uuid5(<this>, '<workflow id>|<step id>|<group id>')
_ALERT_ID_NAMESPACE = uuid.UUID('6f1d5a0e-9b4c-4e8f-a1d2-19900000a1e7')

TITLE_KEY = 'notifications:workflowGroupGone.title'
DESCRIPTION_KEY = 'notifications:workflowGroupGone.description'
TITLE = 'Approver group no longer in the workspace'
DESCRIPTION = (
    'Workflow "{workflow}", step "{step}": the group "{group}" (id {groupId}) no longer '
    'exists in the workspace. Its pending approvals reach nobody and need reassigning: '
    'change the step\'s approvers, then decide or restart the waiting requests.'
)

# A group id fully alerted is not looked up again for this long (in this process):
# the directory reports a gone id again every time its cached answer expires
RECHECK_SECONDS = 3600.0


@dataclass
class GoneStepGroup:
    """One workflow step whose approver group is gone."""

    workflow_id: str
    step_id: str
    group_id: str
    group_name: str
    workflow_name: Optional[str] = None
    step_name: Optional[str] = None
    # Pending approvals of the step addressed to the group
    pending_approvals: int = 0
    # Where it was found: 'config' (the step's principals) and/or 'approvals'
    sources: List[str] = field(default_factory=list)

    @property
    def key(self) -> Tuple[str, str, str]:
        return (self.workflow_id, self.step_id, self.group_id)

    @property
    def alert_id(self) -> str:
        return str(uuid.uuid5(_ALERT_ID_NAMESPACE, '|'.join(self.key)))


def _decode_group_name(name: str) -> str:
    # The designer escapes a group name's ``,`` as ``%2C`` (see workflow_executor)
    from src.common.workflow_executor import _decode_group_name as decode

    return decode(name)


def _refs_with_id(spec: Any, group_id: str) -> List[str]:
    """Names (decoded) of the ``group:`` principals in ``spec`` that carry ``group_id``.

    ``spec`` is the comma-separated text the designer writes, or a list of such."""
    if isinstance(spec, (list, tuple)):
        return [name for part in spec for name in _refs_with_id(part, group_id)]
    if not isinstance(spec, str) or GROUP_PRINCIPAL_PREFIX not in spec:
        return []
    out = []
    for segment in spec.split(','):
        ref = parse_group_principal(segment)
        if ref is not None and ref.group_id == group_id:
            out.append(_decode_group_name(ref.name).strip())
    return out


def _json(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or '{}')
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def alert_texts(item: GoneStepGroup) -> Tuple[str, str, Dict[str, Any]]:
    """The English title and description of the alert, and its ``data`` (i18n keys)."""
    from src.common.notification_i18n import notification_i18n_data

    params = {
        'workflow': item.workflow_name or item.workflow_id,
        'step': item.step_name or item.step_id,
        'group': item.group_name,
        'groupId': item.group_id,
    }
    return TITLE, DESCRIPTION.format(**params), notification_i18n_data(
        TITLE_KEY, DESCRIPTION_KEY, **params,
    )


class GoneGroupAlerts:
    """Finds the steps of a gone group id and alerts the admins, once per step and group."""

    def __init__(
        self,
        session_factory: Optional[Callable[[], Any]] = None,
        *,
        recheck_seconds: float = RECHECK_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session_factory = session_factory
        self._recheck_seconds = recheck_seconds
        self._clock = clock
        self._lock = threading.Lock()
        # group id -> until when it isn't looked up again
        self._checked_until: Dict[str, float] = {}

    def _sessions(self) -> Optional[Callable[[], Any]]:
        if self._session_factory is not None:
            return self._session_factory
        from src.common.database import get_session_factory

        return get_session_factory()

    def report(self, group_id: str) -> List[GoneStepGroup]:
        """Alert the admins about the steps of the gone group ``group_id`` not alerted
        yet; returns those alerted now. Never raises."""
        gid = str(group_id or '').strip()
        if not gid:
            return []
        # One report per group at a time, and none while its steps were all alerted
        # recently. A group no step uses yet is looked up again on its next report.
        with self._lock:
            if self._checked_until.get(gid, 0.0) > self._clock():
                return []
            self._checked_until[gid] = float('inf')
        found = False
        try:
            alerted, found = self._report(gid)
            return alerted
        except Exception:
            logger.error("Could not alert the admins about gone group id %s", gid, exc_info=True)
            return []
        finally:
            with self._lock:
                if found:
                    self._checked_until[gid] = self._clock() + self._recheck_seconds
                else:
                    # Tried again when the directory next reports it
                    self._checked_until.pop(gid, None)

    def _report(self, group_id: str) -> Tuple[List[GoneStepGroup], bool]:
        factory = self._sessions()
        if factory is None:
            logger.error("Gone group id %s not alerted: no database session", group_id)
            raise RuntimeError('no session factory')
        alerted: List[GoneStepGroup] = []
        with factory() as db:
            items = find_gone_step_groups(db, group_id)
            if not items:
                logger.info("Gone group id %s: no workflow step uses it", group_id)
                return [], False
            done = _audited_keys(db, group_id)
            for item in items:
                if item.key in done or _alert_exists(db, item):
                    continue
                try:
                    _create_alert_notification(db, item)
                    db.commit()
                except IntegrityError:
                    # Another process inserted the same alert first
                    db.rollback()
                    continue
                alerted.append(item)
        for item in alerted:
            _write_audit(item, factory)
            logger.warning(
                "Workflow %s step %s: approver group %s (id %s) is gone; %d pending "
                "approval(s) need reassigning. The admins were notified.",
                item.workflow_id, item.step_id, item.group_name, item.group_id,
                item.pending_approvals,
            )
        return alerted, True


def find_gone_step_groups(db: Any, group_id: str) -> List[GoneStepGroup]:
    """The workflow steps that address the group of ``group_id``: through their
    principals (``approvers``, ``recipients``, ...), or through pending approvals."""
    from src.db_models.notifications import NotificationDb
    from src.db_models.process_workflows import ProcessWorkflowDb, WorkflowStepDb

    from src.db_models.process_workflows import WorkflowExecutionDb

    # A prefilter (``1001`` also matches ``10011``): the principals are parsed below
    marker = f';id={group_id}'
    found: Dict[Tuple[str, str], GoneStepGroup] = {}

    rows = (
        db.query(WorkflowStepDb, ProcessWorkflowDb.name)
        .join(ProcessWorkflowDb, ProcessWorkflowDb.id == WorkflowStepDb.workflow_id)
        .filter(WorkflowStepDb.config.contains(marker, autoescape=True))
        .all()
    )
    for step, workflow_name in rows:
        config = _json(step.config)
        names: List[str] = []
        for key in PRINCIPAL_CONFIG_KEYS:
            names.extend(_refs_with_id(config.get(key), group_id))
        if not names:
            continue
        found[(str(step.workflow_id), str(step.step_id))] = GoneStepGroup(
            workflow_id=str(step.workflow_id), step_id=str(step.step_id), group_id=group_id,
            group_name=names[0], workflow_name=workflow_name, step_name=step.name,
            sources=['config'],
        )

    # Pending approvals addressed to the group (also of a step changed since): not
    # decided, and their execution still waits at that step
    approvals = (
        db.query(NotificationDb)
        .filter(NotificationDb.action_type == 'workflow_approval')
        .filter(NotificationDb.recipient.contains(marker, autoescape=True))
        .all()
    )
    waiting: Dict[str, Optional[str]] = {}
    execution_ids = {
        str(_json(row.action_payload).get('execution_id') or '') for row in approvals
    } - {''}
    if execution_ids:
        waiting = {
            str(execution_id): current_step_id
            for execution_id, current_step_id in db.query(
                WorkflowExecutionDb.id, WorkflowExecutionDb.current_step_id,
            ).filter(
                WorkflowExecutionDb.id.in_(execution_ids),
                WorkflowExecutionDb.status == 'paused',
            ).all()
        }
    for row in approvals:
        ref = parse_group_principal(row.recipient)
        if ref is None or ref.group_id != group_id:
            continue
        payload = _json(row.action_payload)
        if payload.get('handled') is True or payload.get('completed') is True:
            continue
        workflow_id = str(payload.get('workflow_id') or '')
        step_id = str(payload.get('step_id') or '')
        execution_id = str(payload.get('execution_id') or '')
        if not workflow_id or not step_id or execution_id not in waiting:
            continue
        if waiting[execution_id] not in (None, step_id):
            # An earlier round: the execution waits at another step now
            continue
        item = found.get((workflow_id, step_id))
        if item is None:
            item = GoneStepGroup(
                workflow_id=workflow_id, step_id=step_id, group_id=group_id,
                group_name=_decode_group_name(ref.name).strip(),
                workflow_name=payload.get('workflow_name'),
            )
            found[(workflow_id, step_id)] = item
        if 'approvals' not in item.sources:
            item.sources.append('approvals')
        item.pending_approvals += 1

    # A step known only from its approvals: its name, if the step still exists
    for item in found.values():
        if item.step_name is None:
            step = (
                db.query(WorkflowStepDb)
                .filter(WorkflowStepDb.workflow_id == item.workflow_id,
                        WorkflowStepDb.step_id == item.step_id)
                .first()
            )
            item.step_name = step.name if step is not None else None
    return sorted(found.values(), key=lambda i: (i.workflow_name or '', i.step_id))


def _alert_exists(db: Any, item: GoneStepGroup) -> bool:
    """Whether the step's alert notification exists (in any state)."""
    from src.db_models.notifications import NotificationDb

    return db.query(NotificationDb.id).filter(NotificationDb.id == item.alert_id).first() is not None


def _audited_keys(db: Any, group_id: str) -> set:
    """(workflow, step, group id) with an audit entry for the gone group: alerted
    before, even when the admins deleted the notification since."""
    from sqlalchemy import String, cast

    from src.db_models.audit_log import AuditLogDb

    done = set()
    entries = (
        db.query(AuditLogDb.details)
        .filter(AuditLogDb.feature == AUDIT_FEATURE, AuditLogDb.action == AUDIT_ACTION)
        # A prefilter on the id; the details are read below
        .filter(cast(AuditLogDb.details, String).contains(group_id, autoescape=True))
        .all()
    )
    for (details,) in entries:
        details = _json(details)
        if details.get('group_id') == group_id:
            done.add((str(details.get('workflow_id')), str(details.get('step_id')), group_id))
    return done


def _admin_role(db: Any) -> Tuple[str, Optional[str]]:
    """The admins' app role: (name, id). The role named ``Admin``, else a role flagged
    ``is_admin``; without either, the name ``Admin`` (as the other admin notifications
    address it)."""
    from src.db_models.settings import AppRoleDb

    role = db.query(AppRoleDb).filter(AppRoleDb.name == 'Admin').first()
    if role is None:
        role = (
            db.query(AppRoleDb).filter(AppRoleDb.is_admin == True)  # noqa: E712
            .order_by(AppRoleDb.name).first()
        )
    if role is None:
        return 'Admin', None
    return role.name, str(role.id)


def _create_alert_notification(db: Any, item: GoneStepGroup) -> None:
    from src.common.timestamps import utc_now
    from src.models.notifications import Notification, NotificationType
    from src.repositories.notification_repository import notification_repo

    title, description, data = alert_texts(item)
    role_name, role_id = _admin_role(db)
    notification_repo.create(db=db, obj_in=Notification(
        id=item.alert_id,
        created_at=utc_now(),
        type=NotificationType.WARNING,
        title=title,
        description=description,
        link=f'/workflows/{item.workflow_id}',
        # The admins' role, by id when it exists
        recipient=role_name,
        recipient_role_id=role_id,
        action_type=ALERT_ACTION_TYPE,
        action_payload={
            'workflow_id': item.workflow_id,
            'workflow_name': item.workflow_name,
            'step_id': item.step_id,
            'step_name': item.step_name,
            'group_name': item.group_name,
            'group_id': item.group_id,
            'pending_approvals': item.pending_approvals,
        },
        can_delete=True,
        read=False,
        data=data,
    ))


def _write_audit(item: GoneStepGroup, session_factory: Callable[[], Any]) -> None:
    from src.controller.audit_manager import log_system_action

    try:
        log_system_action(
            username=AUDIT_USERNAME,
            feature=AUDIT_FEATURE,
            action=AUDIT_ACTION,
            success=False,
            details={
                'message': (
                    f'The approver group "{item.group_name}" (id {item.group_id}) of step '
                    f'"{item.step_name or item.step_id}" in workflow '
                    f'"{item.workflow_name or item.workflow_id}" is no longer in the '
                    'workspace: its pending approvals need reassigning.'
                ),
                'workflow_id': item.workflow_id,
                'workflow_name': item.workflow_name,
                'step_id': item.step_id,
                'step_name': item.step_name,
                'group_name': item.group_name,
                'group_id': item.group_id,
                'pending_approvals': item.pending_approvals,
                'found_in': list(item.sources),
            },
            session_factory=session_factory,
        )
    except Exception:
        logger.error("Could not audit the gone group of step %s", item.step_id, exc_info=True)


# ----- the app's alerts ------------------------------------------------------

_alerts: Optional[GoneGroupAlerts] = None
_alerts_lock = threading.Lock()


def get_gone_group_alerts() -> GoneGroupAlerts:
    global _alerts
    with _alerts_lock:
        if _alerts is None:
            _alerts = GoneGroupAlerts()
        return _alerts


def set_gone_group_alerts(alerts: Optional[GoneGroupAlerts]) -> None:
    """Replace the app's alerts (tests); ``None`` builds new ones on next use."""
    global _alerts
    with _alerts_lock:
        _alerts = alerts


def report_gone_group(group_id: str) -> threading.Thread:
    """``GroupDirectory``'s hook: alert about ``group_id`` on a daemon thread (the
    directory reports an id at most once per cached answer)."""
    thread = threading.Thread(
        target=get_gone_group_alerts().report, args=(group_id,),
        name='gone-group-alert', daemon=True,
    )
    thread.start()
    return thread
