"""Delivery Service for multi-mode change propagation.

This service orchestrates the delivery of governance changes across
multiple modes: Direct, Indirect, and Manual.

Updated: 2026-01-24 14:47
"""

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from src.common.config import Settings, get_settings
from src.common.logging import get_logger

if TYPE_CHECKING:
    from src.common.git import GitService
    from src.controller.grant_manager import GrantManager
    from src.controller.notifications_manager import NotificationsManager

logger = get_logger(__name__)


class DeliveryMode(str, Enum):
    """Delivery modes for governance changes."""
    DIRECT = "direct"      # Apply changes directly via SDK
    INDIRECT = "indirect"  # Persist as YAML in Git repository
    MANUAL = "manual"      # Create notifications for manual action


class DeliveryChangeType(str, Enum):
    """Types of changes that can be delivered."""
    GRANT = "grant"              # Grant access to an asset
    REVOKE = "revoke"            # Revoke access from an asset
    TAG_ASSIGN = "tag_assign"    # Assign tag to an asset
    TAG_REMOVE = "tag_remove"    # Remove tag from an asset
    # Data Contracts
    CONTRACT_CREATE = "contract_create"  # Create data contract
    CONTRACT_UPDATE = "contract_update"  # Update data contract
    CONTRACT_DELETE = "contract_delete"  # Delete data contract
    # Data Products
    PRODUCT_CREATE = "product_create"    # Create data product
    PRODUCT_UPDATE = "product_update"    # Update data product
    PRODUCT_DELETE = "product_delete"    # Delete data product
    # Data Domains
    DOMAIN_CREATE = "domain_create"      # Create data domain
    DOMAIN_UPDATE = "domain_update"      # Update data domain
    DOMAIN_DELETE = "domain_delete"      # Delete data domain
    # Roles
    ROLE_CREATE = "role_create"          # Create role
    ROLE_UPDATE = "role_update"          # Update role permissions
    ROLE_DELETE = "role_delete"          # Delete role
    # Tags
    TAG_CREATE = "tag_create"            # Create tag namespace
    TAG_UPDATE = "tag_update"            # Update tag namespace
    TAG_DELETE = "tag_delete"            # Delete tag namespace
    # Metric views (#1124): a new YAML definition, delivered as YAML + ALTER VIEW DDL
    METRIC_VIEW_UPDATE = "metric_view_update"
    # Asset descriptions (#1702): a table, view or column comment in Unity Catalog
    DESCRIPTION_UPDATE = "description_update"


# Where Indirect writes descriptions: one YAML file per table or view
DESCRIPTION_SUBDIR = 'descriptions'


def description_filename(table_fqn: str) -> str:
    """The file a table's descriptions are delivered to: one per table, named by its FQN.

    Unity Catalog names are case-insensitive, so the name is lowercased. A name
    with characters a file name can't keep gets a digest of the name, so two
    tables never share a file (``a b`` and ``a_b``).
    """
    lowered = table_fqn.lower()
    safe = re.sub(r'[^a-z0-9._-]', '_', lowered).strip('.') or 'table'
    if safe != lowered:
        safe += '-' + hashlib.sha256(lowered.encode('utf-8')).hexdigest()[:10]
    return f"{safe}.yaml"


def description_payload(
    *,
    entity_id: str,
    table_fqn: str,
    column_name: Optional[str],
    description: Optional[str],
    previous: Optional[str] = None,
    user: Optional[str] = None,
    entity_type: str = "Asset",
) -> 'DeliveryPayload':
    """A ``DESCRIPTION_UPDATE`` payload: set the comment of ``table_fqn`` (or of its column).

    ``description`` is the new text, normalised as Unity Catalog stores it
    (``uc_comments.normalize_comment``): an empty or blank one removes the comment.
    ``previous`` is what Ontos had before, for the record (Manual shows it).
    Raises ``ValueError`` for a name that isn't ``catalog.schema.table`` (blanks
    around a part are dropped), an empty column name, or a text with a NUL
    character (Unity Catalog stores none, and the statement wouldn't be valid).
    """
    from src.common.uc_comments import normalize_comment

    parts = [p.strip() for p in (table_fqn or '').split('.')]
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"Not a catalog.schema.table name: {table_fqn!r}")
    if column_name is not None:
        column_name = column_name.strip()
        if not column_name:
            raise ValueError("The column name is empty")
    text = normalize_comment(description)
    if text and '\x00' in text:
        raise ValueError("The description contains a NUL character")
    return DeliveryPayload(
        change_type=DeliveryChangeType.DESCRIPTION_UPDATE,
        entity_type=entity_type,
        entity_id=entity_id,
        data={
            'table_fqn': '.'.join(parts),
            'column_name': column_name,
            'description': text,
            'previous': normalize_comment(previous),
        },
        user=user,
    )


