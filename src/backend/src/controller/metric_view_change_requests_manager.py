"""Definition change requests of Unity Catalog metric views (#1124 phase 3).

A change request proposes a new YAML definition for the metric view behind an
asset. Ontos proposes; only Direct delivery (opt-in) applies a definition itself.

- **Draft.** The proposed YAML must parse; the definition read from Unity
  Catalog (as the user) at that moment is kept as the request's base, with
  the digest of its normalized form and the view's owner.
- **Pre-checks** (on the draft and again on submit, coded errors): the YAML
  parses, has a ``source``, no ``$$`` (it is delivered between ``$$``), unique
  field names and differs from the base; on submit also: the base still matches
  Unity Catalog, and the materialization constraints Unity Catalog documents
  (owner unchanged, no group owner, no row filter, column mask or ABAC policy
  on a source the user can see). A field with concept links that the proposal
  removes is a warning, kept on the request for the review.
- **Review.** Submit fires ``on_request_definition_change`` for the
  ``metric_view`` entity (the asset); the default workflow's approval step goes
  to the asset's owners other than the requester, else to the Data Stewards
  and admins. The requester can't decide it (``handle-approval`` refuses it,
  and the decision is checked again here). Without an approval step paused,
  the submission is refused and nothing is delivered.
- **Delivery** after an approval, through the active delivery modes:
  Indirect writes the YAML and its ``ALTER VIEW`` DDL to the Git working copy
  (``DeliveryService``, change type ``METRIC_VIEW_UPDATE``; the pull request
  is #1106's); Manual notifies the owners with the DDL; Direct runs the DDL
  on the SQL warehouse as the app (``DeliveryService`` Direct mode, so
  ``DELIVERY_MODE_DIRECT`` and ``DELIVERY_DIRECT_DRY_RUN`` apply), reads the
  definition back and makes it the baseline when it matches. Direct runs
  first; a dry run applies nothing and the request is delivered with the mode
  ``direct_dry_run``.
  Delivery runs off the approver's request, in a thread of its own
  (``start_delivery``): the approval answers at once, while Direct may wait
  minutes for a SQL warehouse to start. A request still ``approved`` long after
  its delivery started was cut off (the process stopped):
  ``resume_stale_deliveries``, run in the workflow scheduler's slot, delivers it
  again, or fails it (``metric_view_delivery_interrupted``) after
  ``MAX_DELIVERY_ATTEMPTS``. Delivering again is safe: Direct finds the proposed
  definition already applied and doesn't run its statement twice.
  A failed delivery leaves the request ``failed`` with a coded error and the
  baseline untouched. Unity Catalog documents ownership as the way to replace
  a view's definition and doesn't say what ``ALTER VIEW ... AS`` needs on a
  metric view, so the submit pre-check warns when the app is not the owner
  nor in the owning group.
- **Baseline.** An approval doesn't move the baseline: the proposed definition
  becomes the baseline when Unity Catalog is read back with it
  (``MetricViewBaselinesManager.check``, see ``adopt_applied_request``), which
  Direct delivery does right after its statement. Until then the view is
  reported as it is.
- **Audit.** Every step is written to the audit log with the request id, the
  view's FQN and the digests of the base and proposed definitions.
"""
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

import yaml
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import BadRequest, NotFound, PermissionDenied, Unauthenticated
from databricks.sdk.service.catalog import TableType
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger
from src.common.metric_view_normalization import definition_digest, normalize_metric_view
from src.common.metric_views import (
    MAX_DEFINITION_LENGTH, metric_view_entity_id, parse_metric_view_definition,
)
from src.common.notification_i18n import notification_i18n_data
from src.controller.metric_views_manager import (
    MetricViewNotFoundError, UserTokenRequiredError, _uc_fqn,
)
from src.db_models.metric_view_change_requests import MetricViewChangeRequestDb
from src.models.metric_view_change_requests import (
    CodedNote, MetricViewChangeRequestCreate, MetricViewChangeRequestDetail,
    MetricViewChangeRequestRead,
)
from src.models.notifications import Notification, NotificationType
from src.repositories.assets_repository import asset_repo
from src.repositories.entity_owners_repository import resolve_owner_emails
from src.repositories.metric_view_change_requests_repository import (
    metric_view_change_requests_repo,
)
from src.repositories.notification_repository import notification_repo

logger = get_logger(__name__)

AUDIT_FEATURE = 'assets'
DELIVERY_SUBDIR = 'metric_views'
MANUAL_TITLE_KEY = 'notifications:metricViewChangeManual.title'
MANUAL_DESCRIPTION_KEY = 'notifications:metricViewChangeManual.description'
FAILED_TITLE_KEY = 'notifications:metricViewChangeFailed.title'
FAILED_DESCRIPTION_KEY = 'notifications:metricViewChangeFailed.description'
FAILED_APPLIED_TITLE_KEY = 'notifications:metricViewChangeFailed.titleApplied'
FAILED_APPLIED_DESCRIPTION_KEY = 'notifications:metricViewChangeFailed.descriptionApplied'

# A request still ``approved`` this long after its delivery started was cut off (the
# process stopped): Direct's statement waits at most 10 minutes for the warehouse.
DELIVERY_STALE_AFTER = timedelta(minutes=30)
# Deliveries of a request, the first one included; then a cut-off one is failed.
MAX_DELIVERY_ATTEMPTS = 3
INTERRUPTED_CODE = 'metric_view_delivery_interrupted'

_UUID = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
# A three-part table name (possibly backquoted), as opposed to a SQL query
_TABLE_NAME = re.compile(r'^(`[^`]+`|[\w-]+)(\.(`[^`]+`|[\w-]+)){2}$')


class ChangeRequestError(CodedValueError):
    """A refused change request action; ``http_status`` is the HTTP status of the answer."""

    def __init__(self, code: str, message: str, http_status: int = 400, **params: Any):
        super().__init__(message, **params)
        self.code = code
        self.http_status = http_status


