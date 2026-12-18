"""
Access Grants Manager.

Manages time-limited access grants to assets including:
- Creating and handling access requests
- Managing active grants
- Checking for expiring/expired grants
- Triggering expiry workflows
"""

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.timestamps import utc_now
from src.common.logging import get_logger
from src.db_models.access_grants import (
    AccessGrantDb,
    AccessGrantDurationConfigDb,
    AccessGrantRequestDb,
    AccessGrantRequestStatus,
    AccessGrantStatus,
)
from src.models.access_grants import (
    AccessGrantDurationConfigCreate,
    AccessGrantDurationConfigResponse,
    AccessGrantHandlePayload,
    AccessGrantList,
    AccessGrantRequestCreate,
    AccessGrantRequestList,
    AccessGrantRequestResponse,
    AccessGrantResponse,
    AccessGrantSummary,
    UserAccessGrantsSummary,
)
from src.controller import access_agreements
from src.models.notifications import Notification, NotificationType
from src.repositories.access_grants_repository import (
    access_grant_duration_config_repo,
    access_grant_repo,
    access_grant_request_repo,
)

logger = get_logger(__name__)

# Access levels from the narrowest; an approver may grant the requested one or a narrower one
PERMISSION_ORDER = ('READ', 'WRITE', 'MANAGE')

# The longest grant an admin may give past the request when the entity type has no
# duration config (the Access Grants page's own limit, ``AccessGrantHandlePayload``)
MAX_GRANT_DAYS = 365

# Key of the decision an access workflow's approval step recorded for its request, in the
# step's result (``reconcile_workflow_decisions``)
ACCESS_DECISION_KEY = 'access_decision'
# How far back the reconciliation looks for ended access workflows
RECONCILE_WINDOW = timedelta(days=7)

# What an admin's decision went past, as the audit entry records it (``override``)
OVERRIDE_SELF_APPROVAL = 'self_approval'
OVERRIDE_TERMS = 'terms'


class AccessRequestAlreadyDecidedError(CodedValueError):
    """The access request was decided meanwhile (e.g. on the Access Grants page)."""

    code = 'access_request_already_decided'


class OwnAccessRequestError(CodedValueError):
    """A requester who isn't an admin deciding their own access request."""

    code = 'own_access_request_approval'


class AccessTermsError(CodedValueError):
    """Approval terms that can't be granted for this request."""

    def __init__(self, code: str, message: str, **params):
        super().__init__(message, **params)
        self.code = code


@dataclass
class AccessDecision:
    """A decided request (``decide_request``): what the Access Grants page answers."""

    request: AccessGrantRequestResponse
    grant: Optional[AccessGrantResponse]
    # What an admin went past: ``OVERRIDE_SELF_APPROVAL``, ``OVERRIDE_TERMS``
    overridden: List[str] = field(default_factory=list)


def is_own_request(requester_email: Optional[str], caller_ids: Iterable[Optional[str]]) -> bool:
    """Whether one of the caller's identities (email, username) made the request."""
    requester = (requester_email or '').strip().lower()
    return bool(requester) and requester in {
        (c or '').strip().lower() for c in caller_ids
    } - {''}


def _stored_terms(stored: Any) -> Optional[Tuple[int, str]]:
    """Terms as an approval step's result keeps them (``terms_record``); None if unreadable."""
    if not isinstance(stored, dict):
        return None
    days, level = stored.get('granted_duration_days'), stored.get('permission_level')
    if isinstance(days, bool) or not isinstance(days, int) or days < 1 or (
        level not in PERMISSION_ORDER
    ):
        return None
    return days, level


def terms_record(terms: Optional[Tuple[int, str]]) -> Optional[Dict[str, Any]]:
    """Checked terms (days, level) as stored with a decision."""
    if not terms:
        return None
    days, level = terms
    return {'granted_duration_days': days, 'permission_level': level}


def terms_exceed_request(request: AccessGrantRequestDb, terms: Optional[Tuple[int, str]]) -> bool:
    """Whether checked ``terms`` (days, level) grant more than the request asked for."""
    if not terms:
        return False
    days, level = terms
    requested = request.permission_level
    return days > request.requested_duration_days or (
        requested in PERMISSION_ORDER and level in PERMISSION_ORDER
        and PERMISSION_ORDER.index(level) > PERMISSION_ORDER.index(requested)
    )