@dataclass
class DeliveryPayload:
    """Payload for a delivery change."""
    change_type: DeliveryChangeType
    entity_type: str  # e.g., "DataContract", "Dataset", "Tag"
    entity_id: str
    data: Dict[str, Any] = field(default_factory=dict)
    user: Optional[str] = None
    timestamp: Optional[datetime] = None
    
    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = datetime.utcnow()


@dataclass
class DeliveryResult:
    """Result of a delivery operation."""
    success: bool
    mode: DeliveryMode
    change_type: DeliveryChangeType
    entity_type: str
    entity_id: str
    message: Optional[str] = None
    error: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "mode": self.mode.value,
            "change_type": self.change_type.value,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "message": self.message,
            "error": self.error,
            "details": self.details,
        }


@dataclass
class DeliveryResults:
    """Aggregated results from all delivery modes."""
    results: List[DeliveryResult] = field(default_factory=list)
    
    @property
    def all_success(self) -> bool:
        return all(r.success for r in self.results)
    
    @property
    def any_success(self) -> bool:
        return any(r.success for r in self.results)
    
    @property
    def errors(self) -> List[str]:
        return [r.error for r in self.results if r.error]
    
    def add(self, result: DeliveryResult) -> None:
        self.results.append(result)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "all_success": self.all_success,
            "any_success": self.any_success,
            "results": [r.to_dict() for r in self.results],
            "errors": self.errors,
        }