class _DeliveryError(Exception):
    def __init__(self, code: str, message: str, **params: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.params = params


@dataclass(frozen=True)
class _DirectTarget:
    """What Direct delivery needs of a request, read before the session lets go of it."""
    id: str
    fqn: str
    requested_by: str
    proposed_definition: str
    base_digest: str
    proposed_digest: str

    @classmethod
    def of(cls, row: MetricViewChangeRequestDb) -> '_DirectTarget':
        return cls(id=str(row.id), fqn=row.metric_view_fqn, requested_by=row.requested_by,
                   proposed_definition=row.proposed_definition, base_digest=row.base_digest,
                   proposed_digest=row.proposed_digest)


def _mode_label(modes: List[str], details: Dict[str, Any]) -> str:
    """The delivery modes as stored: Direct in dry run is ``direct_dry_run``."""
    dry_run = bool(details.get('direct', {}).get('dry_run'))
    return ','.join('direct_dry_run' if m == 'direct' and dry_run else m for m in modes)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """An aware UTC datetime; SQLite returns naive values, stored as UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _note(code: str, message: str, **params: Any) -> Dict[str, Any]:
    return {'code': code, 'message': message, 'params': params}


def _quote_identifier(part: str) -> str:
    return '`' + part.replace('`', '``') + '`'


def build_ddl(fqn: str, definition: str) -> str:
    """The statement that replaces the definition of the metric view ``fqn``.

    ``ALTER VIEW`` replaces the whole definition, so the full proposed YAML is
    sent between ``$$`` (the pre-checks refuse a YAML containing ``$$``).
    """
    name = '.'.join(_quote_identifier(p) for p in fqn.split('.'))
    return f"ALTER VIEW {name} AS $$\n{definition.rstrip()}\n$$"


def delivery_filename(fqn: str, extension: str) -> str:
    """The file a metric view's definition is delivered to: one per view, named by its FQN."""
    safe = re.sub(r'[^A-Za-z0-9._-]', '_', fqn.lower()).strip('.') or 'metric_view'
    return f"{safe}.{extension}"


def is_group_principal(owner: Optional[str]) -> bool:
    """Whether a Unity Catalog owner names a group.

    Unity Catalog gives users as their email and service principals as their
    application id (a UUID); any other principal is read as a group.
    """
    value = (owner or '').strip()
    return bool(value) and '@' not in value and not _UUID.match(value)


def _field_names(spec: Dict[str, Any]) -> List[str]:
    return [f['name'] for kind in ('dimensions', 'measures') for f in spec.get(kind) or []]


def validate_proposal(definition: str) -> Dict[str, Any]:
    """The parsed proposal, or a coded ``ChangeRequestError`` (422) saying why it can't be."""
    if not definition or not definition.strip():
        raise ChangeRequestError('metric_view_definition_invalid',
                                 'The proposed definition is empty.', 422, reason='empty')
    if len(definition) > MAX_DEFINITION_LENGTH:
        raise ChangeRequestError(
            'metric_view_definition_invalid', 'The proposed definition is too long.', 422,
            reason='too_long', limit=MAX_DEFINITION_LENGTH,
        )
    try:
        yaml.safe_load(definition)
    except yaml.MarkedYAMLError as e:
        mark = e.problem_mark or e.context_mark
        params = {'line': mark.line + 1, 'column': mark.column + 1} if mark else {}
        raise ChangeRequestError(
            'metric_view_definition_invalid_yaml', 'The proposed definition is not valid YAML.',
            422, **params,
        )
    except yaml.YAMLError:
        raise ChangeRequestError('metric_view_definition_invalid_yaml',
                                 'The proposed definition is not valid YAML.', 422)
    except RecursionError:
        raise ChangeRequestError('metric_view_definition_invalid',
                                 'The proposed definition is nested too deeply.', 422,
                                 reason='too_deep')
    spec = parse_metric_view_definition(definition)
    if spec is None:
        raise ChangeRequestError(
            'metric_view_definition_invalid',
            'The proposed definition is not a metric view definition (a YAML mapping).', 422,
            reason='not_mapping',
        )
    if not spec.get('source'):
        raise ChangeRequestError('metric_view_definition_source_missing',
                                 'The proposed definition has no source.', 422)
    if '$$' in definition:
        raise ChangeRequestError(
            'metric_view_definition_dollar_quote',
            "The proposed definition can't contain '$$': it is delivered between '$$'.", 422,
        )
    seen = set()
    for name in _field_names(spec):
        key = name.casefold()
        if key in seen:
            raise ChangeRequestError(
                'metric_view_duplicate_field',
                f"The field name '{name}' is used more than once.", 422, field=name,
            )
        seen.add(key)
    return spec


def _digest(spec: Dict[str, Any]) -> str:
    return definition_digest(normalize_metric_view(spec))


def _audit(action: str, request: MetricViewChangeRequestDb, username: Optional[str],
           success: bool = True, **details: Any) -> None:
    """Audit a step of a request, with its id, the view's FQN and both digests."""
    try:
        from src.controller.audit_manager import log_system_action
        log_system_action(
            username=username or 'system', feature=AUDIT_FEATURE, action=action,
            success=success,
            details={
                'request_id': str(request.id),
                'asset_id': str(request.asset_id),
                'metric_view_fqn': request.metric_view_fqn,
                'base_digest': request.base_digest,
                'proposed_digest': request.proposed_digest,
                **details,
            },
        )
    except Exception:  # The audit never changes the outcome of the request
        logger.error("Could not audit %s of metric view change request %s", action,
                     request.id, exc_info=True)


def to_read(row: MetricViewChangeRequestDb) -> MetricViewChangeRequestRead:
    return MetricViewChangeRequestRead(**_read_fields(row))


def _read_fields(row: MetricViewChangeRequestDb) -> Dict[str, Any]:
    error = None
    if row.error_code:
        params = dict(row.error_params or {})
        message = params.pop('message', None) or row.error_code
        error = CodedNote(code=row.error_code, message=message, params=params)
    return dict(
        id=row.id, asset_id=row.asset_id, metric_view_fqn=row.metric_view_fqn,
        status=row.status, justification=row.justification, base_digest=row.base_digest,
        proposed_digest=row.proposed_digest, proposed_definition=row.proposed_definition,
        warnings=[CodedNote(**w) for w in row.warnings or []], error=error,
        delivery_mode=row.delivery_mode, delivery_reference=row.delivery_reference,
        workflow_execution_id=row.workflow_execution_id, requested_by=row.requested_by,
        decided_by=row.decided_by, decision_message=row.decision_message,
        created_at=row.created_at, submitted_at=row.submitted_at, decided_at=row.decided_at,
        delivered_at=row.delivered_at, applied_at=row.applied_at,
        ddl=build_ddl(row.metric_view_fqn, row.proposed_definition),
    )


class MetricViewChangeRequestsManager:
    def __init__(self, db: Session, links_manager: Any = None):
        self._db = db
        self._repo = metric_view_change_requests_repo
        self._links = links_manager

    # ------------------------------------------------------------------ reads

    def list_for_asset(self, asset_id: UUID) -> List[MetricViewChangeRequestRead]:
        return [to_read(row) for row in self._repo.list_for_asset(self._db, asset_id)]

    def get(self, asset_id: UUID, request_id: UUID) -> MetricViewChangeRequestDetail:
        row = self._get_row(asset_id, request_id)
        return MetricViewChangeRequestDetail(
            **_read_fields(row),
            base_definition=row.base_definition,
            base_metric_view=parse_metric_view_definition(row.base_definition),
            proposed_metric_view=parse_metric_view_definition(row.proposed_definition),
        )

    def _get_row(self, asset_id: UUID, request_id: UUID) -> MetricViewChangeRequestDb:
        row = self._repo.get_for_asset(self._db, asset_id, request_id)
        if row is None:
            raise ChangeRequestError('metric_view_change_request_not_found',
                                     'The change request was not found.', 404,
                                     requestId=str(request_id))
        return row

    def read_metric_view(self, asset_id: UUID, ws_client: Optional[WorkspaceClient]):
        """The asset's metric view as Unity Catalog returns it to the user: (fqn, table)."""
        asset = asset_repo.get(self._db, id=asset_id)
        fqn = _uc_fqn(asset.location) if asset is not None else None
        if asset is None or fqn is None or (asset.platform or '').lower() != 'databricks' \
                or ws_client is None:
            raise MetricViewNotFoundError(
                'This asset is not a Unity Catalog metric view.', assetId=str(asset_id)
            )
        try:
            table = ws_client.tables.get(full_name=fqn)
        except Unauthenticated:
            raise UserTokenRequiredError(
                "Unity Catalog didn't accept the user's Databricks token. Sign in again."
            )
        except (NotFound, PermissionDenied, BadRequest):
            raise MetricViewNotFoundError(
                'The metric view was not found in Unity Catalog, or access was denied.',
                assetId=str(asset_id),
            )
        if getattr(table, 'table_type', None) != TableType.METRIC_VIEW:
            raise MetricViewNotFoundError(
                'This asset is not a Unity Catalog metric view.', assetId=str(asset_id)
            )
        return fqn, table

    # ------------------------------------------------------------------ draft

    def create_draft(
        self, asset_id: UUID, ws_client: Optional[WorkspaceClient],
        body: MetricViewChangeRequestCreate, user_email: str,
    ) -> MetricViewChangeRequestDetail:
        """A draft against the definition Unity Catalog returns to the user now."""
        spec = validate_proposal(body.definition)
        fqn, table = self.read_metric_view(asset_id, ws_client)
        base_definition = getattr(table, 'view_definition', None) or ''
        base_spec = parse_metric_view_definition(base_definition)
        if base_spec is None:
            raise ChangeRequestError(
                'metric_view_base_unreadable',
                "The metric view's current definition can't be parsed, so a change can't be "
                "proposed against it.", 409,
            )
        base_digest, proposed_digest = _digest(base_spec), _digest(spec)
        if base_digest == proposed_digest:
            raise ChangeRequestError(
                'metric_view_definition_unchanged',
                'The proposed definition is the same as the current one.', 422,
            )
        row = MetricViewChangeRequestDb(
            id=uuid4(), asset_id=asset_id, metric_view_fqn=metric_view_entity_id(fqn),
            base_definition=base_definition, base_digest=base_digest,
            base_owner=getattr(table, 'owner', None),
            proposed_definition=body.definition, proposed_digest=proposed_digest,
            justification=(body.justification or '').strip() or None, status='draft',
            warnings=self._removed_linked_fields(fqn, base_spec, spec),
            requested_by=user_email,
        )
        self._db.add(row)
        self._db.flush()
        self._db.commit()
        _audit('METRIC_VIEW_CHANGE_REQUEST_CREATED', row, user_email)
        return self.get(asset_id, row.id)

    def _removed_linked_fields(
        self, fqn: str, base_spec: Dict[str, Any], spec: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """A warning for each field with concept links that is in the base but not proposed."""
        if self._links is None:
            return []
        try:
            removed = self._links.list_for_metric_view(fqn, spec).removed_fields
        except Exception:
            logger.warning("Could not list the concept links of %s", fqn, exc_info=True)
            return []
        in_base = {name.casefold() for name in _field_names(base_spec)}
        return [
            _note('metric_view_linked_field_removed',
                  f"The field '{field.name}' has concept links and is removed.",
                  field=field.name, links=len(field.links))
            for field in removed if field.name.casefold() in in_base
        ]

    # ----------------------------------------------------------------- submit

    def submit(
        self, asset_id: UUID, request_id: UUID, ws_client: Optional[WorkspaceClient],
        user_email: str,
    ) -> MetricViewChangeRequestRead:
        """Run the pre-checks as the user and start the review workflow."""
        row = self._get_row(asset_id, request_id)
        if row.requested_by.lower() != (user_email or '').lower():
            raise ChangeRequestError('metric_view_change_request_not_requester',
                                     'Only the requester can submit this change request.', 403)
        if row.status != 'draft':
            raise ChangeRequestError('metric_view_change_request_not_draft',
                                     'Only a draft can be submitted.', 409, status=row.status)
        spec = validate_proposal(row.proposed_definition)
        fqn, table = self.read_metric_view(asset_id, ws_client)
        current = parse_metric_view_definition(getattr(table, 'view_definition', None) or '')
        if current is None or _digest(current) != row.base_digest:
            raise ChangeRequestError(
                'metric_view_base_stale',
                'The metric view changed in Unity Catalog since this draft was written. '
                'Write a new draft against the current definition.', 409,
            )
        warnings = self._check_materialization(ws_client, table, row, current, spec)
        warnings += self._removed_linked_fields(fqn, current, spec)
        warnings += self._check_direct_owner(getattr(table, 'owner', None))

        now = _now()
        row.warnings = warnings
        row.status = 'in_review'
        row.submitted_at = now
        # A resubmitted draft starts a new review: an earlier clarification no longer shows
        row.decided_by = row.decided_at = row.decision_message = None
        self._db.flush()
        self._db.commit()
        _audit('METRIC_VIEW_CHANGE_REQUEST_SUBMITTED', row, user_email,
               warnings=[w['code'] for w in warnings])

        execution_id = self._start_review(row, fqn, spec, user_email)
        if execution_id is None:
            row.status = 'draft'
            row.submitted_at = None
            self._db.commit()
            _audit('METRIC_VIEW_CHANGE_REQUEST_SUBMITTED', row, user_email, success=False,
                   error_code='metric_view_change_no_approval')
            raise ChangeRequestError(
                'metric_view_change_no_approval',
                'No active workflow asks for an approval of metric view change requests, so '
                'the request stays a draft. An admin can activate one in Workflows.', 409,
            )
        row.workflow_execution_id = execution_id
        self._db.commit()
        return to_read(row)

    def _check_direct_owner(self, owner: Optional[str]) -> List[Dict[str, Any]]:
        """A warning when Direct delivery is on and the app can't be shown to own the view."""
        modes = self._delivery_modes()
        if 'direct' not in modes:
            return []
        from src.common.config import get_settings
        if get_settings().DELIVERY_DIRECT_DRY_RUN or not owner:
            return []
        try:
            from src.controller.delivery_service import get_delivery_service
            grant_manager = get_delivery_service().grant_manager
            me = grant_manager.workspace_client.current_user.me() if grant_manager else None
            if me is None:
                return []
            principals = {(me.user_name or '').lower()}
            principals |= {(g.display or '').lower() for g in me.groups or []}
        except Exception:
            logger.warning("Could not read the identity of the app to check ownership",
                           exc_info=True)
            return []
        if owner.lower() in principals:
            return []
        return [_note('metric_view_direct_not_owner',
                      'Direct delivery runs as the app, which does not own this metric view '
                      'and is not in its owning group, so the statement may be refused.',
                      owner=owner)]

    def _check_materialization(
        self, ws_client: WorkspaceClient, table: Any, row: MetricViewChangeRequestDb,
        current: Dict[str, Any], spec: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """The documented constraints of materialized metric views.

        Returns warnings for what the user can't see.
        """
        owner = getattr(table, 'owner', None)
        if (current.get('materialization') or spec.get('materialization')) \
                and row.base_owner and owner and owner != row.base_owner:
            raise ChangeRequestError(
                'metric_view_owner_changed',
                "The owner of this materialized metric view changed since the draft was "
                "written. Write a new draft.", 409, owner=owner,
            )
        if not spec.get('materialization'):
            return []
        if is_group_principal(owner):
            raise ChangeRequestError(
                'metric_view_materialized_group_owner',
                'A materialized metric view cannot be owned by a group.', 422, owner=owner,
            )
        sources = [spec.get('source')] + [j.get('source') for j in spec.get('joins') or []]
        warnings: List[Dict[str, Any]] = []
        for source in dict.fromkeys(s.strip() for s in sources if isinstance(s, str)):
            warnings += self._check_materialized_source(ws_client, source)
        return warnings

    def _check_materialized_source(self, ws_client: WorkspaceClient,
                                   source: str) -> List[Dict[str, Any]]:
        not_checked = [_note(
            'metric_view_source_not_checked',
            f"The source '{source}' could not be checked for row filters, column masks and "
            "ABAC policies.", source=source,
        )]
        if not _TABLE_NAME.match(source):
            return not_checked
        name = source.replace('`', '')
        try:
            info = ws_client.tables.get(full_name=name)
        except (NotFound, PermissionDenied, BadRequest, Unauthenticated):
            return not_checked
        secured = None
        if getattr(info, 'row_filter', None) is not None:
            secured = 'row_filter'
        elif any(getattr(c, 'mask', None) is not None
                 for c in getattr(info, 'columns', None) or []):
            secured = 'column_mask'
        else:
            try:
                policies = ws_client.policies.list_policies(
                    on_securable_type='TABLE', on_securable_fullname=name, include_inherited=True,
                )
                if next(iter(policies), None) is not None:
                    secured = 'abac_policy'
            except Exception:
                logger.info("ABAC policies of %s could not be listed", name, exc_info=True)
                return not_checked
        if secured:
            raise ChangeRequestError(
                'metric_view_materialized_source_secured',
                f"A materialized metric view can't use the source '{source}': it has a "
                f"{secured.replace('_', ' ')}.", 422, source=source, kind=secured,
            )
        return []

    def _start_review(self, row: MetricViewChangeRequestDb, fqn: str, spec: Dict[str, Any],
                      user_email: str) -> Optional[str]:
        """Fire the review trigger; the id of the execution paused for approval, else None."""
        from src.common.workflow_triggers import get_trigger_registry
        from src.models.process_workflows import EntityType, ExecutionStatus

        entity_data = {
            'request_id': str(row.id),
            'asset_id': str(row.asset_id),
            'metric_view_fqn': row.metric_view_fqn,
            'justification': row.justification,
            'base_digest': row.base_digest,
            'proposed_digest': row.proposed_digest,
            'proposed_definition': row.proposed_definition,
            'dimensions': len(spec.get('dimensions') or []),
            'measures': len(spec.get('measures') or []),
            'warnings': [w['code'] for w in row.warnings or []],
            'requester_email': user_email,
        }
        try:
            executions = get_trigger_registry(self._db).on_request_definition_change(
                entity_type=EntityType.METRIC_VIEW, entity_id=str(row.asset_id),
                entity_name=fqn, entity_data=entity_data, user_email=user_email,
                blocking=True,
            )
        except Exception:
            logger.error("The review of metric view change request %s could not start",
                         row.id, exc_info=True)
            if not self._db.is_active:
                self._db.rollback()
            return None
        paused = [e for e in executions if e.status == ExecutionStatus.PAUSED]
        return paused[0].id if paused else None

    # ----------------------------------------------------------------- cancel

    def cancel(self, asset_id: UUID, request_id: UUID, user_email: str,
               is_admin: bool = False) -> MetricViewChangeRequestRead:
        """End a draft or a request in review; its paused workflow is cancelled."""
        row = self._get_row(asset_id, request_id)
        if not is_admin and row.requested_by.lower() != (user_email or '').lower():
            raise ChangeRequestError('metric_view_change_request_not_requester',
                                     'Only the requester can cancel this change request.', 403)
        previous = row.status
        if previous not in ('draft', 'in_review') or not self._repo.set_status_if(
            self._db, row, previous, {'status': 'cancelled', 'decided_at': _now()},
        ):
            raise ChangeRequestError('metric_view_change_request_not_cancellable',
                                     'This change request can no longer be cancelled.', 409,
                                     status=row.status)
        if previous == 'in_review' and row.workflow_execution_id:
            self._cancel_execution(row.workflow_execution_id, user_email)
        self._db.commit()
        _audit('METRIC_VIEW_CHANGE_REQUEST_CANCELLED', row, user_email, previous_status=previous)
        return to_read(row)

    def _cancel_execution(self, execution_id: str, user_email: str) -> None:
        """Cancel the paused review and close its approval notifications."""
        import json
        from src.db_models.process_workflows import WorkflowExecutionDb
        from src.common.workflow_approvals import open_execution_approvals

        execution = self._db.get(WorkflowExecutionDb, execution_id)
        if execution is not None and execution.status == 'paused':
            execution.status = 'cancelled'
            execution.finished_at = _now()
        # Read ones too: an approver who opened the notification still sees it
        # in My actions until it is handled (same rule as the workflow routes)
        for notification in open_execution_approvals(self._db, execution_id):
            try:
                payload = notification.action_payload
                payload = json.loads(payload) if isinstance(payload, str) else (payload or {})
            except (TypeError, ValueError):
                continue
            if payload.get('execution_id') == execution_id:
                payload.update({'handled': True, 'decision': 'cancelled',
                                'handled_by': user_email})
                notification.action_payload = json.dumps(payload)
                notification.read = True
        self._db.flush()

    # --------------------------------------------------------------- decision

    def on_workflow_completed(
        self, request_id: Optional[str], *, approved: Optional[bool],
        responded_by: Optional[str], execution_id: Optional[str] = None,
        clarified: bool = False,
    ) -> None:
        """Record the review's decision and deliver an approved request.

        Called by the workflow executor when the review workflow ends. A request
        that is no longer in review (cancelled, or decided by another workflow)
        is left alone. Only an approval by someone other than the requester is
        delivered.
        """
        try:
            row = self._repo.get(self._db, id=UUID(str(request_id)))
        except (TypeError, ValueError):
            row = None
        if row is None or row.status != 'in_review':
            logger.info("Metric view change request %s is not in review; decision ignored",
                        request_id)
            return
        now = _now()
        values: Dict[str, Any] = {'decided_by': responded_by, 'decided_at': now,
                                  'decision_message': self._decision_message(execution_id)}
        if clarified:
            # A clarification is no decision, but no workflow is left to decide: the
            # request goes back to a draft (not rejected) with the approver's message,
            # and the requester answers it by submitting it again
            if self._repo.set_status_if(self._db, row, 'in_review',
                                        {**values, 'status': 'draft', 'submitted_at': None}):
                self._db.commit()
                _audit('METRIC_VIEW_CHANGE_REQUEST_CLARIFIED', row, responded_by,
                       execution_id=execution_id)
            return
        own = bool(responded_by) and responded_by.lower() == row.requested_by.lower()
        if approved and not own:
            if self._repo.set_status_if(self._db, row, 'in_review', {
                **values, 'status': 'approved',
                'delivery_details': _attempt_details(1, now),
            }):
                self._db.commit()
                _audit('METRIC_VIEW_CHANGE_REQUEST_APPROVED', row, responded_by,
                       execution_id=execution_id)
                # Not in the approver's request: Direct can wait minutes for a warehouse
                start_delivery(str(row.id))
            return
        if approved:
            values.update(error_code='own_change_request_approval', error_params={
                'message': "The requester can't approve their own change request."})
        elif approved is None:
            values.update(error_code='metric_view_change_no_approval', error_params={
                'message': 'The review ended without an approval decision.'})
        if self._repo.set_status_if(self._db, row, 'in_review', {**values, 'status': 'rejected'}):
            self._db.commit()
            _audit('METRIC_VIEW_CHANGE_REQUEST_REJECTED', row, responded_by,
                   execution_id=execution_id, error_code=values.get('error_code'))

    def _decision_message(self, execution_id: Optional[str]) -> Optional[str]:
        """The reason the approver gave, from the review's last approval step."""
        if not execution_id:
            return None
        try:
            from src.db_models.process_workflows import WorkflowStepExecutionDb
            import json
            steps = self._db.query(WorkflowStepExecutionDb).filter(
                WorkflowStepExecutionDb.execution_id == execution_id,
            ).all()
            for step in reversed(steps):
                data = step.result_data
                data = json.loads(data) if isinstance(data, str) else (data or {})
                if 'approval_result' in data:
                    reason = data.get('reason') or data.get('message')
                    return str(reason)[:4000] if reason else None
        except Exception:
            logger.warning("Could not read the decision of execution %s", execution_id,
                           exc_info=True)
        return None

    # --------------------------------------------------------------- delivery

    def _delivery_modes(self) -> List[str]:
        """The active delivery modes (Direct, Indirect, Manual); Manual when none is."""
        from src.common.config import get_settings
        settings = get_settings()
        modes = [m for m, on in (('direct', settings.DELIVERY_MODE_DIRECT),
                                 ('indirect', settings.DELIVERY_MODE_INDIRECT),
                                 ('manual', settings.DELIVERY_MODE_MANUAL)) if on]
        return modes or ['manual']

    def deliver_approved(self, request_id: str) -> None:
        """Deliver the request if it is still ``approved`` (nothing else delivered it)."""
        row = self._repo.get(self._db, id=UUID(str(request_id)))
        if row is None or row.status != 'approved':
            logger.info("Metric view change request %s is not approved; not delivered",
                        request_id)
            return
        self.deliver(row)

    def deliver(self, row: MetricViewChangeRequestDb) -> None:
        """Deliver an approved request; ``delivered`` or ``failed`` with a coded error.

        Direct runs first: it is the step that can't be undone, so nothing is
        written or notified when it fails. A dry run (``DELIVERY_DIRECT_DRY_RUN``)
        applies nothing: the statement is logged and the request delivered with
        the mode ``direct_dry_run`` (and ``details.direct.dry_run``), so nothing
        stays approved with no way to close it.
        """
        modes = self._delivery_modes()
        ddl = build_ddl(row.metric_view_fqn, row.proposed_definition)
        details: Dict[str, Any] = {}
        references: List[str] = []
        read_back: Optional[str] = None
        try:
            if 'direct' in modes:
                # Outside the savepoint, with the transaction ended first: the statement
                # can wait minutes for a warehouse to start and needs no database, so no
                # pooled connection is held meanwhile. Still first, as nothing undoes it.
                target = _DirectTarget.of(row)
                self._db.commit()
                direct = self._deliver_direct(target, ddl)
                read_back = direct.pop('read_back_definition', None)
                details['direct'] = direct
                if not direct['dry_run']:
                    references.append(target.fqn)
            # A savepoint: a failed delivery drops the notifications it created. The
            # files of Indirect come last (it puts them back itself when a write
            # fails), so no later step can fail and leave them behind.
            with self._db.begin_nested():
                if 'manual' in modes:
                    recipients = self._deliver_manual(row, ddl)
                    details['manual'] = {'recipients': recipients}
                    references += recipients
                if 'indirect' in modes:
                    files = self._deliver_indirect(row, ddl)
                    details['indirect'] = {'files': files}
                    references = files + references
        except Exception as exc:
            e = exc if isinstance(exc, _DeliveryError) else _DeliveryError(
                'metric_view_delivery_failed', 'The change could not be delivered.')
            if not isinstance(exc, _DeliveryError):
                logger.error("Delivery of metric view change request %s failed", row.id,
                             exc_info=True)
            if not self._db.is_active:
                self._db.rollback()
            applied = bool(details.get('direct')) and not details['direct']['dry_run']
            row.status = 'failed'
            row.delivery_mode = _mode_label(modes, details)
            if applied:
                # The view has the definition: the drift check adopts it as the baseline
                row.delivered_at = _now()
            # Undone: the savepoint dropped the notifications and Indirect put its
            # files back (its error names any it could not). A statement Direct
            # already ran can't be: it stays on record, and the next drift check
            # sees it.
            row.delivery_details = {'direct': details['direct']} if applied else None
            row.error_code = e.code
            row.error_params = {'message': e.message, **e.params,
                                **({'applied_directly': True} if applied else {})}
            self._db.commit()
            _audit('METRIC_VIEW_CHANGE_REQUEST_DELIVERY_FAILED', row, row.decided_by,
                   success=False, delivery_mode=row.delivery_mode, error_code=e.code,
                   applied_directly=applied)
            if applied:
                self._record_baseline(row, read_back)
            self._notify_failed(row)
            return
        dry_run = bool(details.get('direct', {}).get('dry_run'))
        row.delivery_mode = _mode_label(modes, details)
        row.delivery_details = details
        row.status = 'delivered'
        row.delivered_at = _now()
        row.delivery_reference = ', '.join(references)[:1000] or None
        if 'direct' in details and not dry_run:
            details['direct']['read_back'] = self._read_back_state(row, read_back)
            row.delivery_details = {**details}
        self._db.commit()
        _audit('METRIC_VIEW_CHANGE_REQUEST_DELIVERED', row, row.decided_by,
               delivery_mode=row.delivery_mode, delivery_reference=row.delivery_reference,
               **({'dry_run': True} if dry_run else {}))
        if 'direct' in details and not dry_run and details['direct']['read_back'] != 'unreadable':
            self._record_baseline(row, read_back)

    def fail_interrupted(self, row: MetricViewChangeRequestDb, attempts: int) -> bool:
        """Fail a request whose deliveries were all cut off; False when it was decided meanwhile.

        With Direct on, the view is read as the app first: when it has the proposed
        definition, the statement ran, and the request says so (``applied_directly``)
        as any failure after Direct does, so the drift check adopts it.
        """
        modes = self._delivery_modes()
        read_back: Optional[str] = None
        if 'direct' in modes:
            from src.controller.delivery_service import get_delivery_service
            try:
                read_back = self._read_as_app(get_delivery_service(), row.metric_view_fqn)
            except (RuntimeError, _DeliveryError):
                logger.warning("Could not read %s back for an interrupted delivery",
                               row.metric_view_fqn)
        spec = parse_metric_view_definition(read_back or '')
        applied = spec is not None and _digest(spec) == row.proposed_digest
        now = _now()
        values: Dict[str, Any] = {
            'status': 'failed', 'delivery_mode': _mode_label(modes, {}),
            'error_code': INTERRUPTED_CODE,
            'error_params': {
                'message': f"The delivery was cut off {attempts} times (the app stopped), "
                           f"so it was not tried again.",
                'attempts': attempts, **({'applied_directly': True} if applied else {}),
            },
            'delivery_details': ({'direct': {'dry_run': False, 'already_applied': True,
                                             'read_back': 'matches'}} if applied else None),
        }
        if applied:
            values['delivered_at'] = now
        if not self._repo.set_status_if(self._db, row, 'approved', values):
            return False
        self._db.commit()
        _audit('METRIC_VIEW_CHANGE_REQUEST_DELIVERY_FAILED', row, row.decided_by,
               success=False, delivery_mode=row.delivery_mode, error_code=INTERRUPTED_CODE,
               applied_directly=applied, attempts=attempts)
        if applied:
            self._record_baseline(row, read_back)
        self._notify_failed(row)
        return True

    def _read_back_state(self, row: MetricViewChangeRequestDb, read_back: Optional[str]) -> str:
        """Whether the definition read after Direct delivery is the proposed one."""
        spec = parse_metric_view_definition(read_back or '')
        if spec is None:
            return 'unreadable'
        return 'matches' if _digest(spec) == row.proposed_digest else 'differs'

    def _record_baseline(self, row: MetricViewChangeRequestDb, read_back: Optional[str]) -> None:
        """Check the view with the definition just read: a match becomes the baseline.

        The drift check adopts a delivered request whose digest it reads back; a
        definition that differs is reported as drift like any other change.
        """
        from src.controller.metric_view_baselines_manager import MetricViewBaselinesManager
        try:
            MetricViewBaselinesManager(self._db).check(
                row.metric_view_fqn, parse_metric_view_definition(read_back or ''),
                asset_id=row.asset_id, user_email=row.decided_by,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            logger.warning("Could not record the baseline of %s after Direct delivery",
                           row.metric_view_fqn, exc_info=True)

    @staticmethod
    def _read_as_app(service: Any, fqn: str) -> Optional[str]:
        """The view's definition read as the app (None when it can't be read).

        Raises ``metric_view_delivery_direct_unavailable`` without the app's client.
        """
        grant_manager = service.grant_manager
        ws = grant_manager.workspace_client if grant_manager else None
        if ws is None:
            # A configuration problem, not an unreadable view
            raise _DeliveryError('metric_view_delivery_direct_unavailable',
                                 'Direct delivery is not available.')
        try:
            table = ws.tables.get(full_name=fqn)
            return getattr(table, 'view_definition', None) or ''
        except Exception:
            logger.warning("Could not read %s as the app", fqn, exc_info=True)
            return None

    def _check_base_unchanged(self, service: Any, target: _DirectTarget) -> Optional[str]:
        """Refuse to replace a definition other than the one the reviewers approved against.

        Read as the app, which applies the statement, right before it. Fails closed:
        a definition that can't be read is no reason to apply. A dry run applies
        nothing, so it reads nothing. Returns the definition when it already is the
        proposed one (a delivery resumed after its statement ran): nothing to run.
        """
        from src.common.config import get_settings
        if get_settings().DELIVERY_DIRECT_DRY_RUN:
            return None
        definition = self._read_as_app(service, target.fqn)
        current = parse_metric_view_definition(definition or '')
        if current is None:
            raise _DeliveryError(
                'metric_view_delivery_base_unreadable',
                'The current definition could not be read, so nothing was applied.')
        if _digest(current) == target.proposed_digest:
            return definition
        if _digest(current) != target.base_digest:
            raise _DeliveryError(
                'metric_view_base_stale',
                'The metric view changed in Unity Catalog since this change was written, '
                'so nothing was applied. Write a new draft.')

    def _deliver_direct(self, target: _DirectTarget, ddl: str) -> Dict[str, Any]:
        """The ``ALTER VIEW`` run on a SQL warehouse (``DeliveryService`` Direct mode)."""
        from src.controller.delivery_service import (
            DeliveryChangeType, DeliveryMode, DeliveryPayload, get_delivery_service,
        )
        try:
            service = get_delivery_service()
        except RuntimeError:
            raise _DeliveryError('metric_view_delivery_direct_unavailable',
                                 'Direct delivery is not available.')
        applied = self._check_base_unchanged(service, target)
        if applied is not None:
            logger.info("%s already has the proposed definition: no statement run", target.fqn)
            return {'dry_run': False, 'already_applied': True,
                    'read_back_definition': applied}
        results = service.deliver(DeliveryPayload(
            change_type=DeliveryChangeType.METRIC_VIEW_UPDATE, entity_type='MetricView',
            entity_id=target.fqn, user=target.requested_by,
            data={'request_id': target.id, 'fqn': target.fqn, 'ddl': ddl,
                  'definition': target.proposed_definition},
        ), modes=[DeliveryMode.DIRECT]).results
        result = results[0] if results else None
        if result is None or not result.success:
            details = result.details if result else {}
            raise _DeliveryError(
                details.get('error_code') or 'metric_view_delivery_direct_unavailable',
                'The statement could not be run on the SQL warehouse.',
                **(details.get('error_params') or {}),
            )
        return {'dry_run': bool(result.details.get('dry_run')),
                'read_back_definition': result.details.get('read_back_definition')}

    def _deliver_indirect(self, row: MetricViewChangeRequestDb, ddl: str) -> List[str]:
        """The YAML and the DDL in the Git working copy (``DeliveryService``)."""
        from src.controller.delivery_service import (
            DeliveryChangeType, DeliveryMode, DeliveryPayload, get_delivery_service,
        )
        try:
            service = get_delivery_service()
        except RuntimeError:
            raise _DeliveryError('metric_view_delivery_git_unavailable',
                                 'The Git repository for Indirect delivery is not available.')
        results = service.deliver(DeliveryPayload(
            change_type=DeliveryChangeType.METRIC_VIEW_UPDATE, entity_type='MetricView',
            entity_id=row.metric_view_fqn, user=row.requested_by,
            data={'request_id': str(row.id), 'fqn': row.metric_view_fqn,
                  'definition': row.proposed_definition, 'ddl': ddl},
        ), modes=[DeliveryMode.INDIRECT]).results
        result = results[0] if results else None
        if result is None or not result.success:
            code = (result.details.get('error_code') if result else None) \
                or 'metric_view_delivery_failed'
            params = (result.details.get('error_params') if result else None) or {}
            message = 'The definition could not be written to the Git repository.'
            if code == 'metric_view_delivery_restore_failed':
                message += (f" These files could not be put back as they were: "
                            f"{params.get('files')}.")
            raise _DeliveryError(code, message, **params)
        return [f"{DELIVERY_SUBDIR}/{name}" for name in result.details.get('files') or []]

    def _deliver_manual(self, row: MetricViewChangeRequestDb, ddl: str) -> List[str]:
        """A notification with the DDL to the asset's owners (else to the approver)."""
        recipients = resolve_owner_emails(self._db, 'asset', str(row.asset_id)) \
            or [r for r in [row.decided_by] if r]
        if not recipients:
            raise _DeliveryError('metric_view_delivery_no_recipient',
                                 'Nobody could be notified to run the statement.')
        description = (
            f"The change request for the metric view {row.metric_view_fqn} was approved. "
            f"Run this statement to apply it:\n\n{ddl}"
        )
        data = notification_i18n_data(MANUAL_TITLE_KEY, MANUAL_DESCRIPTION_KEY,
                                      fqn=row.metric_view_fqn, ddl=ddl)
        try:
            for recipient in recipients:
                notification_repo.create(self._db, obj_in=Notification(
                    id=str(uuid4()), type=NotificationType.ACTION_REQUIRED,
                    title='Apply the metric view change', subtitle=row.metric_view_fqn,
                    description=description, link=f'/assets/{row.asset_id}',
                    recipient=recipient, created_at=_now(), data=data,
                ))
        except Exception:
            logger.error("Could not notify the owners of %s", row.metric_view_fqn,
                         exc_info=True)
            raise _DeliveryError('metric_view_delivery_notification_failed',
                                 'The owners could not be notified.')
        return recipients

    def _notify_failed(self, row: MetricViewChangeRequestDb) -> None:
        """Tell the requester; when Direct already applied it, say so, so nobody redoes it."""
        if (row.error_params or {}).get('applied_directly'):
            title = 'Metric view change applied, a later step failed'
            description = (f"The approved change request for the metric view "
                           f"{row.metric_view_fqn} was applied to Unity Catalog by Direct "
                           f"delivery, but a later delivery step failed. Don't propose the "
                           f"same change again.")
            keys = (FAILED_APPLIED_TITLE_KEY, FAILED_APPLIED_DESCRIPTION_KEY)
        else:
            title = 'Metric view change not delivered'
            description = (f"The approved change request for the metric view "
                           f"{row.metric_view_fqn} could not be delivered.")
            keys = (FAILED_TITLE_KEY, FAILED_DESCRIPTION_KEY)
        try:
            notification_repo.create(self._db, obj_in=Notification(
                id=str(uuid4()), type=NotificationType.WARNING,
                title=title, subtitle=row.metric_view_fqn, description=description,
                link=f'/assets/{row.asset_id}', recipient=row.requested_by,
                created_at=_now(),
                data=notification_i18n_data(*keys, fqn=row.metric_view_fqn),
            ))
            self._db.commit()
        except Exception:
            logger.error("Could not tell %s that the delivery failed", row.requested_by,
                         exc_info=True)


# --------------------------------------------------------- delivery in the background

# Requests this process is delivering: one delivery of a request at a time here, and
# the resume leaves them alone.
_delivering: set = set()
_delivering_lock = threading.Lock()


def _attempt_details(attempts: int, started: datetime) -> Dict[str, Any]:
    """``delivery_details`` of an approved request: its delivery attempts so far."""
    return {'attempts': attempts, 'attempt_started_at': started.isoformat()}


def _attempt_of(row: MetricViewChangeRequestDb) -> Tuple[Optional[datetime], int]:
    """When the current delivery of an approved request started, and its attempt number."""
    details = row.delivery_details if isinstance(row.delivery_details, dict) else {}
    started = None
    try:
        started = datetime.fromisoformat(str(details['attempt_started_at']))
    except (KeyError, TypeError, ValueError):
        pass
    try:
        attempts = max(1, int(details.get('attempts') or 1))
    except (TypeError, ValueError):
        attempts = 1
    return _utc(started or row.decided_at), attempts


def is_delivering(request_id: str) -> bool:
    with _delivering_lock:
        return request_id in _delivering


def start_delivery(
    request_id: str, session_factory: Optional[Callable[[], Session]] = None,
) -> Optional[threading.Thread]:
    """Deliver the approved request in a daemon thread with a session of its own.

    The thread, or None when this process is already delivering the request. A
    process that stops meanwhile leaves the request ``approved``:
    ``resume_stale_deliveries`` picks it up.
    """
    with _delivering_lock:
        if request_id in _delivering:
            return None
        _delivering.add(request_id)
    thread = threading.Thread(target=_deliver_in_thread, args=(request_id, session_factory),
                              name=f'metric-view-delivery-{request_id[:8]}', daemon=True)
    try:
        thread.start()
    except Exception:
        with _delivering_lock:
            _delivering.discard(request_id)
        raise
    return thread


def _deliver_in_thread(request_id: str,
                       session_factory: Optional[Callable[[], Session]]) -> None:
    from src.common.database import get_session_factory, manager_session_scope
    try:
        db = (session_factory or get_session_factory())()
    except Exception:
        logger.error("No session to deliver metric view change request %s", request_id,
                     exc_info=True)
        with _delivering_lock:
            _delivering.discard(request_id)
        return
    try:
        # The manager singletons' sessions, as in the scheduler's thread (#1152)
        with manager_session_scope():
            MetricViewChangeRequestsManager(db).deliver_approved(request_id)
    except Exception:
        logger.error("Delivery of metric view change request %s broke", request_id,
                     exc_info=True)
        db.rollback()
    finally:
        db.close()
        with _delivering_lock:
            _delivering.discard(request_id)


def resume_stale_deliveries(
    db: Session, now: Optional[datetime] = None,
    session_factory: Optional[Callable[[], Session]] = None,
) -> int:
    """Deliver again the approved requests whose delivery was cut off; their number.

    Run with the overdue approval scan, once per workflow scheduler slot across
    instances. A delivery was cut off when its request is still ``approved``
    ``DELIVERY_STALE_AFTER`` after the delivery started and this process isn't
    delivering it. The attempt is counted (a conditional update: a decision
    meanwhile wins) and delivered in the background; after ``MAX_DELIVERY_ATTEMPTS``
    the request is failed instead (``fail_interrupted``).
    """
    now = _utc(now) or _now()
    manager = MetricViewChangeRequestsManager(db)
    handled = 0
    for row in metric_view_change_requests_repo.list_with_status(db, 'approved'):
        request_id = str(row.id)
        started, attempts = _attempt_of(row)
        if (started is not None and started > now - DELIVERY_STALE_AFTER) \
                or is_delivering(request_id):
            continue
        if attempts >= MAX_DELIVERY_ATTEMPTS:
            handled += int(manager.fail_interrupted(row, attempts))
            continue
        if metric_view_change_requests_repo.set_status_if(
            db, row, 'approved', {'delivery_details': _attempt_details(attempts + 1, now)},
        ):
            db.commit()
            _audit('METRIC_VIEW_CHANGE_REQUEST_DELIVERY_RESUMED', row, None,
                   attempt=attempts + 1)
            start_delivery(request_id, session_factory)
            handled += 1
    return handled


def adopt_applied_request(
    db: Session, fqn: str, digest: str,
) -> Optional[Tuple[MetricViewChangeRequestDb, datetime]]:
    """The delivered request whose definition Unity Catalog now has, marked applied.

    Called by the drift check with the digest just read: when a delivered
    request proposed exactly this definition, it is the one that was applied
    (by the owner, or by a merged pull request). Returns it with the time, or
    None when no delivered request matches.
    """
    row = metric_view_change_requests_repo.delivered_with_digest(db, fqn, digest)
    if row is None:
        return None
    now = _now()
    row.applied_at = now
    db.flush()
    _audit('METRIC_VIEW_CHANGE_REQUEST_APPLIED', row, None)
    return row, now
