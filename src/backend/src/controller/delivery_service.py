"""Delivery Service for multi-mode change propagation.

This service orchestrates the delivery of governance changes across
multiple modes: Direct, Indirect, and Manual.

Updated: 2026-01-24 14:47
"""

import asyncio
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, Iterator, List, Optional

import yaml
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import SQLAlchemyError

from src.common.api_errors import CodedValueError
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
    # Access Policies
    POLICY_RELEASE = "policy_release"    # Apply a compiled Access Policy release (grants + revokes)


# Change types that remove their entity: its file is deleted, not written
DELETE_CHANGE_TYPES = frozenset({
    DeliveryChangeType.CONTRACT_DELETE,
    DeliveryChangeType.PRODUCT_DELETE,
    DeliveryChangeType.DOMAIN_DELETE,
    DeliveryChangeType.ROLE_DELETE,
    DeliveryChangeType.TAG_DELETE,
})

# Where a change of an entity type without a file model is written as is
RAW_CHANGES_SUBDIR = "changes"
_RAW_CHANGE_TIMESTAMP = re.compile(r'\d{14}\.yaml')


def _document_id(document: Dict[str, Any]) -> Optional[str]:
    """The record id of a written file: ``metadata.id``, or ``id`` (an ODPS document)."""
    metadata = document.get('metadata')
    value = (metadata.get('id') if isinstance(metadata, dict) else None) or document.get('id')
    # ``str(None)`` is what a file model writes for an entity without an id: no
    # record id, else every id-less file would be "this record's earlier file"
    text = str(value).strip() if value is not None else ''
    return text if text and text != 'None' else None


@contextmanager
def _readable_record(entity: Any) -> Iterator[Any]:
    """``entity``, or for a stored ORM object whose session is gone (a delivery that
    runs after the request) the same record read again in a short-lived session, so
    its expired columns and lazy relationships can be read."""
    state = sa_inspect(entity, raiseerr=False)
    if state is None or state.session is not None or not state.identity:
        yield entity
        return
    from src.common.database import get_session_factory

    own = get_session_factory()()
    try:
        record = own.get(type(entity), state.identity[0] if len(state.identity) == 1 else state.identity)
        if record is None:
            raise ValueError(f"{type(entity).__name__} {state.identity} not found")
        yield record
    finally:
        own.close()