class DeliveryService:
    """Service for orchestrating delivery of governance changes.
    
    Supports multiple delivery modes that can be active simultaneously:
    - Direct: Apply changes directly to Unity Catalog via SDK
    - Indirect: Persist changes as YAML files in Git repository
    - Manual: Create notifications for admin to apply changes manually
    """
    
    def __init__(
        self,
        settings: Optional[Settings] = None,
        git_service: Optional['GitService'] = None,
        grant_manager: Optional['GrantManager'] = None,
        notifications_manager: Optional['NotificationsManager'] = None,
        workspace_client: Optional[Any] = None,
    ):
        """Initialize the delivery service.
        
        Args:
            settings: Application settings
            git_service: Git service for indirect mode
            grant_manager: Grant manager for direct mode
            notifications_manager: Notifications manager for manual mode
            workspace_client: The app's own (service principal) workspace client,
                for direct mode's SQL statements (descriptions)
        """
        self._settings = settings or get_settings()
        self._git_service = git_service
        self._grant_manager = grant_manager
        self._notifications_manager = notifications_manager
        self._workspace_client = workspace_client
    
    def set_git_service(self, git_service: 'GitService') -> None:
        """Set the Git service for indirect mode."""
        self._git_service = git_service
    
    def set_grant_manager(self, grant_manager: 'GrantManager') -> None:
        """Set the grant manager for direct mode."""
        self._grant_manager = grant_manager
    
    def set_notifications_manager(self, notifications_manager: 'NotificationsManager') -> None:
        """Set the notifications manager for manual mode."""
        self._notifications_manager = notifications_manager

    def set_workspace_client(self, workspace_client: Any) -> None:
        """Set the app's (service principal) workspace client for direct mode."""
        self._workspace_client = workspace_client
    
    def get_active_modes(self) -> List[DeliveryMode]:
        """Get list of currently active delivery modes.
        
        Reads fresh settings to pick up runtime changes.
        
        Returns:
            List of active DeliveryMode values
        """
        # Get fresh settings to pick up any changes made at runtime
        settings = get_settings()
        modes = []
        if settings.DELIVERY_MODE_DIRECT:
            modes.append(DeliveryMode.DIRECT)
        if settings.DELIVERY_MODE_INDIRECT:
            modes.append(DeliveryMode.INDIRECT)
        if settings.DELIVERY_MODE_MANUAL:
            modes.append(DeliveryMode.MANUAL)
        return modes
    
    def deliver(
        self,
        payload: DeliveryPayload,
        modes: Optional[List[DeliveryMode]] = None,
    ) -> DeliveryResults:
        """Deliver a change across all active modes.
        
        Args:
            payload: The change payload to deliver
            modes: Optional list of modes to use. If None, uses configured modes.
            
        Returns:
            DeliveryResults containing results from each mode
        """
        results = DeliveryResults()
        active_modes = modes if modes is not None else self.get_active_modes()
        
        if not active_modes:
            logger.warning("No delivery modes are active")
            return results
        
        logger.info(
            f"Delivering {payload.change_type.value} for {payload.entity_type}:{payload.entity_id} "
            f"via modes: {[m.value for m in active_modes]}"
        )
        
        for mode in active_modes:
            try:
                result = self._deliver_via_mode(mode, payload)
                results.add(result)
            except Exception as e:
                logger.error(f"Error delivering via {mode.value}: {e}", exc_info=True)
                results.add(DeliveryResult(
                    success=False,
                    mode=mode,
                    change_type=payload.change_type,
                    entity_type=payload.entity_type,
                    entity_id=payload.entity_id,
                    error=str(e)
                ))
        
        return results
    
    def _deliver_via_mode(
        self,
        mode: DeliveryMode,
        payload: DeliveryPayload,
    ) -> DeliveryResult:
        """Deliver a change via a specific mode.
        
        Args:
            mode: The delivery mode to use
            payload: The change payload
            
        Returns:
            DeliveryResult for this mode
        """
        if mode == DeliveryMode.DIRECT:
            return self._deliver_direct(payload)
        elif mode == DeliveryMode.INDIRECT:
            return self._deliver_indirect(payload)
        elif mode == DeliveryMode.MANUAL:
            return self._deliver_manual(payload)
        else:
            raise ValueError(f"Unknown delivery mode: {mode}")
    
    def _deliver_direct(self, payload: DeliveryPayload) -> DeliveryResult:
        """Deliver change directly to Unity Catalog.
        
        Args:
            payload: The change payload
            
        Returns:
            DeliveryResult
        """
        if payload.change_type == DeliveryChangeType.DESCRIPTION_UPDATE:
            return self._deliver_description_direct(payload)

        if not self._grant_manager:
            return DeliveryResult(
                success=False,
                mode=DeliveryMode.DIRECT,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                error="Grant manager not available"
            )
        
        is_dry_run = self._settings.DELIVERY_DIRECT_DRY_RUN
        
        try:
            if payload.change_type == DeliveryChangeType.GRANT:
                result = self._grant_manager.apply_grant(
                    payload.data,
                    dry_run=is_dry_run
                )
            elif payload.change_type == DeliveryChangeType.REVOKE:
                result = self._grant_manager.apply_revoke(
                    payload.data,
                    dry_run=is_dry_run
                )
            else:
                # Other change types not directly applicable
                return DeliveryResult(
                    success=True,
                    mode=DeliveryMode.DIRECT,
                    change_type=payload.change_type,
                    entity_type=payload.entity_type,
                    entity_id=payload.entity_id,
                    message="Change type not applicable for direct mode",
                    details={"skipped": True}
                )
            
            return DeliveryResult(
                success=result.get('success', True),
                mode=DeliveryMode.DIRECT,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                message="Applied" if not is_dry_run else "Dry-run completed",
                details={"dry_run": is_dry_run, **result}
            )
            
        except Exception as e:
            logger.error(f"Direct delivery failed: {e}", exc_info=True)
            return DeliveryResult(
                success=False,
                mode=DeliveryMode.DIRECT,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                error=str(e)
            )
    
    def _deliver_indirect(self, payload: DeliveryPayload) -> DeliveryResult:
        """Deliver change to Git repository as YAML.
        
        Args:
            payload: The change payload
            
        Returns:
            DeliveryResult
        """
        if payload.change_type == DeliveryChangeType.METRIC_VIEW_UPDATE:
            return self._deliver_metric_view_files(payload)
        if payload.change_type == DeliveryChangeType.DESCRIPTION_UPDATE:
            return self._deliver_description_file(payload)

        if not self._git_service:
            return DeliveryResult(
                success=False,
                mode=DeliveryMode.INDIRECT,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                error="Git service not available",
                details={"error_code": "delivery_git_unavailable"},
            )
        
        if not self._git_service.is_cloned:
            return DeliveryResult(
                success=False,
                mode=DeliveryMode.INDIRECT,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                error="Git repository not cloned",
                details={"error_code": "delivery_git_unavailable"},
            )
        
        try:
            # Get appropriate file model for the entity type
            from src.file_models import FileModelRegistry
            
            file_model = FileModelRegistry.get(payload.entity_type)
            
            if file_model:
                # Serialize and save using file model
                subdir = file_model.SUBDIRECTORY
                
                if file_model.ONE_FILE_PER_RECORD:
                    # Create individual file for this entity
                    # The payload.data should contain the entity object or dict
                    entity = payload.data.get('entity')
                    if entity:
                        filename = file_model.get_filename(entity)
                        yaml_dict = file_model.to_yaml_dict(entity)
                        wrapped = file_model.wrap_as_resource(entity, yaml_dict)
                        success = self._git_service.save_yaml(filename, wrapped, subdir=subdir)
                    else:
                        # Fallback: save raw data
                        filename = f"{payload.entity_id}.yaml"
                        success = self._git_service.save_yaml(filename, payload.data, subdir=subdir)
                else:
                    # Would need to update the single file with all entities
                    # This is more complex, log and continue
                    filename = file_model.get_filename()
                    success = self._git_service.save_yaml(filename, payload.data, subdir=subdir)
            else:
                # No file model, save raw change data
                subdir = "changes"
                filename = f"{payload.change_type.value}-{payload.entity_id}-{payload.timestamp.strftime('%Y%m%d%H%M%S')}.yaml"
                change_data = {
                    "changeType": payload.change_type.value,
                    "entityType": payload.entity_type,
                    "entityId": payload.entity_id,
                    "timestamp": payload.timestamp.isoformat(),
                    "user": payload.user,
                    "data": payload.data,
                }
                success = self._git_service.save_yaml(filename, change_data, subdir=subdir)
            
            if success:
                return DeliveryResult(
                    success=True,
                    mode=DeliveryMode.INDIRECT,
                    change_type=payload.change_type,
                    entity_type=payload.entity_type,
                    entity_id=payload.entity_id,
                    message="Saved to Git repository",
                    details={"filename": filename, "subdir": subdir}
                )
            else:
                return DeliveryResult(
                    success=False,
                    mode=DeliveryMode.INDIRECT,
                    change_type=payload.change_type,
                    entity_type=payload.entity_type,
                    entity_id=payload.entity_id,
                    error="Failed to save YAML file",
                    details={"error_code": "delivery_git_write_failed"},
                )
            
        except Exception as e:
            logger.error(f"Indirect delivery failed: {e}", exc_info=True)
            return DeliveryResult(
                success=False,
                mode=DeliveryMode.INDIRECT,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                error=str(e)
            )
    
    def _deliver_metric_view_files(self, payload: DeliveryPayload) -> DeliveryResult:
        """Write a metric view's YAML and its ``ALTER VIEW`` DDL to the Git working copy.

        ``payload.data`` has ``fqn``, ``definition`` (the YAML, written as is) and
        ``ddl``. One file pair per metric view (``metric_views/<fqn>.yaml`` and
        ``.sql``), so the repository's history is the view's. Nothing is
        committed or pushed: proposing the change as a pull request is #1106's.
        ``details`` has the file names, or a coded ``error_code`` with its
        ``error_params``.

        The pair is written all or nothing: when a write fails, the files are
        put back as they were (removed when they were new); a file that can't be
        is ``metric_view_delivery_restore_failed`` with its path in ``files``.
        """
        from src.controller.metric_view_change_requests_manager import (
            DELIVERY_SUBDIR, delivery_filename,
        )

        def failed(code: str, error: str, **params: Any) -> DeliveryResult:
            return DeliveryResult(
                success=False, mode=DeliveryMode.INDIRECT, change_type=payload.change_type,
                entity_type=payload.entity_type, entity_id=payload.entity_id, error=error,
                details={'error_code': code, 'error_params': params},
            )

        git_service = self._git_service
        if not git_service or not git_service.is_cloned:
            return failed('metric_view_delivery_git_unavailable',
                          'Git repository not available or not cloned')
        fqn = payload.data.get('fqn') or payload.entity_id
        files = [
            (delivery_filename(fqn, 'yaml'), payload.data.get('definition') or ''),
            (delivery_filename(fqn, 'sql'), (payload.data.get('ddl') or '') + '\n'),
        ]
        try:
            # What each file holds now (None: missing), to put it back on a failure
            earlier = {name: git_service.load_text(name, subdir=DELIVERY_SUBDIR)
                       for name, _ in files}
        except Exception:
            logger.error("Could not read the metric view files of %s", fqn, exc_info=True)
            return failed('metric_view_delivery_write_failed', 'Failed to read a file')
        for done, (filename, text) in enumerate(files, start=1):
            if git_service.save_text(filename, text, subdir=DELIVERY_SUBDIR):
                continue
            # The one that failed too: a failed write may have truncated it
            attempted = [name for name, _ in files[:done]]
            unrestored = self._restore_files(earlier, attempted, DELIVERY_SUBDIR)
            if unrestored:
                listed = ', '.join(f"{DELIVERY_SUBDIR}/{name}" for name in unrestored)
                logger.error("Metric view files not put back after a failed write: %s", listed)
                return failed('metric_view_delivery_restore_failed',
                              'Failed to write a file and to put back the files written',
                              files=listed)
            return failed('metric_view_delivery_write_failed', 'Failed to write a file')
        return DeliveryResult(
            success=True, mode=DeliveryMode.INDIRECT, change_type=payload.change_type,
            entity_type=payload.entity_type, entity_id=payload.entity_id,
            message="Saved to Git repository",
            details={'files': [name for name, _ in files], 'subdir': DELIVERY_SUBDIR},
        )

    @staticmethod
    def _description_statement(payload: DeliveryPayload) -> str:
        """The ``COMMENT ON`` statement that makes Unity Catalog hold the payload's text."""
        from src.common.uc_comments import comment_statement

        data = payload.data
        return comment_statement(data['table_fqn'], data.get('column_name'), data.get('description'))

    @staticmethod
    def _description_target(payload: DeliveryPayload) -> str:
        data = payload.data
        column = data.get('column_name')
        return f"{data['table_fqn']}.{column}" if column else data['table_fqn']

    def _description_failed(
        self, payload: DeliveryPayload, mode: DeliveryMode, code: str, error: str, **params: Any
    ) -> DeliveryResult:
        return DeliveryResult(
            success=False, mode=mode, change_type=payload.change_type,
            entity_type=payload.entity_type, entity_id=payload.entity_id, error=error,
            details={'error_code': code, 'error_params': params},
        )

    def _deliver_description_direct(self, payload: DeliveryPayload) -> DeliveryResult:
        """Set the comment in Unity Catalog as the app's service principal (``COMMENT ON``).

        Direct mode is for an approved change (#1702): a user's own edit keeps
        writing as the user (``UcDescriptionSyncManager``). With
        ``DELIVERY_DIRECT_DRY_RUN`` the statement is returned, not run. A failure
        is coded ``description_delivery_direct_*`` with the reason from
        :mod:`src.common.uc_comments` (e.g. ``permission_denied``).
        """
        from src.common.uc_comments import CommentWriteError, set_comment

        statement = self._description_statement(payload)
        target = self._description_target(payload)
        # The service's settings, as the grant path reads them
        settings = self._settings
        if getattr(settings, 'DELIVERY_DIRECT_DRY_RUN', False):
            return DeliveryResult(
                success=True, mode=DeliveryMode.DIRECT, change_type=payload.change_type,
                entity_type=payload.entity_type, entity_id=payload.entity_id,
                message="Dry-run completed",
                details={'dry_run': True, 'statement': statement, 'target': target},
            )
        if self._workspace_client is None:
            return self._description_failed(
                payload, DeliveryMode.DIRECT, 'description_delivery_direct_unavailable',
                'Workspace client not available', target=target)
        warehouse_id = getattr(settings, 'DATABRICKS_WAREHOUSE_ID', None)
        if not warehouse_id:
            return self._description_failed(
                payload, DeliveryMode.DIRECT, 'description_delivery_direct_no_warehouse',
                'No SQL warehouse configured', target=target)
        data = payload.data
        try:
            set_comment(self._workspace_client, warehouse_id, data['table_fqn'],
                        data.get('column_name'), data.get('description'))
        except CommentWriteError as e:
            logger.warning("Direct description delivery to %s failed (%s)", target, e.reason)
            return self._description_failed(
                payload, DeliveryMode.DIRECT, 'description_delivery_direct_failed',
                str(e), target=target, reason=e.reason)
        return DeliveryResult(
            success=True, mode=DeliveryMode.DIRECT, change_type=payload.change_type,
            entity_type=payload.entity_type, entity_id=payload.entity_id,
            message="Applied", details={'dry_run': False, 'statement': statement, 'target': target},
        )

    def _deliver_description_file(self, payload: DeliveryPayload) -> DeliveryResult:
        """Write the description into the table's YAML file in the Git working copy.

        One file per table or view (``descriptions/<fqn>.yaml``), holding its
        comment and its columns' comments, so the repository's history is the
        table's. An empty description removes the entry. Nothing is committed or
        pushed, as for metric views. Names compare case-insensitively, as in Unity
        Catalog: the file keeps one entry per column, under the latest spelling. A
        file that isn't this table's (another ``table``, or no mapping where one
        is expected) is left alone: ``description_delivery_file_conflict``.
        """
        import yaml

        mode = DeliveryMode.INDIRECT
        git_service = self._git_service
        if not git_service or not git_service.is_cloned:
            return self._description_failed(
                payload, mode, 'description_delivery_git_unavailable',
                'Git repository not available or not cloned')
        data = payload.data
        fqn = data['table_fqn']
        column = data.get('column_name')
        text = data.get('description')
        filename = description_filename(fqn)
        try:
            earlier = git_service.load_text(filename, subdir=DESCRIPTION_SUBDIR)
            doc = yaml.safe_load(earlier) if earlier else None
        except Exception:
            logger.error("Could not read the description file of %s", fqn, exc_info=True)
            return self._description_failed(
                payload, mode, 'description_delivery_write_failed', 'Failed to read the file')
        if doc is None:
            doc = {}
        columns = doc.get('columns', {}) if isinstance(doc, dict) else None
        if (
            not isinstance(doc, dict)
            or str(doc.get('table', fqn)).lower() != fqn.lower()
            or not isinstance(columns, dict)
        ):
            return self._description_failed(
                payload, mode, 'description_delivery_file_conflict',
                "The file is not this table's description file",
                file=f"{DESCRIPTION_SUBDIR}/{filename}")
        doc['table'] = fqn
        if column:
            # One entry per column whatever its spelling
            columns = {k: v for k, v in columns.items() if str(k).lower() != column.lower()}
            if text:
                columns[column] = text
            if columns:
                doc['columns'] = columns
            else:
                doc.pop('columns', None)
        elif text:
            doc['comment'] = text
        else:
            doc.pop('comment', None)
        # The table first, then its comment and the columns, in a stable order
        ordered = {k: doc[k] for k in ('table', 'comment', 'columns') if k in doc}
        ordered.update({k: v for k, v in doc.items() if k not in ordered})
        body = yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True, default_flow_style=False)
        if not git_service.save_text(filename, body, subdir=DESCRIPTION_SUBDIR):
            return self._description_failed(
                payload, mode, 'description_delivery_write_failed', 'Failed to write the file')
        return DeliveryResult(
            success=True, mode=mode, change_type=payload.change_type,
            entity_type=payload.entity_type, entity_id=payload.entity_id,
            message="Saved to Git repository",
            details={'files': [filename], 'subdir': DESCRIPTION_SUBDIR,
                     'target': self._description_target(payload)},
        )

    def _restore_files(
        self, earlier: Dict[str, Optional[str]], filenames: List[str], subdir: str
    ) -> List[str]:
        """Put files back to their ``earlier`` text (removed when None); those that can't be."""
        unrestored = []
        for filename in filenames:
            before = earlier[filename]
            try:
                if self._git_service.load_text(filename, subdir=subdir) == before:
                    continue
                if before is None:
                    restored = self._git_service.delete_file(filename, subdir=subdir)
                else:
                    restored = self._git_service.save_text(filename, before, subdir=subdir)
            except Exception:
                logger.error("Could not put back %s/%s", subdir, filename, exc_info=True)
                restored = False
            if not restored:
                unrestored.append(filename)
        return unrestored

    def _deliver_manual(self, payload: DeliveryPayload) -> DeliveryResult:
        """Create notification for manual delivery.
        
        Args:
            payload: The change payload
            
        Returns:
            DeliveryResult
        """
        if not self._notifications_manager:
            return DeliveryResult(
                success=False,
                mode=DeliveryMode.MANUAL,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                error="Notifications manager not available"
            )
        
        try:
            # Build notification message
            title = self._build_manual_notification_title(payload)
            message = self._build_manual_notification_message(payload)
            details: Dict[str, Any] = {"title": title, "message": message}
            if payload.change_type == DeliveryChangeType.DESCRIPTION_UPDATE:
                # The statement to run, for the caller's notification (as for metric views)
                details["statement"] = self._description_statement(payload)
                details["target"] = self._description_target(payload)
            
            # TODO: Create notification for admins - requires DB session
            # For now, just log the manual action
            logger.info(f"Manual delivery requested: {title} - {message}")
            
            return DeliveryResult(
                success=True,
                mode=DeliveryMode.MANUAL,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                message="Manual action logged (notification pending DB session)",
                details=details,
            )
            
        except Exception as e:
            logger.error(f"Manual delivery failed: {e}", exc_info=True)
            return DeliveryResult(
                success=False,
                mode=DeliveryMode.MANUAL,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                error=str(e)
            )
    
    def _build_manual_notification_title(self, payload: DeliveryPayload) -> str:
        """Build notification title for manual delivery."""
        titles = {
            DeliveryChangeType.GRANT: f"Grant Access: {payload.entity_type}",
            DeliveryChangeType.REVOKE: f"Revoke Access: {payload.entity_type}",
            DeliveryChangeType.TAG_ASSIGN: f"Assign Tag: {payload.entity_type}",
            DeliveryChangeType.TAG_REMOVE: f"Remove Tag: {payload.entity_type}",
            DeliveryChangeType.CONTRACT_UPDATE: "Update Data Contract",
            DeliveryChangeType.PRODUCT_UPDATE: "Update Data Product",
            DeliveryChangeType.ROLE_UPDATE: "Update Role Permissions",
        }
        if payload.change_type == DeliveryChangeType.DESCRIPTION_UPDATE:
            return f"Update Description: {self._description_target(payload)}"
        return titles.get(payload.change_type, f"Action Required: {payload.change_type.value}")
    
    def _build_manual_notification_message(self, payload: DeliveryPayload) -> str:
        """Build notification message for manual delivery."""
        base = f"Manual action required for {payload.entity_type} (ID: {payload.entity_id}).\n\n"
        
        if payload.change_type == DeliveryChangeType.GRANT:
            principal = payload.data.get('principal', 'Unknown')
            privileges = payload.data.get('privileges', [])
            target = payload.data.get('target', payload.entity_id)
            base += f"Grant {', '.join(privileges)} to {principal} on {target}"
        elif payload.change_type == DeliveryChangeType.REVOKE:
            principal = payload.data.get('principal', 'Unknown')
            target = payload.data.get('target', payload.entity_id)
            base += f"Revoke access from {principal} on {target}"
        elif payload.change_type == DeliveryChangeType.DESCRIPTION_UPDATE:
            target = self._description_target(payload)
            verb = "Set" if payload.data.get('description') else "Remove"
            base += f"{verb} the Unity Catalog comment of {target}. Run:\n\n"
            base += self._description_statement(payload)
            if payload.data.get('previous'):
                base += f"\n\nPrevious description: {payload.data['previous']}"
        else:
            base += f"Change type: {payload.change_type.value}\n"
            base += f"Data: {payload.data}"
        
        if payload.user:
            base += f"\n\nRequested by: {payload.user}"
        
        return base


# Global delivery service instance
_delivery_service: Optional[DeliveryService] = None


def init_delivery_service(
    settings: Optional[Settings] = None,
    git_service: Optional['GitService'] = None,
    grant_manager: Optional['GrantManager'] = None,
    notifications_manager: Optional['NotificationsManager'] = None,
    workspace_client: Optional[Any] = None,
) -> DeliveryService:
    """Initialize the global delivery service instance."""
    global _delivery_service
    _delivery_service = DeliveryService(
        settings=settings,
        git_service=git_service,
        grant_manager=grant_manager,
        notifications_manager=notifications_manager,
        workspace_client=workspace_client,
    )
    return _delivery_service


def get_delivery_service() -> DeliveryService:
    """Get the global delivery service instance."""
    if not _delivery_service:
        raise RuntimeError("Delivery service not initialized")
    return _delivery_service