class AccessGrantsManager:
    """Manager for access grant operations."""
    
    def __init__(
        self,
        notifications_manager=None,
        process_workflows_manager=None
    ):
        """
        Initialize the access grants manager.
        
        Args:
            notifications_manager: NotificationsManager for sending notifications
            process_workflows_manager: ProcessWorkflowsManager for triggering expiry workflows
        """
        self._notifications_manager = notifications_manager
        self._process_workflows_manager = process_workflows_manager
        self._request_repo = access_grant_request_repo
        self._grant_repo = access_grant_repo
        self._config_repo = access_grant_duration_config_repo
    
    # =========================================================================
    # Access Request Operations
    # =========================================================================
    
    def create_request(
        self,
        db: Session,
        requester_email: str,
        data: AccessGrantRequestCreate
    ) -> AccessGrantRequestResponse:
        """
        Create a new access grant request via workflow.
        
        Fires ON_REQUEST_ACCESS trigger to execute configured workflows
        for notifications and approvals.
        
        Args:
            db: Database session
            requester_email: Email of the requesting user
            data: Request creation data
            
        Returns:
            The created request
            
        Raises:
            ValueError: If there's already a pending request
        """
        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType
        
        # Check for existing pending request
        existing = self._request_repo.check_existing_pending(
            db,
            requester_email=requester_email,
            entity_type=data.entity_type,
            entity_id=data.entity_id
        )
        if existing:
            raise ValueError(
                f"You already have a pending access request for this {data.entity_type}. "
                f"Please wait for it to be processed."
            )
        
        # Check if user already has an active grant
        active_grant = self._grant_repo.check_active_grant(
            db,
            grantee_email=requester_email,
            entity_type=data.entity_type,
            entity_id=data.entity_id
        )
        if active_grant:
            raise ValueError(
                f"You already have active access to this {data.entity_type} "
                f"(expires {active_grant.expires_at.strftime('%Y-%m-%d')})."
            )
        
        # Validate duration against config (if config exists)
        config = self._config_repo.get_by_entity_type(db, data.entity_type)
        if config and not config.is_duration_allowed(data.requested_duration_days):
            options = config.get_duration_options()
            raise ValueError(
                f"Requested duration ({data.requested_duration_days} days) is not allowed. "
                f"Allowed options: {options}"
            )
        
        # Create the request
        request_db = self._request_repo.create(
            db,
            requester_email=requester_email,
            entity_type=data.entity_type,
            entity_id=data.entity_id,
            entity_name=data.entity_name,
            requested_duration_days=data.requested_duration_days,
            permission_level=data.permission_level.value,
            reason=data.reason
        )
        
        db.commit()

        # Fire the ON_REQUEST_ACCESS trigger.
        # Path-B portable wizard launch: the FE merges fields collected by the
        # ``for_request_access`` approval wizard's ``user_action`` steps into
        # ``data.wizard_data``. We splat that dict at the top level of
        # ``entity_data`` so Process workflow steps can reference each field
        # via ``${entity.<field_id>}`` without the workflow author needing to
        # know the wrapper key. First-class fields take precedence on
        # collision (workflow authors should namespace custom field ids).
        # Pydantic ``extra='allow'`` may also bag other ad-hoc fields onto the
        # model — we forward those too to keep the surface flexible.
        entity_data: Dict[str, object] = {
            "request_id": str(request_db.id),
            "entity_type": data.entity_type,
            "entity_id": data.entity_id,
            "entity_name": data.entity_name,
            "requested_duration_days": data.requested_duration_days,
            "permission_level": data.permission_level.value,
            "reason": data.reason,
        }
        wizard_data = getattr(data, "wizard_data", None) or {}
        if isinstance(wizard_data, dict) and wizard_data:
            for k, v in wizard_data.items():
                if k not in entity_data:
                    entity_data[k] = v
            # Preserve the original namespaced bag too so workflow authors who
            # prefer ``${entity.wizard_data.<id>}`` over the splatted form can
            # use either. Only set when non-empty so legacy callers without a
            # wizard see the original ``entity_data`` shape unchanged.
            entity_data["wizard_data"] = wizard_data
        # Forward any other ``extra='allow'`` fields from the request body.
        extra_fields = getattr(data, "model_extra", None) or {}
        for k, v in extra_fields.items():
            if k != "wizard_data" and k not in entity_data:
                entity_data[k] = v

        # Enrich entity_data with fields from the *underlying* object so
        # webhook templates can reference them via ``${entity.<field>}``.
        #
        # An access-grant request is a proxy: the trigger fires with
        # ``entity_type=access_grant`` and ``entity_id=<request_id>``,
        # but the workflow author usually wants properties of the
        # underlying entity (e.g. the data product's
        # ``consumer_principals`` — the AD/UC access group that
        # downstream provisioners add the requester into).
        #
        # Without this enrichment, ``${entity.consumer_principals}`` in a
        # webhook body_template renders to nothing, and the workflow
        # has no portable way to surface the access group to the
        # provisioner. Adding a "fetch underlying entity" step type to
        # the workflow engine would be more general but is a bigger
        # change; this enrichment hits the 80% case (data_product) and
        # is opt-out by the caller (caller-supplied keys win).
        #
        # Only ``data_product`` is enriched today. Failures are logged
        # but never propagate — a missing or unreadable DP must not
        # break the access-grant submission flow.
        if data.entity_type == "data_product":
            try:
                from src.common.workflow_triggers import (
                    enrich_entity_data_with_data_product,
                )
                from src.repositories.data_products_repository import (
                    data_product_repo,
                )

                dp = data_product_repo.get(db, id=data.entity_id)
                if dp is not None:
                    # ``consumer_principals`` is persisted as a JSON
                    # string on ``DataProductDb`` (see
                    # db_models/data_products.py). Deserialize so
                    # webhook templates render an array, not a quoted
                    # JSON string.
                    raw_cp = getattr(dp, "consumer_principals", None)
                    cp_list: List[Dict[str, object]] = []
                    if raw_cp:
                        try:
                            parsed = (
                                json.loads(raw_cp)
                                if isinstance(raw_cp, str)
                                else raw_cp
                            )
                            if isinstance(parsed, list):
                                cp_list = parsed
                        except (ValueError, TypeError):
                            logger.warning(
                                "Failed to parse consumer_principals JSON on "
                                "DP %s when enriching access-grant "
                                "entity_data",
                                dp.id,
                            )
                    # Don't overwrite caller-supplied keys (wizard_data
                    # or extra= overrides). Workflow authors who want a
                    # different shape can still supply their own value
                    # via the wizard.
                    if "consumer_principals" not in entity_data:
                        entity_data["consumer_principals"] = cp_list
                    if "consumer_principals_value" not in entity_data and cp_list:
                        first = cp_list[0]
                        if isinstance(first, dict):
                            entity_data["consumer_principals_value"] = first.get("value", "")
                    # Catalog + output_ports enrichment for webhook
                    # body_templates that need ${entity.catalogs} and
                    # ${entity.output_ports}. Helper preserves caller
                    # keys, same opt-out discipline.
                    enrich_entity_data_with_data_product(entity_data, dp)
                    if "data_product_name" not in entity_data and dp.name:
                        entity_data["data_product_name"] = dp.name
            except Exception:
                logger.exception(
                    "Failed to enrich access-grant entity_data with "
                    "data-product fields for entity_id=%s; webhook "
                    "templates referencing ${entity.consumer_principals}, "
                    "${entity.output_ports}, or ${entity.catalogs} "
                    "will resolve to empty values.",
                    data.entity_id,
                )

        trigger_registry = get_trigger_registry(db)
        executions = trigger_registry.on_request_access(
            entity_type=EntityType.ACCESS_GRANT,
            entity_id=str(request_db.id),
            entity_name=data.entity_name,
            entity_data=entity_data,
            user_email=requester_email,
        )
        
        logger.info(
            f"Created access request {request_db.id} from {requester_email} "
            f"for {data.entity_type}/{data.entity_id} "
            f"(workflows triggered: {len(executions)})"
        )
        
        # Fall back to direct notification if no workflows configured
        if not executions:
            self._notify_admins_new_request(db, request_db)
        
        return AccessGrantRequestResponse.model_validate(request_db)
    
    def handle_request(
        self,
        db: Session,
        admin_email: str,
        payload: AccessGrantHandlePayload,
        *,
        notify_requester: bool = True,
        admin: bool = False,
        caller_ids: Iterable[Optional[str]] = (),
        may_waive_self_approval: Optional[bool] = None,
    ) -> Tuple[AccessGrantRequestResponse, Optional[AccessGrantResponse]]:
        """
        Handle (approve/deny) an access grant request.
        
        Args:
            db: Database session
            admin_email: Email of the admin handling the request
            payload: Decision payload
            notify_requester: Tell the requester about the decision. Off when a
                workflow decided the request: its own steps notify the requester.
            admin, caller_ids, may_waive_self_approval: see ``decide_request``
            
        Returns:
            Tuple of (updated request, created grant if approved)
        """
        decision = self.decide_request(
            db, admin_email, payload, notify_requester=notify_requester, admin=admin,
            caller_ids=caller_ids, may_waive_self_approval=may_waive_self_approval,
        )
        return decision.request, decision.grant

    def decide_request(
        self,
        db: Session,
        decided_by: str,
        payload: AccessGrantHandlePayload,
        *,
        notify_requester: bool = True,
        admin: bool = False,
        caller_ids: Iterable[Optional[str]] = (),
        may_waive_self_approval: Optional[bool] = None,
    ) -> AccessDecision:
        """Approve or deny a pending request, by the rule of the workflow path too.

        Someone who may not waive separation of duties (``may_waive_self_approval``:
        a workspace admin or a direct Ontos admin, see ``can_waive_separation_of_duties``;
        ``admin`` when not given) can't decide their own request
        (``OwnAccessRequestError``; ``caller_ids``: their email and username,
        ``decided_by`` is one). Someone who isn't an admin (``admin``: an Ontos admin,
        see ``is_ontos_admin``) may only narrow its terms (``check_terms``). The
        returned ``overridden`` says which of the two was waived, for the audit entry.
        Commits.
        """
        if may_waive_self_approval is None:
            may_waive_self_approval = admin
        # Locked until the commit: two decisions can't both find it pending (no-op on SQLite)
        request = self.lock_request(db, payload.request_id)
        if not request:
            raise ValueError(f"Request {payload.request_id} not found")
        
        if request.status != AccessGrantRequestStatus.PENDING.value:
            raise AccessRequestAlreadyDecidedError(
                'This access request has already been decided.', status=request.status,
            )

        overridden: List[str] = []
        if is_own_request(request.requester_email, [decided_by, *caller_ids]):
            if not may_waive_self_approval:
                raise OwnAccessRequestError("You can't decide your own access request.")
            overridden.append(OVERRIDE_SELF_APPROVAL)
        terms = None
        if payload.approved:
            terms = self.check_terms(
                db, request, payload.granted_duration_days,
                payload.permission_level.value if payload.permission_level else None,
                admin=admin,
            )
            if terms_exceed_request(request, terms):
                overridden.append(OVERRIDE_TERMS)

        agreements: List[Any] = []
        grant = self._decide(
            db, request, decided_by, payload.approved,
            terms[0] if terms else None, terms[1] if terms else None,
            payload.message, notify_requester=notify_requester, agreements=agreements,
            self_approved=OVERRIDE_SELF_APPROVAL in overridden,
        )
        # Its access workflows have nothing left to decide: closed, not failed
        self.close_request_workflows(db, request.id, closed_by=decided_by)

        db.commit()
        # After the commit: the handle path commits, and rolls back on an error
        self._mark_request_notifications_handled(db, request)
        
        # Refresh request
        db.refresh(request)
        request_response = AccessGrantRequestResponse.model_validate(request)
        access_agreements.deliver_after_commit(db, agreements, decided_by, revoke=False)

        return AccessDecision(request_response, grant, overridden)
    
    def lock_request(self, db: Session, request_id: Any) -> Optional[AccessGrantRequestDb]:
        """The request, its row locked until the transaction ends (``FOR UPDATE``; SQLite
        ignores it). None when the id is not a request's."""
        try:
            key = request_id if isinstance(request_id, uuid.UUID) else uuid.UUID(str(request_id))
        except ValueError:
            return None
        return self.locked_request_query(db, key).first()

    @staticmethod
    def locked_request_query(db: Session, request_id: uuid.UUID):
        """``SELECT ... FOR UPDATE`` of one request (SQLite leaves ``FOR UPDATE`` out)."""
        return db.query(AccessGrantRequestDb).filter(
            AccessGrantRequestDb.id == request_id
        ).with_for_update()

    def check_terms(
        self,
        db: Session,
        request: AccessGrantRequestDb,
        granted_duration_days: Optional[int],
        permission_level: Optional[str],
        *,
        admin: bool = False,
    ) -> Tuple[int, str]:
        """The terms an approver grants: (days, level), the requested ones when not given.

        An approver may only narrow the request: a level up to the requested one, a
        duration up to the requested one and allowed for the entity type (the check of
        request creation). Raises ``AccessTermsError`` otherwise.

        ``admin``: an admin may go past the request (any level, a longer duration), still
        within the entity type's allowed durations, or ``MAX_GRANT_DAYS`` without them.
        """
        days = request.requested_duration_days if granted_duration_days is None else (
            granted_duration_days)
        level = permission_level or request.permission_level
        config = self._config_repo.get_by_entity_type(db, request.entity_type)
        longest = MAX_GRANT_DAYS if admin else request.requested_duration_days
        if isinstance(days, bool) or not isinstance(days, int) or days < 1 or (
            admin and not config and days > MAX_GRANT_DAYS
        ):
            raise AccessTermsError(
                'access_terms_invalid_duration', 'The duration must be at least 1 day.',
                min=1, max=longest,
            )
        if not admin and days > request.requested_duration_days:
            raise AccessTermsError(
                'access_terms_exceed_requested_duration',
                'The duration can be at most the requested one.',
                requested=request.requested_duration_days,
            )
        if config and not config.is_duration_allowed(days):
            raise AccessTermsError(
                'access_terms_duration_not_allowed', 'This duration is not allowed.',
                days=days, allowed=config.get_duration_options(),
            )
        if level not in PERMISSION_ORDER:
            raise AccessTermsError(
                'access_terms_invalid_permission', 'Unknown permission level.',
                allowed=list(PERMISSION_ORDER),
            )
        requested = request.permission_level
        if not admin and requested in PERMISSION_ORDER and (
            PERMISSION_ORDER.index(level) > PERMISSION_ORDER.index(requested)
        ):
            raise AccessTermsError(
                'access_terms_exceed_requested_permission',
                'The permission level can be at most the requested one.',
                requested=requested,
            )
        return days, level

    def apply_workflow_decision(
        self,
        db: Session,
        request: AccessGrantRequestDb,
        *,
        approved: bool,
        decided_by: str,
        terms: Optional[Tuple[int, str]] = None,
        message: Optional[str] = None,
        agreements: Optional[List[Any]] = None,
        self_approved: bool = False,
    ) -> None:
        """Record an approval workflow's decision on the access request it was started for.

        An access request fires ``on_request_access``; its approval step is decided through
        ``/api/workflows/handle-approval``, which before this left the request pending, with
        no grant (#1615). Approved: the grant with the checked ``terms`` (``check_terms``);
        rejected: denied. ``request`` is the row the caller locked (``lock_request``) and
        found pending. Not committed: the caller commits with the rest of the decision. The
        workflow notifies the requester itself.
        """
        days, level = terms if (approved and terms) else (None, None)
        self._decide(db, request, decided_by, approved, days, level, message,
                     notify_requester=False, agreements=agreements,
                     self_approved=self_approved or is_own_request(request.requester_email, [decided_by]))

    def _decide(
        self,
        db: Session,
        request: AccessGrantRequestDb,
        decided_by: str,
        approved: bool,
        granted_duration_days: Optional[int],
        permission_level: Optional[str],
        message: Optional[str],
        *,
        notify_requester: bool,
        agreements: Optional[List[Any]] = None,
        self_approved: bool = False,
    ) -> Optional[AccessGrantResponse]:
        """Approve (with a grant) or deny a pending request; flushed, not committed.

        An approval also records the deal as an ODRL Agreement (Access Policies; best-effort,
        never blocks approval), appended to ``agreements`` for delivery after the caller's commit.
        """
        if not approved:
            self._request_repo.update_status(
                db, request.id, status=AccessGrantRequestStatus.DENIED.value,
                handled_by=decided_by, admin_message=message,
            )
            if notify_requester:
                self._notify_requester_decision(db, request, approved=False, message=message)
            logger.info(f"Denied access request {request.id}")
            return None
        duration_days = granted_duration_days or request.requested_duration_days
        permission_level = permission_level or request.permission_level
        expires_at = datetime.now(timezone.utc) + timedelta(days=duration_days)
        grant_db = self._grant_repo.create(
            db,
            request_id=request.id,
            grantee_email=request.requester_email,
            entity_type=request.entity_type,
            entity_id=request.entity_id,
            entity_name=request.entity_name,
            permission_level=permission_level,
            expires_at=expires_at,
            granted_by=decided_by,
        )
        agreement = access_agreements.on_grant_approved(
            db, grant_db, request.requester_email, decided_by, self_approved=self_approved,
        )
        if agreement and agreements is not None:
            agreements.append(agreement)
        self._request_repo.update_status(
            db, request.id, status=AccessGrantRequestStatus.APPROVED.value,
            handled_by=decided_by, admin_message=message,
        )
        grant = AccessGrantResponse.model_validate(grant_db)
        grant.days_until_expiry = grant_db.days_until_expiry
        grant.is_active = grant_db.is_active
        if notify_requester:
            self._notify_requester_decision(
                db, request, approved=True, message=message, expires_at=expires_at,
            )
        logger.info(
            f"Approved access request {request.id}: {request.requester_email} "
            f"granted {permission_level} access to {request.entity_type}/{request.entity_id} "
            f"for {duration_days} days"
        )
        return grant

    def close_request_workflows(
        self,
        db: Session,
        request_id: Any,
        *,
        closed_by: Optional[str],
        except_execution: Optional[str] = None,
    ) -> List[str]:
        """Close the paused access workflows of a request that is decided now.

        Their approvals would only get ``access_request_already_decided`` and be reminded
        when overdue. Each is ended as cancelled, without its ``on_fail`` (so the requester
        isn't told they were denied), and its open approval notifications are marked handled
        (``cancelled``), so My Actions clears. ``except_execution``: the one deciding it.
        Flushed, not committed. Returns the closed execution ids.
        """
        from src.common.workflow_approvals import open_execution_approvals
        from src.db_models.process_workflows import WorkflowExecutionDb

        request_key = str(request_id)
        closed: List[str] = []
        rows = db.query(WorkflowExecutionDb).filter(
            WorkflowExecutionDb.status == 'paused',
            WorkflowExecutionDb.trigger_context.contains(json.dumps(request_key)),
        ).all()
        now = utc_now()
        for execution in rows:
            if execution.id == except_execution:
                continue
            try:
                context = json.loads(execution.trigger_context or '{}') or {}
            except (TypeError, ValueError):
                continue
            if str(context.get('entity_type') or '').lower() != 'access_grant' or str(
                context.get('entity_id')
            ) != request_key:
                continue
            execution.status = 'cancelled'
            execution.error_message = 'Closed: the access request was decided'
            execution.finished_at = now
            for notification in open_execution_approvals(db, execution.id):
                try:
                    payload = json.loads(notification.action_payload or '{}')
                except (TypeError, ValueError):
                    continue
                if payload.get('execution_id') != execution.id:
                    continue
                payload.update({
                    'handled': True, 'decision': 'cancelled', 'handled_by': closed_by,
                    'handled_at': now.isoformat(),
                })
                notification.action_payload = json.dumps(payload)
                notification.read = True
            closed.append(execution.id)
        if closed:
            db.flush()
            logger.info(
                f"Closed {len(closed)} access workflow(s) of decided request {request_key}"
            )
        return closed

    def mark_request_notifications_handled(self, db: Session, request_id: Any) -> None:
        """Public form of ``_mark_request_notifications_handled`` for a decided request."""
        try:
            request = self._request_repo.get_by_id(db, uuid.UUID(str(request_id)))
        except ValueError:
            return
        if request is not None:
            self._mark_request_notifications_handled(db, request)

    def record_workflow_outcome(
        self,
        db: Session,
        request: AccessGrantRequestDb,
        *,
        approved: bool,
        status: Any,
        decided_by: Optional[str],
        terms: Optional[Tuple[int, str]],
        message: Optional[str],
        execution_id: Optional[str] = None,
        agreements: Optional[List[Any]] = None,
        self_approved: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Carry an access workflow's outcome to its pending, locked ``request`` (#1615).

        When the execution (``status``) has ended: approved and succeeded grants the
        access with the checked ``terms``; rejected denies it. Paused at a further step,
        or approved but failed later: the request stays pending (None). Its other access
        workflows are closed. Flushed, not committed. The applied decision, as audited.
        """
        status = getattr(status, 'value', status)
        if status == 'paused' or (approved and status != 'succeeded'):
            return None
        self.apply_workflow_decision(
            db, request, approved=approved, decided_by=decided_by or 'workflow',
            terms=terms, message=message, agreements=agreements, self_approved=self_approved,
        )
        # Another access workflow of the same request has nothing left to decide
        self.close_request_workflows(
            db, request.id, closed_by=decided_by, except_execution=execution_id,
        )
        if not approved:
            return {'access_request': str(request.id), 'decision': 'denied'}
        days, level = terms if terms else (
            request.requested_duration_days, request.permission_level)
        return {
            'access_request': str(request.id), 'decision': 'approved',
            'granted_duration_days': days, 'permission_level': level,
        }

    def reconcile_workflow_decisions(self, db: Session, now: Optional[datetime] = None) -> int:
        """Apply the decisions of ended access workflows whose request is still pending.

        ``/api/workflows/handle-approval`` records an access workflow's decision on its
        request after the workflow's steps committed (another session). When that fails
        the request stays pending; the approval step's result keeps the decision
        (``ACCESS_DECISION_KEY``: approved or not, by whom, the checked terms, the
        narrowest of a ``require_all`` step's), and this applies it later: run with the
        overdue scan, once per scheduler slot.

        Three reads, whatever the number of executions: the access executions ended in the
        last ``RECONCILE_WINDOW`` (succeeded or failed), their requests still pending, and
        the decided approval steps of those. Then, per request to reconcile, its row
        locked and read again (a decision meanwhile wins). Idempotent: a reconciled
        request is no longer pending. Executions without a recorded decision (before
        this, or not decided by an approver) are left alone. Returns the number of
        requests decided; commits when there is one.
        """
        from src.db_models.process_workflows import WorkflowExecutionDb, WorkflowStepExecutionDb

        now = now or utc_now()
        ended = db.query(
            WorkflowExecutionDb.id, WorkflowExecutionDb.status,
            WorkflowExecutionDb.trigger_context,
        ).filter(
            WorkflowExecutionDb.status.in_(('succeeded', 'failed')),
            WorkflowExecutionDb.finished_at >= now - RECONCILE_WINDOW,
            WorkflowExecutionDb.trigger_context.contains('access_grant'),
        ).all()
        request_of: Dict[str, uuid.UUID] = {}
        status_of: Dict[str, str] = {}
        for execution_id, status, trigger_context in ended:
            try:
                context = json.loads(trigger_context or '{}') or {}
                if str(context.get('entity_type') or '').lower() == 'access_grant':
                    request_of[execution_id] = uuid.UUID(str(context.get('entity_id')))
                    status_of[execution_id] = status
            except (TypeError, ValueError, AttributeError):
                continue
        if not request_of:
            return 0
        pending = {
            row.id for row in db.query(AccessGrantRequestDb.id).filter(
                AccessGrantRequestDb.id.in_(set(request_of.values())),
                AccessGrantRequestDb.status == AccessGrantRequestStatus.PENDING.value,
            ).all()
        }
        candidates = [eid for eid, rid in request_of.items() if rid in pending]
        if not candidates:
            return 0
        latest: Dict[str, Tuple[Any, Dict[str, Any]]] = {}
        for step in db.query(WorkflowStepExecutionDb).filter(
            WorkflowStepExecutionDb.execution_id.in_(candidates),
            WorkflowStepExecutionDb.result_data.contains(f'"{ACCESS_DECISION_KEY}"'),
        ).all():
            try:
                decision = (json.loads(step.result_data or '{}') or {}).get(ACCESS_DECISION_KEY)
            except (TypeError, ValueError):
                continue
            if not isinstance(decision, dict):
                continue
            # The execution's last decided approval step decides the request
            if step.execution_id not in latest or step.started_at >= latest[
                step.execution_id][0]:
                latest[step.execution_id] = (step.started_at, decision)
        reconciled: List[AccessGrantRequestDb] = []
        agreements: List[Any] = []
        for execution_id, (_, decision) in latest.items():
            row = self.lock_request(db, request_of[execution_id])
            if row is None or row.status != AccessGrantRequestStatus.PENDING.value:
                continue  # decided meanwhile
            approved = decision.get('approved') is True
            terms = _stored_terms(decision.get('terms')) if approved else None
            if approved and terms is None:
                terms = (row.requested_duration_days, row.permission_level)
            applied = self.record_workflow_outcome(
                db, row, approved=approved, status=status_of[execution_id],
                decided_by=decision.get('decided_by'), terms=terms,
                message=decision.get('message'), execution_id=execution_id, agreements=agreements,
            )
            if applied:
                reconciled.append(row)
                logger.info(
                    f"Reconciled access request {row.id} with the decision of workflow "
                    f"execution {execution_id}: {applied['decision']}"
                )
        if reconciled:
            db.commit()
            access_agreements.deliver_after_commit(db, agreements, "workflow", revoke=False)
            for row in reconciled:
                self._mark_request_notifications_handled(db, row)
        return len(reconciled)

    def get_pending_requests_for_entity(
        self,
        db: Session,
        entity_type: str,
        entity_id: str,
        limit: int = 100,
        offset: int = 0
    ) -> AccessGrantRequestList:
        """Get pending requests for an entity."""
        requests, total = self._request_repo.get_pending_for_entity(
            db, entity_type, entity_id, limit, offset
        )
        return AccessGrantRequestList(
            requests=[AccessGrantRequestResponse.model_validate(r) for r in requests],
            total=total
        )
    
    def get_all_pending_requests(
        self,
        db: Session,
        limit: int = 100,
        offset: int = 0
    ) -> AccessGrantRequestList:
        """Get all pending requests (for admins)."""
        requests, total = self._request_repo.get_all_pending(db, limit, offset)
        return AccessGrantRequestList(
            requests=[AccessGrantRequestResponse.model_validate(r) for r in requests],
            total=total
        )
    
    def get_my_pending_requests(
        self,
        db: Session,
        email: str,
        limit: int = 100,
        offset: int = 0
    ) -> AccessGrantRequestList:
        """Get pending requests for a user."""
        requests, total = self._request_repo.get_pending_for_user(db, email, limit, offset)
        return AccessGrantRequestList(
            requests=[AccessGrantRequestResponse.model_validate(r) for r in requests],
            total=total
        )

    def get_my_requests(
        self,
        db: Session,
        email: str,
        limit: int = 100,
        offset: int = 0,
        status: Optional[str] = None,
    ) -> AccessGrantRequestList:
        """Get the requests made by a user: any status, or only `status` when given."""
        requests, total = self._request_repo.get_all_for_user(db, email, limit, offset, status)
        return AccessGrantRequestList(
            requests=[AccessGrantRequestResponse.model_validate(r) for r in requests],
            total=total
        )

    def cancel_request(self, db: Session, request_id: uuid.UUID, user_email: str) -> bool:
        """Cancel a pending request (by the requester)."""
        request = self._request_repo.get_by_id(db, request_id)
        if not request:
            raise ValueError(f"Request {request_id} not found")
        
        if request.requester_email != user_email:
            raise ValueError("You can only cancel your own requests")
        
        if request.status != AccessGrantRequestStatus.PENDING.value:
            raise ValueError("Only pending requests can be cancelled")
        
        result = self._request_repo.cancel(db, request_id)
        # Its access workflows have nothing left to decide: their approvals would only be
        # refused (access_request_already_decided) and stay in My actions
        self.close_request_workflows(db, request.id, closed_by=user_email)
        db.commit()
        # A cancelled request has nothing left to decide: after the commit, as in handle_request
        self._mark_request_notifications_handled(db, request)
        return result
    
    # =========================================================================
    # Access Grant Operations
    # =========================================================================
    
    def get_grants_for_entity(
        self,
        db: Session,
        entity_type: str,
        entity_id: str,
        include_inactive: bool = False,
        limit: int = 100,
        offset: int = 0
    ) -> AccessGrantList:
        """Get grants for an entity."""
        if include_inactive:
            grants, total = self._grant_repo.get_all_for_entity(
                db, entity_type, entity_id, limit, offset
            )
        else:
            grants, total = self._grant_repo.get_active_for_entity(
                db, entity_type, entity_id, limit, offset
            )
        
        grant_responses = []
        for g in grants:
            resp = AccessGrantResponse.model_validate(g)
            resp.days_until_expiry = g.days_until_expiry
            resp.is_active = g.is_active
            grant_responses.append(resp)
        
        return AccessGrantList(grants=grant_responses, total=total)
    
    def get_my_grants(
        self,
        db: Session,
        email: str,
        limit: int = 100,
        offset: int = 0
    ) -> AccessGrantList:
        """Get active grants for the current user."""
        grants, total = self._grant_repo.get_active_for_user(db, email, limit, offset)
        
        grant_responses = []
        for g in grants:
            resp = AccessGrantResponse.model_validate(g)
            resp.days_until_expiry = g.days_until_expiry
            resp.is_active = g.is_active
            grant_responses.append(resp)
        
        return AccessGrantList(grants=grant_responses, total=total)
    
    def revoke_grant(
        self,
        db: Session,
        grant_id: str,
        revoked_by: str,
        reason: Optional[str] = None
    ) -> AccessGrantResponse:
        """Revoke an active grant."""
        grant = self._grant_repo.revoke(db, grant_id, revoked_by, reason)
        if not grant:
            raise ValueError(f"Grant {grant_id} not found")
        
        ended = access_agreements.on_grant_ended(db, grant.id, revoked_by, reason or "Access Grant revoked")
        db.commit()
        access_agreements.deliver_after_commit(db, ended, revoked_by, revoke=True)
        
        # Notify the grantee
        self._notify_grant_revoked(db, grant, reason)
        
        logger.info(f"Revoked grant {grant_id} by {revoked_by}")
        
        resp = AccessGrantResponse.model_validate(grant)
        resp.days_until_expiry = grant.days_until_expiry
        resp.is_active = grant.is_active
        return resp
    
    def get_entity_summary(
        self,
        db: Session,
        entity_type: str,
        entity_id: str
    ) -> AccessGrantSummary:
        """Get a summary of grants and requests for an entity."""
        # Get grant counts
        grant_counts = self._grant_repo.count_by_entity(db, entity_type, entity_id)
        
        # Get pending requests count
        _, pending_count = self._request_repo.get_pending_for_entity(
            db, entity_type, entity_id, limit=0, offset=0
        )
        
        # Get expiring soon count
        config = self._config_repo.get_by_entity_type(db, entity_type)
        warning_days = config.expiry_warning_days if config else 7
        expiring = self._grant_repo.get_expiring_soon(db, warning_days)
        expiring_for_entity = [
            g for g in expiring 
            if g.entity_type == entity_type and g.entity_id == entity_id
        ]
        
        return AccessGrantSummary(
            entity_type=entity_type,
            entity_id=entity_id,
            active_grants_count=grant_counts["active"],
            pending_requests_count=pending_count,
            expiring_soon_count=len(expiring_for_entity),
            total_grants_count=grant_counts["total"]
        )
    
    def get_user_summary(self, db: Session, email: str) -> UserAccessGrantsSummary:
        """Get a summary of a user's grants and requests."""
        active_grants, _ = self._grant_repo.get_active_for_user(db, email)
        pending_requests, _ = self._request_repo.get_pending_for_user(db, email)
        
        # Find expiring soon grants
        expiring_soon = [g for g in active_grants if g.days_until_expiry and g.days_until_expiry <= 7]
        
        return UserAccessGrantsSummary(
            email=email,
            active_grants=[AccessGrantResponse.model_validate(g) for g in active_grants],
            pending_requests=[AccessGrantRequestResponse.model_validate(r) for r in pending_requests],
            expiring_soon=[AccessGrantResponse.model_validate(g) for g in expiring_soon]
        )
    
    # =========================================================================
    # Duration Configuration Operations
    # =========================================================================
    
    def get_duration_config(
        self,
        db: Session,
        entity_type: str
    ) -> Optional[AccessGrantDurationConfigResponse]:
        """Get duration configuration for an entity type."""
        config = self._config_repo.get_by_entity_type(db, entity_type)
        if not config:
            return None
        
        resp = AccessGrantDurationConfigResponse.model_validate(config)
        resp.duration_options = config.get_duration_options()
        return resp
    
    def get_all_duration_configs(self, db: Session) -> List[AccessGrantDurationConfigResponse]:
        """Get all duration configurations."""
        configs = self._config_repo.get_all(db)
        results = []
        for c in configs:
            resp = AccessGrantDurationConfigResponse.model_validate(c)
            resp.duration_options = c.get_duration_options()
            results.append(resp)
        return results
    
    def upsert_duration_config(
        self,
        db: Session,
        data: AccessGrantDurationConfigCreate,
        user_email: Optional[str] = None
    ) -> AccessGrantDurationConfigResponse:
        """Create or update a duration configuration."""
        # Convert allowed_durations to dict if it's a DurationRangeConfig
        allowed_durations = data.allowed_durations
        if hasattr(allowed_durations, 'model_dump'):
            allowed_durations = allowed_durations.model_dump()
        
        config = self._config_repo.upsert(
            db,
            entity_type=data.entity_type,
            allowed_durations=allowed_durations,
            default_duration=data.default_duration,
            expiry_workflow_id=data.expiry_workflow_id,
            expiry_warning_days=data.expiry_warning_days,
            allow_renewal=data.allow_renewal,
            max_renewals=data.max_renewals,
            user_email=user_email
        )
        
        db.commit()
        
        resp = AccessGrantDurationConfigResponse.model_validate(config)
        resp.duration_options = config.get_duration_options()
        return resp
    
    def get_duration_options(self, db: Session, entity_type: str) -> List[int]:
        """Get available duration options for an entity type."""
        config = self._config_repo.get_by_entity_type(db, entity_type)
        if config:
            return config.get_duration_options()
        # Default options
        return [30, 60, 90]
    
    # =========================================================================
    # Expiration Handling
    # =========================================================================
    
    def check_and_process_expirations(self, db: Session) -> Dict[str, int]:
        """
        Check for expired grants and trigger appropriate workflows.
        
        This should be called by a background job.
        
        Returns:
            Dict with counts of processed items
        """
        results = {
            "expired_marked": 0,
            "warnings_sent": 0,
            "workflows_triggered": 0
        }
        
        # Mark expired grants
        ended_agreements: List[Any] = []
        expired = self._grant_repo.get_expired(db)
        for grant in expired:
            self._grant_repo.mark_expired(db, grant.id)
            ended_agreements += access_agreements.on_grant_ended(db, grant.id, "system", "Access Grant expired")
            self._trigger_expiry_workflow(db, grant)
            results["expired_marked"] += 1
            results["workflows_triggered"] += 1
        
        # Send expiry warnings
        expiring_soon = self._grant_repo.get_expiring_soon(db)
        for grant in expiring_soon:
            # Check if we should send a warning based on config
            config = self._config_repo.get_by_entity_type(db, grant.entity_type)
            warning_days = config.expiry_warning_days if config else 7
            
            if grant.days_until_expiry and grant.days_until_expiry <= warning_days:
                self._send_expiry_warning(db, grant)
                results["warnings_sent"] += 1
        
        db.commit()
        access_agreements.deliver_after_commit(db, ended_agreements, "system", revoke=True)
        
        logger.info(
            f"Expiration check complete: {results['expired_marked']} expired, "
            f"{results['warnings_sent']} warnings, {results['workflows_triggered']} workflows"
        )
        
        return results
    
    def _trigger_expiry_workflow(self, db: Session, grant: AccessGrantDb) -> None:
        """Trigger the expiry workflow for a grant."""
        config = self._config_repo.get_by_entity_type(db, grant.entity_type)
        
        if not config or not config.expiry_workflow_id:
            logger.debug(f"No expiry workflow configured for {grant.entity_type}")
            return
        
        if not self._process_workflows_manager:
            logger.warning("Process workflows manager not available, cannot trigger expiry workflow")
            return
        
        try:
            # Prepare workflow context
            context = {
                "grant_id": str(grant.id),
                "grantee_email": grant.grantee_email,
                "entity_type": grant.entity_type,
                "entity_id": grant.entity_id,
                "entity_name": grant.entity_name,
                "permission_level": grant.permission_level,
                "expired_at": grant.expires_at.isoformat() if grant.expires_at else None,
                "granted_by": grant.granted_by,
                "event_type": "access_grant_expired"
            }
            
            # Trigger the workflow
            self._process_workflows_manager.trigger_workflow(
                db=db,
                workflow_id=config.expiry_workflow_id,
                context=context
            )
            
            logger.info(
                f"Triggered expiry workflow {config.expiry_workflow_id} for grant {grant.id}"
            )
        except Exception as e:
            logger.error(f"Failed to trigger expiry workflow for grant {grant.id}: {e}")
    
    # =========================================================================
    # Notification Helpers
    # =========================================================================
    
    def _notify_admins_new_request(self, db: Session, request: AccessGrantRequestDb) -> None:
        """Send notification to admins about a new access request."""
        if not self._notifications_manager:
            logger.debug("Notifications manager not available")
            return
        
        try:
            notification = Notification(
                id=str(uuid.uuid4()),
                created_at=utc_now(),
                type=NotificationType.ACTION_REQUIRED,
                title="New Access Grant Request",
                subtitle=f"From: {request.requester_email}",
                description=(
                    f"Request for {request.permission_level} access to "
                    f"{request.entity_type} '{request.entity_name or request.entity_id}' "
                    f"for {request.requested_duration_days} days."
                    + (f"\n\nReason: {request.reason}" if request.reason else "")
                ),
                recipient="Admin",  # Role-based notification
                action_type="handle_access_grant_request",
                action_payload={
                    "request_id": str(request.id),
                    "entity_type": request.entity_type,
                    "entity_id": request.entity_id,
                    "entity_name": request.entity_name,
                    "requester_email": request.requester_email,
                    "requested_duration_days": request.requested_duration_days,
                    "permission_level": request.permission_level,
                    "reason": request.reason,
                    "created_at": request.created_at.isoformat() if request.created_at else None
                },
                can_delete=False
            )
            self._notifications_manager.create_notification(notification=notification, db=db)
        except Exception as e:
            logger.error(f"Failed to send admin notification for request {request.id}: {e}")
    
    def _mark_request_notifications_handled(
        self, db: Session, request: AccessGrantRequestDb,
    ) -> None:
        """The admins' request notification is decided: the ``handled`` marker, as the other
        request decisions write it. Without it, a request notification that was opened in the
        bell stays in My actions (#1526)."""
        if not self._notifications_manager:
            return
        self._notifications_manager.handle_actionable_notification(
            db, 'handle_access_grant_request', {'request_id': str(request.id)},
        )

    def _notify_requester_decision(
        self,
        db: Session,
        request: AccessGrantRequestDb,
        approved: bool,
        message: Optional[str] = None,
        expires_at: Optional[datetime] = None
    ) -> None:
        """Notify the requester about the decision."""
        if not self._notifications_manager:
            return
        
        try:
            if approved:
                title = "Access Request Approved"
                description = (
                    f"Your request for access to {request.entity_type} "
                    f"'{request.entity_name or request.entity_id}' has been approved."
                )
                if expires_at:
                    description += f"\n\nAccess expires: {expires_at.strftime('%Y-%m-%d %H:%M UTC')}"
            else:
                title = "Access Request Denied"
                description = (
                    f"Your request for access to {request.entity_type} "
                    f"'{request.entity_name or request.entity_id}' has been denied."
                )
            
            if message:
                description += f"\n\nAdmin message: {message}"
            
            notification = Notification(
                id=str(uuid.uuid4()),
                created_at=utc_now(),
                type=NotificationType.INFO if approved else NotificationType.WARNING,
                title=title,
                description=description,
                recipient=request.requester_email,
                can_delete=True
            )
            self._notifications_manager.create_notification(notification=notification, db=db)
        except Exception as e:
            logger.error(f"Failed to send decision notification: {e}")
    
    def _notify_grant_revoked(
        self,
        db: Session,
        grant: AccessGrantDb,
        reason: Optional[str] = None
    ) -> None:
        """Notify the grantee that their access has been revoked using workflow triggers."""
        # Try workflow trigger first
        try:
            from src.common.workflow_triggers import get_trigger_registry
            from src.models.process_workflows import EntityType
            
            trigger_registry = get_trigger_registry(db)
            entity_data = {
                "grant_id": str(grant.id),
                "grantee_email": grant.grantee_email,
                "entity_type": grant.entity_type,
                "entity_id": grant.entity_id,
                "entity_name": grant.entity_name,
                "permission_level": grant.permission_level,
                "revocation_reason": reason,
            }
            
            executions = trigger_registry.on_revoke(
                entity_type=EntityType.ACCESS_GRANT,
                entity_id=str(grant.id),
                entity_name=grant.entity_name or grant.entity_id,
                entity_data=entity_data,
                user_email=grant.grantee_email,
                revoked_by=grant.revoked_by,
                blocking=False,
            )
            
            if executions:
                logger.info(f"Triggered {len(executions)} workflow(s) for access revocation (grant {grant.id})")
                return
        except Exception as workflow_err:
            logger.error(f"Failed to trigger workflow for access revocation: {workflow_err}", exc_info=True)
        
        # Fallback to direct notification
        if not self._notifications_manager:
            return
        
        try:
            description = (
                f"Your access to {grant.entity_type} "
                f"'{grant.entity_name or grant.entity_id}' has been revoked."
            )
            if reason:
                description += f"\n\nReason: {reason}"
            
            notification = Notification(
                id=str(uuid.uuid4()),
                created_at=utc_now(),
                type=NotificationType.WARNING,
                title="Access Revoked",
                description=description,
                recipient=grant.grantee_email,
                can_delete=True
            )
            self._notifications_manager.create_notification(notification=notification, db=db)
            logger.info(f"No workflow configured; sent direct revocation notification for grant {grant.id}")
        except Exception as e:
            logger.error(f"Failed to send revocation notification: {e}")
    
    def _send_expiry_warning(self, db: Session, grant: AccessGrantDb) -> None:
        """Send a warning that access is about to expire using workflow triggers."""
        days = grant.days_until_expiry or 0
        
        # Try workflow trigger first
        try:
            from src.common.workflow_triggers import get_trigger_registry
            from src.models.process_workflows import EntityType
            
            trigger_registry = get_trigger_registry(db)
            entity_data = {
                "grant_id": str(grant.id),
                "grantee_email": grant.grantee_email,
                "entity_type": grant.entity_type,
                "entity_id": grant.entity_id,
                "entity_name": grant.entity_name,
                "permission_level": grant.permission_level,
                "days_until_expiry": days,
                "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
            }
            
            executions = trigger_registry.on_expiring(
                entity_type=EntityType.ACCESS_GRANT,
                entity_id=str(grant.id),
                entity_name=grant.entity_name or grant.entity_id,
                entity_data=entity_data,
                user_email=grant.grantee_email,
                blocking=False,
            )
            
            if executions:
                logger.info(f"Triggered {len(executions)} workflow(s) for expiry warning (grant {grant.id})")
                return
        except Exception as workflow_err:
            logger.error(f"Failed to trigger workflow for expiry warning: {workflow_err}", exc_info=True)
        
        # Fallback to direct notification
        if not self._notifications_manager:
            return
        
        try:
            notification = Notification(
                id=str(uuid.uuid4()),
                created_at=utc_now(),
                type=NotificationType.WARNING,
                title="Access Expiring Soon",
                description=(
                    f"Your access to {grant.entity_type} "
                    f"'{grant.entity_name or grant.entity_id}' expires in {days} day(s). "
                    f"Contact the owner if you need to extend your access."
                ),
                recipient=grant.grantee_email,
                can_delete=True
            )
            self._notifications_manager.create_notification(notification=notification, db=db)
            logger.info(f"No workflow configured; sent direct expiry warning for grant {grant.id}")
        except Exception as e:
            logger.error(f"Failed to send expiry warning: {e}")


# Singleton instance (will be properly initialized in app startup)
access_grants_manager: Optional[AccessGrantsManager] = None


def get_access_grants_manager() -> AccessGrantsManager:
    """Get the access grants manager instance."""
    global access_grants_manager
    if access_grants_manager is None:
        access_grants_manager = AccessGrantsManager()
    return access_grants_manager