def _on_event_loop() -> bool:
    """Is this the thread of a running asyncio event loop?"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _rollback_after(db: Any, error: Exception) -> None:
    """After a database error, roll ``db`` back: on Postgres its transaction is
    aborted, and every later read of the sync would fail too. Sync All only reads."""
    if not isinstance(error, SQLAlchemyError) or db is None:
        return
    try:
        db.rollback()
    except Exception:
        logger.warning("Could not roll back after a failed Sync All read", exc_info=True)


def is_delete_change(change_type: 'DeliveryChangeType') -> bool:
    return change_type in DELETE_CHANGE_TYPES


def raw_change_filename(payload: 'DeliveryPayload') -> str:
    """``<change_type>-<entity_id>-<YYYYmmddHHMMSS>.yaml``, in ``changes/``."""
    return (f"{payload.change_type.value}-{payload.entity_id}-"
            f"{payload.timestamp.strftime('%Y%m%d%H%M%S')}.yaml")


def is_raw_change_file_of(filename: str, entity_id: str) -> bool:
    """Is ``filename`` a raw change file (``raw_change_filename``) of ``entity_id``?"""
    if not entity_id:
        return False
    for change_type in DeliveryChangeType:
        prefix = f"{change_type.value}-{entity_id}-"
        if filename.startswith(prefix) and _RAW_CHANGE_TIMESTAMP.fullmatch(filename[len(prefix):]):
            return True
    return False
@dataclass
class DeliveryPayload:
    """Payload for a delivery change."""
    change_type: DeliveryChangeType
    entity_type: str  # e.g., "DataContract", "Dataset", "Tag"
    entity_id: str
    data: Dict[str, Any] = field(default_factory=dict)
    user: Optional[str] = None
    timestamp: Optional[datetime] = None
    # Optional DB session: lets Manual mode persist a real admin notification.
    db: Optional[Any] = field(default=None, repr=False, compare=False)
    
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


class SyncInProgressError(CodedValueError):
    """A Sync All is already running."""
    code = 'git_sync_in_progress'


class SyncUnavailableError(CodedValueError):
    """No cloned Git repository to sync to."""
    code = 'git_sync_unavailable'


@dataclass
class SyncResult:
    """The outcome of a Sync All: files written (new or changed), left as they were,
    and deleted (orphans: files of a record type with no record), and what failed."""
    written: List[str] = field(default_factory=list)
    unchanged: int = 0
    deleted: List[str] = field(default_factory=list)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    by_type: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Record files with no record that this app didn't write: left on disk
    unknown: List[str] = field(default_factory=list)

    def notices(self) -> List[Dict[str, Any]]:
        """What the sync left alone, coded: the unknown files, and the types it
        found no record of (their files are kept)."""
        notices: List[Dict[str, Any]] = []
        if self.unknown:
            notices.append({"code": "git_sync_unknown_files_left", "params": {
                "count": len(self.unknown), "files": ', '.join(self.unknown)}})
        for entity_type, counts in sorted(self.by_type.items()):
            if counts.get("prune_skipped"):
                notices.append({"code": "git_sync_no_records_files_kept",
                                "params": {"entity_type": entity_type}})
        return notices

    def to_dict(self) -> Dict[str, Any]:
        return {
            "written": len(self.written),
            "unchanged": self.unchanged,
            "deleted": len(self.deleted),
            "errors": len(self.errors),
            "unknown": len(self.unknown),
            "written_files": self.written,
            "deleted_files": self.deleted,
            "unknown_files": self.unknown,
            "error_details": self.errors,
            "notices": self.notices(),
            "by_type": self.by_type,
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
    ):
        """Initialize the delivery service.
        
        Args:
            settings: Application settings
            git_service: Git service for indirect mode
            grant_manager: Grant manager for direct mode
            notifications_manager: Notifications manager for manual mode
        """
        self._settings = settings or get_settings()
        self._git_service = git_service
        self._grant_manager = grant_manager
        self._notifications_manager = notifications_manager
        # Sync All runs one at a time
        self._sync_lock = threading.Lock()
        # Held while files of the working copy are written: by a Sync All for its
        # whole run, so a delivery waits for it and applies on top of it
        self._git_lock = threading.RLock()
        # Deliveries that came in on the event loop while the lock was held, in
        # order, by one thread (made when first needed)
        self._deferred: Optional[ThreadPoolExecutor] = None
        self._deferred_guard = threading.Lock()
    
    @property
    def is_syncing(self) -> bool:
        return self._sync_lock.locked()

    @property
    def git_lock(self) -> Any:
        """The working-copy lock: held by a Sync All for its whole run and while a
        delivery writes files; a push or pull takes it so it never runs half way
        through a sync."""
        return self._git_lock

    @property
    def last_sync_orphans(self) -> set:
        """The files Sync All deleted as orphans since the last push."""
        if not self._git_service or not self._git_service.is_cloned:
            return set()
        return set(self._git_service.orphans())

    def set_git_service(self, git_service: 'GitService') -> None:
        """Set the Git service for indirect mode."""
        self._git_service = git_service
    
    def set_grant_manager(self, grant_manager: 'GrantManager') -> None:
        """Set the grant manager for direct mode."""
        self._grant_manager = grant_manager

    @property
    def grant_manager(self) -> Optional['GrantManager']:
        """Grant manager for direct mode (also used to read live grants)."""
        return self._grant_manager
    
    def set_notifications_manager(self, notifications_manager: 'NotificationsManager') -> None:
        """Set the notifications manager for manual mode."""
        self._notifications_manager = notifications_manager
    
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
    
    def sync_all(self, db: Any) -> SyncResult:
        """Write every record of every type with a file model and a fetcher to the
        Git working copy, and delete the orphans (not committed).

        An orphan is a file in a type's directory that holds a record of that
        type (its ``kind``) that isn't one of the records written, and that this
        app wrote with that record (``GitService.owned_files``), or the type's
        legacy shared file (``LEGACY_SHARED_FILENAME``). A record file of the
        type that this app didn't write (an ODCS file a team keeps there) is
        never deleted nor written over: it is listed as ``unknown``. Files of
        other kinds (a README, what CI adds) are left alone. A type with no
        record at all prunes nothing. Personal drafts (``FileModel.is_shared``)
        aren't written, and their files are kept. A record that can't be
        written, or whose file name another record or file has, is an error;
        the others are still written.

        Raises:
            SyncInProgressError: A Sync All is running
            SyncUnavailableError: No cloned repository
        """
        if not self._git_service or not self._git_service.is_cloned:
            raise SyncUnavailableError("The Git repository is not cloned")
        if not self._sync_lock.acquire(blocking=False):
            raise SyncInProgressError("A Sync All is already running")
        try:
            with self._git_lock:
                return self._sync_all(db)
        finally:
            self._sync_lock.release()

    def _sync_all(self, db: Any) -> SyncResult:
        from src.file_models import FileModelRegistry

        result = SyncResult()
        for entity_type, fetcher in sorted(FileModelRegistry.fetchers().items()):
            file_model = FileModelRegistry.get(entity_type)
            if not file_model.ONE_FILE_PER_RECORD:
                continue
            self._sync_type(db, file_model, fetcher, result)
        self._git_service.record_orphans(result.deleted)
        logger.info("Sync All: %d written, %d unchanged, %d deleted, %d errors",
                    len(result.written), result.unchanged, len(result.deleted), len(result.errors))
        return result

    def _sync_type(self, db: Any, file_model: Any, fetcher: Any, result: SyncResult) -> None:
        from src.file_models.legacy_migration import is_legacy_file

        git = self._git_service
        subdir = file_model.SUBDIRECTORY
        kind = file_model.ENTITY_TYPE
        counts = {"written": 0, "unchanged": 0, "deleted": 0, "errors": 0, "unknown": 0}
        result.by_type[kind] = counts

        def error(code: str, path: str, record_id: Optional[str] = None) -> None:
            counts["errors"] += 1
            result.errors.append({"code": code, "entity_type": kind, "file": path,
                                  "entity_id": record_id})

        try:
            records = fetcher(db)
        except Exception as e:
            logger.error("Sync All could not read the %s records", kind, exc_info=True)
            error("git_sync_read_failed", subdir)
            _rollback_after(db, e)
            return
        # The ids of the records read: a file one of them holds is its file, never
        # written over by another record whose name makes the same file name
        live_ids = {str(getattr(record, 'id', '') or '') for record in records}
        # file name -> id of the record written to it
        expected: Dict[str, str] = {}
        # Records not written: their files stay, they aren't orphans
        kept_ids = set()
        for record in records:
            record_id = str(getattr(record, 'id', '') or '')
            try:
                if not file_model.is_shared(record):
                    # A personal draft is for its owner only: not published, and a
                    # file it has (written before this rule) isn't an orphan either
                    kept_ids.add(record_id)
                    counts["drafts"] = counts.get("drafts", 0) + 1
                    continue
                filename = file_model.get_filename(record)
                document = file_model.wrap_as_resource(record, file_model.to_yaml_dict(record))
            except Exception as e:
                logger.error("Sync All could not serialize %s %s", kind, record_id, exc_info=True)
                error("git_sync_serialize_failed", subdir, record_id)
                _rollback_after(db, e)
                kept_ids.add(record_id)
                continue
            record_id = _document_id(document) or record_id
            path = f"{subdir}/{filename}"
            if filename in expected and expected[filename] != record_id:
                error("delivery_git_filename_taken", path, record_id)
                kept_ids.add(record_id)
                continue
            holder = self._file_holder(filename, subdir, kind)
            if (git.has_file(filename, subdir=subdir) and holder != record_id
                    and (holder in live_ids or not git.is_owned(path, holder))):
                # A file of that name someone else wrote, or another record's: never
                # written over
                error("delivery_git_filename_taken", path, record_id)
                kept_ids.add(record_id)
                continue
            expected[filename] = record_id
            try:
                current = git.load_text(filename, subdir=subdir)
                if current is not None and yaml.safe_load(current) == document:
                    # Not claimed as the app's: it may be a file someone else wrote
                    counts["unchanged"] += 1
                    result.unchanged += 1
                    continue
            except Exception:
                pass  # not readable: written again
            if git.save_yaml(filename, document, subdir=subdir, record_id=record_id):
                counts["written"] += 1
                result.written.append(path)
            else:
                error("delivery_git_write_failed", path, record_id)
                kept_ids.add(record_id)

        if not records:
            # No record of the type at all (a new or the wrong database, a read
            # that came back empty): nothing is taken for an orphan, so a sync
            # never empties a directory
            if any(name != file_model.LEGACY_SHARED_FILENAME and self._holds_kind(name, subdir, kind)
                   for name in git.list_files("*.yaml", subdir=subdir)):
                counts["prune_skipped"] = True
                logger.warning("Sync All: no %s records; their files in %s/ are left as they are",
                               kind, subdir)
            return

        for filename in sorted(git.list_files("*.yaml", subdir=subdir)):
            if filename in expected:
                continue
            path = f"{subdir}/{filename}"
            if filename == file_model.LEGACY_SHARED_FILENAME:
                if kept_ids:
                    continue  # it may still hold a record that wasn't written
                if not is_legacy_file(git, filename, subdir):
                    continue  # a file of that name the delivery didn't write
            else:
                holder = self._file_holder(filename, subdir, kind)
                if holder is None and not self._holds_kind(filename, subdir, kind):
                    continue  # not a record of this type
                if holder is not None and holder in kept_ids:
                    continue
                if not git.is_owned(path, holder):
                    # A record file this app didn't write (an ODCS file a team
                    # keeps in the repository): listed, never deleted
                    counts["unknown"] += 1
                    result.unknown.append(path)
                    continue
            if git.delete_file(filename, subdir=subdir):
                counts["deleted"] += 1
                result.deleted.append(path)
            else:
                error("delivery_git_delete_failed", path)

    def _holds_kind(self, filename: str, subdir: str, kind: str) -> bool:
        """Does ``filename`` hold a record of ``kind``?"""
        try:
            text = self._git_service.load_text(filename, subdir=subdir)
            document = yaml.safe_load(text) if text else None
        except Exception:
            return False
        return isinstance(document, dict) and document.get('kind') == kind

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
            elif payload.change_type == DeliveryChangeType.POLICY_RELEASE:
                result = self._apply_release(payload.data, is_dry_run)
            elif payload.change_type == DeliveryChangeType.METRIC_VIEW_UPDATE:
                return self._apply_metric_view(payload, is_dry_run)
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
    
    def _apply_metric_view(self, payload: DeliveryPayload, dry_run: bool) -> DeliveryResult:
        """Run a metric view's ``ALTER VIEW ... AS`` on a SQL warehouse and read it back.

        ``payload.data`` has ``fqn`` and ``ddl``. Runs as the app identity (the
        grant manager's workspace client), so the app must own the view. On
        success ``details`` has ``read_back_definition`` (the stored definition
        read after the statement, None when it couldn't be read); otherwise a
        coded ``error_code`` with ``error_params``. A dry run logs the statement
        and runs nothing (``DELIVERY_DIRECT_DRY_RUN``).
        """
        fqn = payload.data.get('fqn') or payload.entity_id
        ddl = payload.data.get('ddl') or ''

        def result(success: bool, **kwargs: Any) -> DeliveryResult:
            return DeliveryResult(
                success=success, mode=DeliveryMode.DIRECT, change_type=payload.change_type,
                entity_type=payload.entity_type, entity_id=payload.entity_id, **kwargs,
            )

        def failed(code: str, error: str, **params: Any) -> DeliveryResult:
            return result(False, error=error,
                          details={'error_code': code, 'error_params': params})

        if dry_run:
            logger.info("[DRY-RUN] Would run on %s: %s", fqn, ddl)
            return result(True, message="Dry-run completed", details={'dry_run': True})
        ws = self._grant_manager.workspace_client if self._grant_manager else None
        warehouse_id = getattr(self._settings, 'DATABRICKS_WAREHOUSE_ID', None)
        if ws is None:
            return failed('metric_view_delivery_direct_unavailable',
                          'The workspace client is not available.')
        if not warehouse_id:
            return failed('metric_view_delivery_no_warehouse',
                          'No SQL warehouse is configured for Direct delivery.')
        from databricks.sdk.service.sql import ExecuteStatementRequestOnWaitTimeout
        definition = payload.data.get('definition')
        try:
            # Asynchronous: a stopped warehouse can take minutes to start, longer than a
            # synchronous wait allows. The statement is polled up to a bound instead.
            statement = ws.statement_execution.execute_statement(
                warehouse_id=warehouse_id, statement=ddl, wait_timeout='0s',
                on_wait_timeout=ExecuteStatementRequestOnWaitTimeout.CONTINUE,
            )
            statement = self._wait_for_statement(ws, statement, fqn)
        except Exception:
            # The warehouse may have run it before the error (a transport error on the
            # answer): when the view already has the proposed definition it applied
            logger.error("Direct delivery of the metric view %s failed", fqn, exc_info=True)
            if self._has_definition(ws, fqn, definition):
                return result(True, message="Applied", details={
                    'dry_run': False, 'read_back_definition': definition})
            return failed('metric_view_delivery_statement_failed',
                          'The statement could not be run.')
        state = self._statement_state(statement)
        if state != 'SUCCEEDED':
            # A statement not done within the bound is cancelled, and a cancel can race
            # with its completion: when the view already has the proposed definition it
            # applied
            status = getattr(statement, 'status', None)
            logger.error("Direct delivery of the metric view %s ended %s: %s", fqn, state,
                         getattr(getattr(status, 'error', None), 'message', None))
            if self._has_definition(ws, fqn, definition):
                return result(True, message="Applied", details={
                    'dry_run': False, 'read_back_definition': definition})
            return failed('metric_view_delivery_statement_failed',
                          'The statement did not succeed.', state=str(state))
        read_back: Optional[str] = None
        try:
            read_back = getattr(ws.tables.get(full_name=fqn), 'view_definition', None)
        except Exception:
            logger.warning("Could not read back the metric view %s", fqn, exc_info=True)
        return result(True, message="Applied",
                      details={'dry_run': False, 'read_back_definition': read_back})

    #: How long a Direct metric view statement may wait and run (a stopped warehouse
    #: starts first), and how often it is polled meanwhile.
    METRIC_VIEW_STATEMENT_TIMEOUT_S: float = 600.0
    METRIC_VIEW_STATEMENT_POLL_S: float = 5.0

    @staticmethod
    def _statement_state(statement: Any) -> Optional[str]:
        state = getattr(getattr(statement, 'status', None), 'state', None)
        return getattr(state, 'value', state)

    def _wait_for_statement(self, ws: Any, statement: Any, fqn: str) -> Any:
        """Poll a submitted statement until it ends, cancelling it after the bound.

        A poll that fails is retried until the bound: the statement keeps running
        on the warehouse either way. Returns the last statement read; past the
        bound it is still ``PENDING`` or ``RUNNING``, and cancelled.
        """
        statement_id = getattr(statement, 'statement_id', None)
        deadline = time.monotonic() + self.METRIC_VIEW_STATEMENT_TIMEOUT_S
        while self._statement_state(statement) in ('PENDING', 'RUNNING'):
            if not statement_id or time.monotonic() >= deadline:
                logger.error("The statement on the metric view %s did not end in %ss; "
                             "cancelling it", fqn, self.METRIC_VIEW_STATEMENT_TIMEOUT_S)
                if statement_id:
                    try:
                        ws.statement_execution.cancel_execution(statement_id)
                    except Exception:
                        logger.warning("Could not cancel the statement on %s", fqn,
                                       exc_info=True)
                return statement
            time.sleep(self.METRIC_VIEW_STATEMENT_POLL_S)
            try:
                statement = ws.statement_execution.get_statement(statement_id)
            except Exception:
                logger.warning("Could not poll the statement on the metric view %s", fqn,
                               exc_info=True)
        return statement

    @staticmethod
    def _has_definition(ws: Any, fqn: str, definition: Optional[str]) -> bool:
        """Whether the stored metric view already is ``definition`` (compared normalized)."""
        if not definition:
            return False
        try:
            from src.common.metric_view_normalization import (
                definition_digest, normalize_metric_view,
            )
            from src.common.metric_views import parse_metric_view_definition
            stored = parse_metric_view_definition(ws.tables.get(full_name=fqn).view_definition)
            wanted = parse_metric_view_definition(definition)
            return (stored is not None and wanted is not None
                    and definition_digest(normalize_metric_view(stored))
                    == definition_digest(normalize_metric_view(wanted)))
        except Exception:
            logger.warning("Could not check the metric view %s after its statement", fqn,
                           exc_info=True)
            return False

    def _apply_release(self, data: Dict[str, Any], dry_run: bool) -> Dict[str, Any]:
        """Apply a policy release item by item: revokes first, then grants.

        ``data["revoke"]`` / ``data["grant"]`` hold ``GrantManager`` payloads; every
        revoke carries explicit privileges (an empty list would revoke everything).
        """
        items: List[Dict[str, Any]] = []
        # Fail-safe order: new restrictions (ABAC masks / filters) first, then revokes, grants,
        # and dropping restrictions last.
        for op, entries in (("abac_create", data.get("abac_create") or []), ("revoke", data.get("revoke") or []),
                            ("grant", data.get("grant") or []), ("abac_drop", data.get("abac_drop") or [])):
            for entry in entries:
                if op == "revoke" and not entry.get("privileges"):
                    items.append({"op": op, **entry, "success": False, "error": "Refusing revoke without privileges"})
                    continue
                if op == "grant" and any(i["op"] == "abac_create" and not i["success"] for i in items):
                    # A grant may rely on a restriction (mask / row filter) that failed: withhold it.
                    items.append({"op": op, **entry, "success": False,
                                  "error": "Withheld: an ABAC restriction in this release failed"})
                    continue
                if op == "abac_drop" and any(i["op"] in ("abac_create", "revoke") and not i["success"] for i in items):
                    # Dropping a restriction (a mask / row filter) after a failed create or revoke would widen access
                    # (#1196 review).
                    items.append({"op": op, **entry, "success": False,
                                  "error": "Withheld: an earlier step of this release failed"})
                    continue
                method = {"revoke": "apply_revoke", "grant": "apply_grant",
                          "abac_create": "apply_abac_policy", "abac_drop": "drop_abac_policy"}[op]
                res = getattr(self._grant_manager, method)(entry, dry_run=dry_run)
                items.append({"op": op, **entry, "success": bool(res.get("success")), "error": res.get("error")})
        return {"success": all(i["success"] for i in items), "items": items,
                "applied": sum(1 for i in items if i["success"]), "failed": sum(1 for i in items if not i["success"])}

    def _deliver_indirect(self, payload: DeliveryPayload) -> DeliveryResult:
        """Deliver a change to the Git working copy; waits while a Sync All runs.

        On the event loop (a delivery after the commit of an ``async`` route) it
        doesn't wait, which would hold up every request until the sync is done:
        the delivery is handed to a thread that applies it after the sync, and
        the result says ``deferred``.
        """
        if self._git_lock.acquire(blocking=False):
            try:
                return self._deliver_indirect_locked(payload)
            finally:
                self._git_lock.release()
        if not _on_event_loop():
            with self._git_lock:
                return self._deliver_indirect_locked(payload)
        logger.info("Git working copy busy (Sync All): %s for %s %s applied after it",
                    payload.change_type.value, payload.entity_type, payload.entity_id)
        self._deferred_executor().submit(self._deliver_deferred, payload)
        return DeliveryResult(
            success=True, mode=DeliveryMode.INDIRECT, change_type=payload.change_type,
            entity_type=payload.entity_type, entity_id=payload.entity_id,
            message="Applied to the Git working copy once the running Sync All is done",
            details={"deferred": True},
        )

    def _deferred_executor(self) -> ThreadPoolExecutor:
        with self._deferred_guard:
            if self._deferred is None:
                self._deferred = ThreadPoolExecutor(max_workers=1, thread_name_prefix='git-delivery')
            return self._deferred

    def _deliver_deferred(self, payload: DeliveryPayload) -> None:
        try:
            with self._git_lock:
                result = self._deliver_indirect_locked(payload)
        except Exception:
            logger.error("Deferred Git delivery of %s %s failed", payload.entity_type,
                         payload.entity_id, exc_info=True)
            return
        if not result.success:
            logger.error("Deferred Git delivery of %s %s failed: %s (%s)", payload.entity_type,
                         payload.entity_id, result.error,
                         (result.details or {}).get('error_code'))

    def _deliver_indirect_locked(self, payload: DeliveryPayload) -> DeliveryResult:
        """Deliver change to Git repository as YAML.
        
        Args:
            payload: The change payload
            
        Returns:
            DeliveryResult
        """
        if payload.change_type == DeliveryChangeType.METRIC_VIEW_UPDATE:
            return self._deliver_metric_view_files(payload)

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

            if is_delete_change(payload.change_type):
                return self._delete_indirect(payload, file_model)

            if file_model and not file_model.ONE_FILE_PER_RECORD:
                # A change carries one record: written alone, it would replace the
                # other records of the shared file (#255).
                return DeliveryResult(
                    success=False,
                    mode=DeliveryMode.INDIRECT,
                    change_type=payload.change_type,
                    entity_type=payload.entity_type,
                    entity_id=payload.entity_id,
                    error="A change can't be delivered to a file shared by all records",
                    details={"error_code": "delivery_shared_file_unsupported"},
                )

            if file_model:
                # Serialize and save using file model
                subdir = file_model.SUBDIRECTORY
                # The payload.data should contain the entity object or dict
                entity = payload.data.get('entity')
                if entity:
                    return self._write_record(payload, file_model, entity)
                else:
                    # Fallback: save raw data
                    filename = f"{payload.entity_id}.yaml"
                    success = self._git_service.save_yaml(filename, payload.data, subdir=subdir)
            else:
                # No file model, save raw change data
                subdir = RAW_CHANGES_SUBDIR
                filename = raw_change_filename(payload)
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
    
    def _write_record(self, payload: DeliveryPayload, file_model: Any, entity: Any) -> DeliveryResult:
        """Write the record's file; remove the files it had under an earlier name.

        A file of the same name that holds another record (two names that make the
        same file name) is left as it is: the delivery fails, coded, rather than
        replace that record.
        """
        def result(success: bool, **kwargs: Any) -> DeliveryResult:
            return DeliveryResult(
                success=success, mode=DeliveryMode.INDIRECT,
                change_type=payload.change_type, entity_type=payload.entity_type,
                entity_id=payload.entity_id, **kwargs,
            )

        subdir = file_model.SUBDIRECTORY
        with _readable_record(entity) as record:
            if not file_model.is_shared(record):
                # A personal draft is for its owner only: never in the shared repository
                logger.info("Not delivering %s %s to Git: a personal draft",
                            payload.entity_type, payload.entity_id)
                return result(True, message="A personal draft is not delivered to Git",
                              details={"skipped": True, "code": "delivery_personal_draft"})
            filename = file_model.get_filename(record)
            document = file_model.wrap_as_resource(record, file_model.to_yaml_dict(record))
        record_id = _document_id(document) or payload.entity_id
        kind = document.get('kind') or file_model.ENTITY_TYPE
        holder = self._file_holder(filename, subdir, kind)
        # Taken: a file of that name that holds another record, or one that isn't a
        # record of this kind (not readable, another kind): never written over
        if holder != record_id and (holder is not None or self._git_service.has_file(filename, subdir=subdir)):
            return result(
                False, error="The file name is taken by another record",
                details={"error_code": "delivery_git_filename_taken",
                         "error_params": {"file": f"{subdir}/{filename}"}},
            )
        if not self._git_service.save_yaml(filename, document, subdir=subdir, record_id=record_id):
            return result(False, error="Failed to save YAML file",
                          details={"error_code": "delivery_git_write_failed"})
        replaced = [name for name in self._record_files(subdir, kind, record_id) if name != filename]
        for name in replaced:
            if not self._git_service.delete_file(name, subdir=subdir):
                logger.warning("Could not remove %s/%s, an earlier file of %s %s",
                               subdir, name, payload.entity_type, record_id)
        details: Dict[str, Any] = {"filename": filename, "subdir": subdir}
        if replaced:
            details["replaced"] = replaced
        return result(True, message="Saved to Git repository", details=details)

    def _file_holder(self, filename: str, subdir: str, kind: str) -> Optional[str]:
        """The id of the record of ``kind`` in ``filename``, or None (no such file,
        another kind, or not one we can read)."""
        try:
            text = self._git_service.load_text(filename, subdir=subdir)
            document = yaml.safe_load(text) if text else None
        except Exception:
            return None
        if not isinstance(document, dict) or document.get('kind') != kind:
            return None
        return _document_id(document)

    def _record_files(self, subdir: str, kind: str, record_id: str) -> List[str]:
        """The files in ``subdir`` that hold the record ``record_id`` of ``kind``."""
        if not record_id:
            return []
        found = []
        for name in self._git_service.list_files("*.yaml", subdir=subdir):
            try:
                text = self._git_service.load_text(name, subdir=subdir)
            except Exception:
                continue
            # The id is in the file of the record: most files are passed over unparsed
            if not text or record_id not in text:
                continue
            try:
                document = yaml.safe_load(text)
            except yaml.YAMLError:
                continue
            if (isinstance(document, dict) and document.get('kind') == kind
                    and _document_id(document) == record_id):
                found.append(name)
        return found

    def _delete_indirect(self, payload: DeliveryPayload, file_model: Any) -> DeliveryResult:
        """Remove a deleted entity's file from the Git working copy (not committed).

        The file is the one ``payload.data['filename']`` names, taken from the
        entity before it was deleted (a deleted entity can't always be read
        again); else the file model's name for ``payload.data['entity']``, else
        ``<entity_id>.yaml``, as written without an entity. An entity type
        without a file model has its raw change files in ``changes/`` removed.
        A file that is already gone counts as removed.
        """
        def result(success: bool, **kwargs: Any) -> DeliveryResult:
            return DeliveryResult(
                success=success, mode=DeliveryMode.INDIRECT,
                change_type=payload.change_type, entity_type=payload.entity_type,
                entity_id=payload.entity_id, **kwargs,
            )

        if file_model:
            subdir = file_model.SUBDIRECTORY
            filename = payload.data.get('filename')
            if not filename:
                entity = payload.data.get('entity')
                filename = (file_model.get_filename(entity) if entity is not None
                            else f"{payload.entity_id}.yaml")
            # The named file only when it doesn't hold another record (two names
            # that make one file name: the second's write was refused, so its
            # delete mustn't take the first's file); and any other file of the
            # record (written under a name it had before)
            holder = self._file_holder(filename, subdir, file_model.ENTITY_TYPE)
            named = [filename] if holder is None or holder == str(payload.entity_id) else []
            if not named:
                logger.info("Not removing %s/%s on the delete of %s %s: it holds record %s",
                            subdir, filename, payload.entity_type, payload.entity_id, holder)
            filenames = named + [
                name for name in self._record_files(subdir, file_model.ENTITY_TYPE, payload.entity_id)
                if name != filename
            ]
        else:
            subdir = RAW_CHANGES_SUBDIR
            filenames = [
                name for name in self._git_service.list_files("*.yaml", subdir=subdir)
                if is_raw_change_file_of(name, payload.entity_id)
            ]

        deleted: List[str] = []
        failed: List[str] = []
        for filename in filenames:
            if not self._git_service.has_file(filename, subdir=subdir):
                continue
            if self._git_service.delete_file(filename, subdir=subdir):
                deleted.append(filename)
            else:
                failed.append(filename)
        details = {"filenames": filenames, "deleted": deleted, "subdir": subdir}
        if failed:
            return result(
                False, error="Failed to delete a file",
                details={**details, "error_code": "delivery_git_delete_failed",
                         "error_params": {"files": ', '.join(f"{subdir}/{n}" for n in failed)}},
            )
        message = "Deleted from Git repository" if deleted else "Nothing to delete in Git repository"
        return result(True, message=message, details=details)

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
            
            if payload.db is not None:
                notification = self._notifications_manager.create_delivery_notification(
                    payload.db,
                    change_type=payload.change_type.value,
                    entity_type=payload.entity_type,
                    entity_id=payload.entity_id,
                    # ``entity`` (an ORM object for Indirect mode) isn't JSON-serializable.
                    data={k: v for k, v in payload.data.items() if k != 'entity'},
                    source_user=payload.user,
                )
                if notification is None:
                    return DeliveryResult(
                        success=False,
                        mode=DeliveryMode.MANUAL,
                        change_type=payload.change_type,
                        entity_type=payload.entity_type,
                        entity_id=payload.entity_id,
                        error="Could not create the admin notification",
                    )
                return DeliveryResult(
                    success=True,
                    mode=DeliveryMode.MANUAL,
                    change_type=payload.change_type,
                    entity_type=payload.entity_type,
                    entity_id=payload.entity_id,
                    message="Admin notification created",
                    details={"title": title, "notification_id": notification.id},
                )

            # No DB session supplied by the caller: log the manual action only.
            logger.info(f"Manual delivery requested: {title} - {message}")
            
            return DeliveryResult(
                success=True,
                mode=DeliveryMode.MANUAL,
                change_type=payload.change_type,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                message="Manual action logged (notification pending DB session)",
                details={"title": title, "message": message}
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
            DeliveryChangeType.POLICY_RELEASE: "Apply Access Policy Release",
        }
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
) -> DeliveryService:
    """Initialize the global delivery service instance."""
    global _delivery_service
    _delivery_service = DeliveryService(
        settings=settings,
        git_service=git_service,
        grant_manager=grant_manager,
        notifications_manager=notifications_manager,
    )
    return _delivery_service


def get_delivery_service() -> DeliveryService:
    """Get the global delivery service instance."""
    if not _delivery_service:
        raise RuntimeError("Delivery service not initialized")
    return _delivery_service

