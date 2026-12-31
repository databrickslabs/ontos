import re
from typing import Dict, List, Optional, Union
from uuid import UUID

from sqlalchemy import event, func
from sqlalchemy.orm import Session, joinedload
from fastapi import HTTPException, status

from src.common.logging import get_logger
from src.repositories.tags_repository import (
    tag_namespace_repo, tag_repo, tag_namespace_permission_repo, entity_tag_repo,
    TagNamespaceRepository, TagRepository, TagNamespacePermissionRepository, EntityTagAssociationRepository
)
from src.models.tags import (
    Tag, TagCreate, TagUpdate, TagStatus,
    TagNamespace, TagNamespaceCreate, TagNamespaceUpdate,
    TagNamespacePermission, TagNamespacePermissionCreate, TagNamespacePermissionUpdate, TagAccessLevel,
    AssignedTagCreate, AssignedTag,
    DEFAULT_NAMESPACE_NAME, TAG_NAMESPACE_SEPARATOR
)
from src.db_models.tags import EntityTagAssociationDb, TagDb, TagNamespaceDb
from src.db_models.assets import AssetDb
from src.common.asset_search_item import build_asset_search_item
from src.common.app_state import get_app_state_manager
from src.repositories.entity_domain_association_repository import entity_domain_repo

from src.common.search_interfaces import SearchableAsset, SearchIndexItem
from src.common.search_registry import searchable_asset
from src.common.database import get_session_factory
from src.common.delivery_mixin import DeliveryMixin
from typing import Any

logger = get_logger(__name__)


def _is_asset_type(entity_type: Any) -> bool:
    """Whether an entity type means an asset, in any case (lazy import: the module
    imports the managers, which import this one)."""
    from src.common.entity_metadata_access import is_asset_entity_type

    return is_asset_entity_type(entity_type)


def _asset_entity_type() -> str:
    from src.common.entity_metadata_access import ASSET_ENTITY_TYPE

    return ASSET_ENTITY_TYPE


@searchable_asset
class TagsManager(DeliveryMixin, SearchableAsset):
    """Manager for Tags and Tag Namespaces.
    
    Inherits DeliveryMixin to support automatic delivery of changes
    to configured delivery modes (Direct, Indirect, Manual).
    """
    
    # DeliveryMixin configuration
    DELIVERY_ENTITY_TYPE = "TagNamespace"
    
    def __init__(
        self,
        namespace_repo: TagNamespaceRepository = tag_namespace_repo,
        tag_repository: TagRepository = tag_repo,
        permission_repo: TagNamespacePermissionRepository = tag_namespace_permission_repo,
        entity_assoc_repo: EntityTagAssociationRepository = entity_tag_repo
    ):
        self._namespace_repo = namespace_repo
        self._tag_repo = tag_repository
        self._permission_repo = permission_repo
        self._entity_assoc_repo = entity_assoc_repo

    # --- Namespace Methods ---
    def create_namespace(
        self,
        db: Session,
        *,
        namespace_in: TagNamespaceCreate,
        user_email: Optional[str],
        background_tasks: Optional[Any] = None,
    ) -> TagNamespace:
        """Create a new tag namespace.
        
        Args:
            db: Database session
            namespace_in: Namespace creation data
            user_email: User creating the namespace
            background_tasks: Optional FastAPI BackgroundTasks for async delivery
        """
        from src.controller.delivery_service import DeliveryChangeType
        
        existing_namespace = self._namespace_repo.get_by_name(db, name=namespace_in.name)
        if existing_namespace:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, 
                                detail=f"Tag namespace '{namespace_in.name}' already exists.")
        db_namespace = self._namespace_repo.create(db, obj_in=namespace_in, user_email=user_email)
        db.commit()
        db.refresh(db_namespace)
        
        result = TagNamespace.from_orm(db_namespace)
        
        # Queue delivery for active modes
        self._queue_delivery(
            entity=db_namespace,
            change_type=DeliveryChangeType.TAG_CREATE,
            user=user_email,
            background_tasks=background_tasks,
        )
        
        return result

    def get_namespace(self, db: Session, *, namespace_id: UUID) -> Optional[TagNamespace]:
        db_namespace = self._namespace_repo.get(db, id=namespace_id)
        return TagNamespace.from_orm(db_namespace) if db_namespace else None

    def get_namespace_by_name(self, db: Session, *, name: str) -> Optional[TagNamespace]:
        db_namespace = self._namespace_repo.get_by_name(db, name=name)
        return TagNamespace.from_orm(db_namespace) if db_namespace else None

    def list_namespaces(self, db: Session, *, skip: int = 0, limit: Optional[int] = None) -> List[TagNamespace]:
        db_namespaces = self._namespace_repo.get_multi(db, skip=skip, limit=limit)
        return [TagNamespace.from_orm(ns) for ns in db_namespaces]

    def update_namespace(
        self,
        db: Session,
        *,
        namespace_id: UUID,
        namespace_in: TagNamespaceUpdate,
        user_email: Optional[str],
        background_tasks: Optional[Any] = None,
    ) -> Optional[TagNamespace]:
        """Update an existing tag namespace.
        
        Args:
            db: Database session
            namespace_id: Namespace ID to update
            namespace_in: Update data
            user_email: User updating the namespace
            background_tasks: Optional FastAPI BackgroundTasks for async delivery
        """
        from src.controller.delivery_service import DeliveryChangeType
        
        db_namespace = self._namespace_repo.get(db, id=namespace_id)
        if not db_namespace:
            return None
        if namespace_in.name:
            existing_namespace_with_name = self._namespace_repo.get_by_name(db, name=namespace_in.name)
            if existing_namespace_with_name and existing_namespace_with_name.id != namespace_id:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, 
                                    detail=f"Tag namespace name '{namespace_in.name}' is already in use.")
        
        renamed = bool(namespace_in.name) and namespace_in.name != db_namespace.name
        # Asset entries carry tag FQNs (namespace/name): a rename changes them
        carrying_assets = self._asset_ids_for_namespace(db, namespace_id) if renamed else []
        updated_db_namespace = self._namespace_repo.update(db, db_obj=db_namespace, obj_in=namespace_in, user_email=user_email)
        db.commit()
        db.refresh(updated_db_namespace)
        self._refresh_asset_search(db, carrying_assets)
        
        result = TagNamespace.from_orm(updated_db_namespace)
        
        # Queue delivery for active modes
        self._queue_delivery(
            entity=updated_db_namespace,
            change_type=DeliveryChangeType.TAG_UPDATE,
            user=user_email,
            background_tasks=background_tasks,
        )
        
        return result

    def delete_namespace(
        self, db: Session, *, namespace_id: UUID, user_email: Optional[str] = None,
        background_tasks: Optional[Any] = None,
    ) -> bool:
        # Ensure it's not the default namespace
        db_namespace = self._namespace_repo.get(db, id=namespace_id)
        if db_namespace and db_namespace.name == DEFAULT_NAMESPACE_NAME:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, 
                                detail=f"Cannot delete the default namespace '{DEFAULT_NAMESPACE_NAME}'.")
        # Add check for existing tags in namespace before deletion if strict policy needed
        # tags_in_namespace = self._tag_repo.get_multi_with_filters(db, namespace_id=namespace_id, limit=1)
        # if tags_in_namespace:
        #     raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Namespace not empty. Delete tags first.")
        
        # The namespace's tags go with it, and their assignments with them, in this
        # transaction: the foreign key on entity_tag_associations.tag_id has no ON
        # DELETE, so PostgreSQL refuses the delete while any assignment exists (as for a
        # tag, #1539). Read what carries them before that.
        carrying_assets = self._asset_ids_for_namespace(db, namespace_id)
        tags = db.query(TagDb.id, TagDb.name).filter(TagDb.namespace_id == namespace_id).all()
        tag_ids = [row.id for row in tags]
        affected = []
        removed = []
        if tag_ids:
            affected = db.query(
                EntityTagAssociationDb.entity_id, EntityTagAssociationDb.entity_type,
            ).filter(EntityTagAssociationDb.tag_id.in_(tag_ids)).distinct().all()
            names = {row.id: row.name for row in tags}
            namespace_name = db_namespace.name if db_namespace else None
            removed = [
                (row.entity_id, row.entity_type,
                 f"{namespace_name}{TAG_NAMESPACE_SEPARATOR}{names[row.tag_id]}" if namespace_name else str(row.tag_id))
                for row in db.query(
                    EntityTagAssociationDb.entity_id, EntityTagAssociationDb.entity_type, EntityTagAssociationDb.tag_id,
                ).filter(EntityTagAssociationDb.tag_id.in_(tag_ids)).all()
            ]
            db.query(EntityTagAssociationDb).filter(EntityTagAssociationDb.tag_id.in_(tag_ids)).delete(
                synchronize_session=False,
            )
        # Its Git file name, read while the namespace is there
        delivery_snapshot = self._delivery_snapshot(db_namespace) if db_namespace else None
        deleted_count = self._namespace_repo.remove(db, id=namespace_id)
        if deleted_count:
            # One TAG_REMOVE per entity and tag, as a tag delete logs them, in this transaction
            for entity_id, entity_type, tag_fqn in removed:
                self._log_tag_change(
                    db, False, entity_type=entity_type, entity_id=str(entity_id),
                    action="TAG_REMOVE", username=user_email,
                    details={
                        "tag": tag_fqn,
                        "summary": f"Tag '{tag_fqn}' removed"
                        + (f" by {user_email}" if user_email else "")
                        + " (namespace deleted)",
                    },
                )
            if delivery_snapshot:
                # The file goes once the delete is committed
                from src.controller.delivery_service import DeliveryChangeType
                self._queue_delivery(
                    entity=delivery_snapshot, change_type=DeliveryChangeType.TAG_DELETE, db=db,
                    user=user_email, background_tasks=background_tasks,
                )
            self._touch_assets(db, "asset", carrying_assets)
            db.commit()
            self._refresh_asset_search(db, carrying_assets)
            self._refresh_tagged_search_entries(db, [tuple(row) for row in affected])
            return True
        return False

    # --- Entity Tagging Methods (generic across entity types) ---
    @staticmethod
    def _check_possible_value(tag_db: TagDb, value: Optional[str]) -> None:
        """Refuse a value outside the tag's possible_values (422). ``None`` keeps the
        stored value and ``""`` clears it, so neither is checked."""
        allowed = tag_db.possible_values or []
        if value and allowed and value not in allowed:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "tag_value_not_allowed",
                    "message": f"Value '{value}' is not one of the possible values of tag '{tag_db.name}'.",
                    "params": {"tag": tag_db.name, "value": value, "allowed": list(allowed)},
                },
            )

    def check_assigned_values(
        self, db: Session, tags: List[Any], *, entity_id: Optional[str] = None, entity_type: Optional[str] = None,
    ) -> None:
        """Refuse out-of-list values before anything is written. Takes FQN strings, dicts
        or AssignedTagCreate; entries that don't parse are left to the caller's own handling.
        With an entity, a value the entity already stores is not checked again (#1421)."""
        stored: Dict[UUID, Optional[str]] = {}
        if entity_id is not None and entity_type is not None:
            stored = {
                t.tag_id: t.assigned_value
                for t in self.list_assigned_tags(db, entity_id=str(entity_id), entity_type=entity_type)
            }
        for tag_in in tags:
            try:
                if isinstance(tag_in, str):
                    tag_in = AssignedTagCreate(tag_fqn=tag_in)
                elif isinstance(tag_in, dict):
                    tag_in = AssignedTagCreate(**tag_in)
            except (ValueError, TypeError):
                continue
            if not tag_in.assigned_value:
                continue
            tag_db = (
                self._tag_repo.get(db, id=tag_in.tag_id) if tag_in.tag_id
                else self._tag_repo.get_by_fully_qualified_name(db, fqn=tag_in.tag_fqn) if tag_in.tag_fqn
                else None
            )
            if tag_db and stored.get(tag_db.id) != tag_in.assigned_value:
                self._check_possible_value(tag_db, tag_in.assigned_value)

    _NEW_TAG_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,255}$")

    @staticmethod
    def _fqn_of(tag_in: Any) -> Optional[str]:
        if isinstance(tag_in, AssignedTagCreate):
            return None if tag_in.tag_id else tag_in.tag_fqn
        if isinstance(tag_in, dict):
            return None if tag_in.get('tag_id') else tag_in.get('tag_fqn')
        return tag_in if isinstance(tag_in, str) else None

    def invalid_new_tag_names(self, db: Session, tags: List[Any]) -> List[str]:
        """FQNs of ``tags`` whose tag doesn't exist yet and whose name can't be created
        (letters, digits, ``_`` and ``-``, as ``TagCreate`` requires). ``set_tags_for_entity``
        would fail creating them after the entity was written; callers check first to
        refuse the request (422) or the import row. An existing tag is fine whatever its name."""
        invalid: List[str] = []
        for tag_in in tags or []:
            fqn = self._fqn_of(tag_in)
            if not fqn or fqn in invalid:
                continue
            name = fqn.split(TAG_NAMESPACE_SEPARATOR, 1)[1] if TAG_NAMESPACE_SEPARATOR in fqn else fqn
            if self._NEW_TAG_NAME.match(name):
                continue
            if self._tag_repo.get_by_fully_qualified_name(db, fqn=fqn) is None:
                invalid.append(fqn)
        return invalid

    def unknown_tag_namespaces(self, db: Session, tags: List[Any]) -> List[str]:
        """Namespaces named by the FQNs of ``tags`` that don't exist. ``set_tags_for_entity``
        would raise for them; callers check first to refuse the request (422) or the
        import row before anything is written. ``default`` is always there."""
        missing: List[str] = []
        for tag_in in tags or []:
            # An entry with a tag_id is written by the id: its FQN isn't read
            fqn = self._fqn_of(tag_in)
            if not fqn or TAG_NAMESPACE_SEPARATOR not in fqn:
                continue
            namespace_name = fqn.split(TAG_NAMESPACE_SEPARATOR, 1)[0]
            if namespace_name == DEFAULT_NAMESPACE_NAME or namespace_name in missing:
                continue
            if self._namespace_repo.get_by_name(db, name=namespace_name) is None:
                missing.append(namespace_name)
        return missing

    def list_assigned_tags(self, db: Session, *, entity_id: str, entity_type: str) -> List[AssignedTag]:
        """Tags of an entity. An asset type in any casing reads the ``asset`` rows, by the
        asset's canonical id, as the writes store them (``_entity_type``, ``_entity_key``)."""
        entity_type = self._entity_type(entity_type)
        entity_id = self._entity_key(entity_type, entity_id)
        return self._entity_assoc_repo.get_assigned_tags_for_entity(
            db, entity_id=entity_id, entity_type=entity_type,
        )

    def list_assigned_tags_for_entities(
        self, db: Session, *, entity_ids: List[str], entity_type: str,
    ) -> Dict[str, List[AssignedTag]]:
        """Tags of several entities in one query: ``{entity_id: [AssignedTag, ...]}``.
        An asset type in any casing reads the ``asset`` rows (``_entity_type``)."""
        return self._entity_assoc_repo.get_assigned_tags_for_entities(
            db, entity_ids=entity_ids, entity_type=self._entity_type(entity_type),
        )

    def set_tags_for_entity(
        self, db: Session, *, entity_id: str, entity_type: str,
        tags: List[AssignedTagCreate], user_email: Optional[str], commit: bool = True,
    ) -> List[AssignedTag]:
        """Replace the tags of an entity. With ``commit=False`` (a batch import,
        inside the savepoint of the entity) the change is only flushed."""
        entity_type = self._entity_type(entity_type)
        entity_id = self._entity_key(entity_type, entity_id)
        self.check_assigned_values(db, tags, entity_id=str(entity_id), entity_type=entity_type)
        before = {t.tag_id: t.assigned_value for t in self.list_assigned_tags(db, entity_id=str(entity_id), entity_type=entity_type)}
        ns_repo = self._namespace_repo
        # Clearing is logged only when there was something to clear (#1435).
        had_tags = not tags and db.query(EntityTagAssociationDb.id).filter_by(
            entity_id=entity_id, entity_type=entity_type,
        ).first() is not None
        assigned = self._entity_assoc_repo.set_tags_for_entity(
            db,
            entity_id=entity_id,
            entity_type=entity_type,
            tags_data=tags,
            user_email=user_email,
            tag_repo=self._tag_repo,
            ns_repo=ns_repo,
        )
        
        # Log to change log for timeline, only when the set of tags or values
        # changed; clearing is logged only when there was something to clear (#1435).
        changed = before != {t.tag_id: t.assigned_value for t in assigned}
        if (tags and changed) or had_tags:
            try:
                from src.controller.change_log_manager import change_log_manager
                tag_names = [t.tag_fqn if hasattr(t, 'tag_fqn') else str(t) for t in tags[:5]]
                tag_summary = ", ".join(tag_names)
                if len(tags) > 5:
                    tag_summary += f", ... ({len(tags)} total)"
                details = {
                    "tag_count": len(tags),
                    "tags": tag_summary,
                    "summary": (f"Tags updated: {tag_summary}" if tags else "Tags cleared")
                               + (f" by {user_email}" if user_email else ""),
                }
                if commit:
                    change_log_manager.log_change_with_details(
                        db, entity_type=entity_type, entity_id=str(entity_id),
                        action="TAGS_SET", username=user_email, details=details,
                    )
                else:
                    # A failed write mustn't abort the caller's transaction (Postgres)
                    with db.begin_nested():
                        change_log_manager.log_change_with_details(
                            db, entity_type=entity_type, entity_id=str(entity_id),
                            action="TAGS_SET", username=user_email, details=details,
                            commit=False,
                        )
            except Exception as log_err:
                logger.warning(f"Failed to log change for tag set: {log_err}")
        if changed:
            self._touch_assets(db, entity_type, [entity_id])

        if commit:
            db.commit()
            self._after_asset_tag_write(db, entity_type, entity_id)
        else:
            db.flush()
        return assigned

    def add_tag_to_entity(
        self, db: Session, *, entity_id: str, entity_type: str, tag_id: UUID,
        assigned_value: Optional[str], user_email: Optional[str], commit: bool = True,
    ) -> AssignedTag:
        """Assign a tag to an entity. With ``commit=False`` (inside the caller's
        transaction: a workflow step's savepoint, a contract update) the change is
        only flushed."""
        entity_type = self._entity_type(entity_type)
        entity_id = self._entity_key(entity_type, entity_id)
        tag_to_assign = self._tag_repo.get(db, id=tag_id)
        if tag_to_assign:
            self._check_possible_value(tag_to_assign, assigned_value)
        previous = (
            db.query(EntityTagAssociationDb.assigned_value)
            .filter_by(entity_id=entity_id, entity_type=entity_type, tag_id=tag_id)
            .first()
        )
        assoc = self._entity_assoc_repo.add_tag_to_entity(
            db,
            entity_id=entity_id,
            entity_type=entity_type,
            tag_id=tag_id,
            assigned_value=assigned_value,
            assigned_by=user_email,
        )
        
        # Build AssignedTag result
        tag_db = self._tag_repo.get(db, id=tag_id)
        ns = self._namespace_repo.get(db, id=tag_db.namespace_id) if tag_db and tag_db.namespace_id else None
        tag_fqn = f"{(ns.name if ns else DEFAULT_NAMESPACE_NAME)}{TAG_NAMESPACE_SEPARATOR}{tag_db.name}"
        
        # Log to change log for timeline, with the stored value, and only when the
        # assignment changed: re-adding a tag without a value keeps it (#1420)
        stored_value = assoc.assigned_value
        if previous is None or previous[0] != stored_value:
            self._touch_assets(db, entity_type, [entity_id])
            self._log_tag_change(db, commit, entity_type=entity_type, entity_id=str(entity_id),
                action="TAG_ASSIGN", username=user_email,
                details={
                    "tag": tag_fqn,
                    "assigned_value": stored_value,
                    "summary": f"Tag '{tag_fqn}' assigned"
                    + (f" with value '{stored_value}'" if stored_value else "")
                    + (f" by {user_email}" if user_email else ""),
                },
            )

        if commit:
            db.commit()
            self._after_asset_tag_write(db, entity_type, entity_id)
        else:
            db.flush()
        
        return AssignedTag(
            tag_id=tag_db.id,
            tag_name=tag_db.name,
            namespace_id=tag_db.namespace_id,
            namespace_name=ns.name if ns else DEFAULT_NAMESPACE_NAME,
            status=TagStatus(tag_db.status),
            fully_qualified_name=tag_fqn,
            assigned_value=assoc.assigned_value,
            assigned_by=assoc.assigned_by,
            assigned_at=assoc.assigned_at,
        )

    def remove_tag_from_entity(
        self, db: Session, *, entity_id: str, entity_type: str, tag_id: UUID,
        user_email: Optional[str] = None, commit: bool = True,
    ) -> bool:
        """Remove a tag from an entity; ``commit=False`` only flushes (as ``add_tag_to_entity``)."""
        entity_type = self._entity_type(entity_type)
        entity_id = self._entity_key(entity_type, entity_id)
        # Get tag info before removal for change log
        tag_db = self._tag_repo.get(db, id=tag_id)
        tag_fqn = None
        if tag_db:
            ns = self._namespace_repo.get(db, id=tag_db.namespace_id) if tag_db.namespace_id else None
            tag_fqn = f"{(ns.name if ns else DEFAULT_NAMESPACE_NAME)}{TAG_NAMESPACE_SEPARATOR}{tag_db.name}"
        
        ok = self._entity_assoc_repo.remove_tag_from_entity(db, entity_id=entity_id, entity_type=entity_type, tag_id=tag_id)
        if ok:
            self._touch_assets(db, entity_type, [entity_id])
            # Log to change log for timeline
            self._log_tag_change(db, commit, entity_type=entity_type, entity_id=str(entity_id),
                action="TAG_REMOVE", username=user_email,
                details={
                    "tag": tag_fqn or str(tag_id),
                    "summary": f"Tag '{tag_fqn or str(tag_id)}' removed"
                    + (f" by {user_email}" if user_email else ""),
                },
            )
            if commit:
                db.commit()
                self._after_asset_tag_write(db, entity_type, entity_id)
            else:
                db.flush()
        return ok

    @staticmethod
    def _entity_type(entity_type: str) -> str:
        """The entity type a write stores: ``asset`` for an asset in any case or with
        surrounding whitespace, the type asset reads use; other types as given.
        Rows already stored under another casing are not rewritten."""
        return _asset_entity_type() if _is_asset_type(entity_type) else entity_type

    @staticmethod
    def _entity_key(entity_type: str, entity_id: Any) -> Any:
        """An asset's id as the app reads its tags (``str(asset.id)``, the canonical UUID
        text), whatever case or form the caller sent; other entities' ids as given."""
        if not _is_asset_type(entity_type):
            return entity_id
        try:
            return str(UUID(str(entity_id)))
        except ValueError:
            return entity_id

    @staticmethod
    def _touch_assets(db: Session, entity_type: str, asset_ids: List[str]) -> None:
        """Mark assets changed after a change of their tags, in the caller's transaction
        (``commit=False`` writers included). The tags live in another table, so
        ``updated_at`` wouldn't move otherwise, and a client's ``expected_updated_at``
        read before the change would still match."""
        if not _is_asset_type(entity_type):
            return
        ids = []
        for asset_id in asset_ids:
            try:
                ids.append(asset_id if isinstance(asset_id, UUID) else UUID(str(asset_id)))
            except ValueError:
                continue
        # In chunks of 500, as the search refresh: a deleted namespace can carry many assets
        for start in range(0, len(ids), 500):
            # "fetch": an asset loaded in this session reads the new value, not the old one
            db.query(AssetDb).filter(AssetDb.id.in_(ids[start:start + 500])).update(
                {AssetDb.updated_at: func.now()}, synchronize_session="fetch",
            )

    # --- Asset search entries: an asset's index entry carries its tag names and FQNs ---
    def _after_asset_tag_write(self, db: Session, entity_type: str, entity_id: str) -> None:
        """Shared hook for every committed tag write on an asset (routes, MCP tools, workflow steps).
        Writes that defer their commit (``commit=False``) refresh the entry after their own commit."""
        if _is_asset_type(entity_type):
            self._refresh_asset_search(db, [str(entity_id)])

    _PENDING_ASSET_REFRESH = "_ontos_pending_asset_search_refresh"
    _PENDING_LISTENERS = "_ontos_pending_asset_search_listeners"

    def refresh_asset_search_after_commit(self, db: Session, entity_type: str, entity_id: str) -> None:
        """For a write that only flushed (``commit=False``, a workflow step): refresh the
        asset's search entry once the session's transaction commits, so a run that rolls
        back leaves the entry as it was. The refresh reads the committed rows through a
        new session (a committed session can't emit SQL in ``after_commit``). Ids pending
        at a rollback are dropped."""
        if not _is_asset_type(entity_type):
            return
        db.info.setdefault(self._PENDING_ASSET_REFRESH, set()).add(str(entity_id))
        if db.info.get(self._PENDING_LISTENERS):
            return
        db.info[self._PENDING_LISTENERS] = True

        def _after_commit(session: Session) -> None:
            # SQLAlchemy also dispatches after_commit when a savepoint is released; the
            # rows aren't committed then, so keep the ids for the outermost commit.
            if session.in_nested_transaction():
                return
            ids = sorted(session.info.pop(self._PENDING_ASSET_REFRESH, set()))
            if not ids:
                return
            try:
                with Session(bind=session.get_bind()) as fresh:
                    self._refresh_asset_search(fresh, ids)
            except Exception as e:
                logger.warning(f"Search refresh after commit failed for {len(ids)} asset(s): {e}")

        def _after_soft_rollback(session: Session, previous_transaction: Any) -> None:
            # Only the outermost transaction: a savepoint rolled back later in the run (a
            # failed refresh, change-log write or step) keeps the pending refreshes.
            if previous_transaction.parent is None and not previous_transaction.nested:
                session.info.pop(self._PENDING_ASSET_REFRESH, None)

        event.listen(db, "after_commit", _after_commit)
        event.listen(db, "after_soft_rollback", _after_soft_rollback)

    def _asset_ids_for_namespace(self, db: Session, namespace_id: UUID) -> List[str]:
        """Assets carrying any tag of the namespace, once each."""
        return [
            row[0] for row in db.query(EntityTagAssociationDb.entity_id).join(
                TagDb, TagDb.id == EntityTagAssociationDb.tag_id,
            ).filter(
                TagDb.namespace_id == namespace_id, EntityTagAssociationDb.entity_type == "asset",
            ).distinct().all()
        ]

    def _asset_ids_for_tag(self, db: Session, tag_id: UUID) -> List[str]:
        return [
            row[0] for row in db.query(EntityTagAssociationDb.entity_id).filter(
                EntityTagAssociationDb.tag_id == tag_id, EntityTagAssociationDb.entity_type == "asset",
            ).all()
        ]

    def _refresh_asset_search(self, db: Session, asset_ids: List[str]) -> None:
        """Re-index assets in one batch: one query each for the assets, their tags and their
        domains per chunk of 500, then one upsert. Call after the write is committed; a failure
        is logged, never raised, because the tag change itself already stands.

        The SearchManager is the wired one: this instance's, or the one registered at startup,
        since the MCP tools and the workflow steps build their own TagsManager. An asset that
        is not indexed any more (retired) has its entry removed.
        """
        search = self._search_manager or get_app_state_manager("search_manager")
        if not asset_ids or search is None:
            return
        valid_ids: List[UUID] = []
        for asset_id in asset_ids:
            try:
                valid_ids.append(UUID(str(asset_id)))
            except ValueError:
                # One bad association row must not cost the other assets their refresh
                logger.warning("Skipping search refresh of asset id %r: not a UUID", asset_id)
        asset_ids = valid_ids
        if not asset_ids:
            return
        try:
            items: List[SearchIndexItem] = []
            removals: List[str] = []
            # A savepoint: a failed read must not abort the caller's transaction (Postgres)
            with db.begin_nested():
                for start in range(0, len(asset_ids), 500):
                    chunk = asset_ids[start:start + 500]
                    rows = db.query(AssetDb).options(joinedload(AssetDb.asset_type)).filter(AssetDb.id.in_(chunk)).all()
                    ids = [str(asset.id) for asset in rows]
                    tags_map = self.list_assigned_tags_for_entities(db, entity_ids=ids, entity_type="asset")
                    domains_map = entity_domain_repo.get_domains_for_entities(db, entity_type="asset", entity_ids=ids)
                    for asset in rows:
                        item = build_asset_search_item(
                            asset, self,
                            preloaded_domains=domains_map.get(str(asset.id), []),
                            preloaded_tags=tags_map.get(str(asset.id), []),
                        )
                        if item is None:
                            removals.append(f"asset::{asset.id}")
                        else:
                            items.append(item)
            for item_id in removals:
                search.remove_item(item_id)
            search.upsert_items(items)
        except Exception as e:
            logger.warning(f"Search refresh failed for {len(asset_ids)} asset(s): {e}")

    @staticmethod
    def _log_tag_change(db: Session, commit: bool, **entry: Any) -> None:
        """A change-log entry of a tag change; a failed write is only logged.

        With ``commit=False`` it is written in a savepoint, so a failed write doesn't
        abort the caller's transaction (Postgres), and isn't committed here.
        """
        from src.controller.change_log_manager import change_log_manager
        try:
            if commit:
                change_log_manager.log_change_with_details(db, **entry)
            else:
                with db.begin_nested():
                    change_log_manager.log_change_with_details(db, **entry, commit=False)
        except Exception as log_err:
            logger.warning(f"Failed to log change for {entry.get('action')}: {log_err}")

    def get_or_create_default_namespace(self, db: Session, *, user_email: Optional[str]) -> TagNamespaceDb:
        """Ensures the default namespace exists, creating it if necessary."""
        # This method returns the DB object, used primarily during startup.
        return self._namespace_repo.get_or_create_default_namespace(db, user_email=user_email)

    # --- Tag Methods ---
    def create_tag(
        self, db: Session, *, tag_in: TagCreate, user_email: Optional[str],
        background_tasks: Optional[Any] = None,
    ) -> Tag:
        namespace_id_to_use: Optional[UUID] = tag_in.namespace_id
        
        if not namespace_id_to_use:
            ns_name = tag_in.namespace_name or DEFAULT_NAMESPACE_NAME
            namespace_db = self._namespace_repo.get_by_name(db, name=ns_name)
            if not namespace_db:
                if ns_name == DEFAULT_NAMESPACE_NAME:
                    # This should have been created at startup, but as a fallback:
                    namespace_db = self._namespace_repo.get_or_create_default_namespace(db, user_email=user_email)
                else:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Namespace '{ns_name}' not found.")
            namespace_id_to_use = namespace_db.id
        else: # namespace_id was provided
            namespace_db = self._namespace_repo.get(db, id=namespace_id_to_use)
            if not namespace_db:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Namespace with ID '{namespace_id_to_use}' not found.")

        if tag_in.parent_id:
            parent_tag = self._tag_repo.get(db, id=tag_in.parent_id)
            if not parent_tag:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Parent tag with ID '{tag_in.parent_id}' not found.")
            if parent_tag.namespace_id != namespace_id_to_use:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Parent tag must be in the same namespace.")

        # Check for existing tag with the same name in the resolved namespace
        existing_tag = db.query(TagDb).filter(TagDb.namespace_id == namespace_id_to_use, TagDb.name == tag_in.name).first()
        if existing_tag:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, 
                                detail=f"Tag '{tag_in.name}' already exists in namespace '{namespace_db.name if namespace_db else namespace_id_to_use}'.")

        db_tag = self._tag_repo.create_with_namespace(db, obj_in=tag_in, namespace_id=namespace_id_to_use, user_email=user_email)
        db.commit()
        self._deliver_namespace_of_tag(db, namespace_id_to_use, user_email, background_tasks)
        db.refresh(db_tag)
        # Eager load namespace for the response model
        db.refresh(db_tag, attribute_names=['namespace'])
        self._update_search_index(db_tag)
        return Tag.from_orm(db_tag)

    def get_tag(self, db: Session, *, tag_id: UUID) -> Optional[Tag]:
        db_tag = self._tag_repo.get(db, id=tag_id) # get() in repo now eager loads namespace, parent, children
        return Tag.from_orm(db_tag) if db_tag else None

    def get_tag_by_fqn(self, db: Session, *, fqn: str) -> Optional[Tag]:
        db_tag = self._tag_repo.get_by_fully_qualified_name(db, fqn=fqn)
        return Tag.from_orm(db_tag) if db_tag else None

    def list_tags(
        self, db: Session, *, 
        skip: int = 0, limit: Optional[int] = None, 
        namespace_id: Optional[UUID] = None,
        namespace_name: Optional[str] = None, 
        name_contains: Optional[str] = None,
        status: Optional[TagStatus] = None,
        parent_id: Optional[UUID] = None,
        is_root: Optional[bool] = None
    ) -> List[Tag]:
        db_tags = self._tag_repo.get_multi_with_filters(
            db, skip=skip, limit=limit, 
            namespace_id=namespace_id, namespace_name=namespace_name,
            name_contains=name_contains, status=status,
            parent_id=parent_id, is_root=is_root
        )
        return [Tag.from_orm(tag) for tag in db_tags]

    def update_tag(
        self, db: Session, *, tag_id: UUID, tag_in: TagUpdate, user_email: Optional[str],
        background_tasks: Optional[Any] = None,
    ) -> Optional[Tag]:
        db_tag = self._tag_repo.get(db, id=tag_id)
        if not db_tag:
            return None
        # A rename changes the tag names in the search entries of the assets that carry it
        renamed = bool(tag_in.name) and tag_in.name != db_tag.name
        carrying_assets = self._asset_ids_for_tag(db, tag_id) if renamed else []
        
        # If name is being changed, check for conflict within the same namespace
        if tag_in.name and tag_in.name != db_tag.name:
            existing_tag_with_name = db.query(TagDb).filter(TagDb.namespace_id == db_tag.namespace_id, TagDb.name == tag_in.name, TagDb.id != tag_id).first()
            if existing_tag_with_name:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, 
                                    detail=f"Tag name '{tag_in.name}' already exists in this namespace.")

        if tag_in.parent_id and tag_in.parent_id != db_tag.parent_id:
            parent_tag = self._tag_repo.get(db, id=tag_in.parent_id)
            if not parent_tag:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"New parent tag with ID '{tag_in.parent_id}' not found.")
            if parent_tag.namespace_id != db_tag.namespace_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="New parent tag must be in the same namespace.")
            # Prevent circular dependencies (simple check: new parent cannot be self or one of its children)
            if tag_in.parent_id == tag_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot set tag as its own parent.")
            # Deeper circular check might be needed if hierarchies are complex

        updated_db_tag = self._tag_repo.update(db, db_obj=db_tag, obj_in=tag_in, user_email=user_email)
        db.commit()
        self._deliver_namespace_of_tag(db, updated_db_tag.namespace_id, user_email, background_tasks)
        db.refresh(updated_db_tag)
        db.refresh(updated_db_tag, attribute_names=['namespace']) # Ensure namespace is loaded for FQN
        self._update_search_index(updated_db_tag)
        self._refresh_asset_search(db, carrying_assets)
        return Tag.from_orm(updated_db_tag)

    def delete_tag(
        self, db: Session, *, tag_id: UUID, user_email: Optional[str] = None,
        background_tasks: Optional[Any] = None,
    ) -> bool:
        # Check if tag is a parent to any other tags
        children_count = db.query(func.count(TagDb.id)).filter(TagDb.parent_id == tag_id).scalar()
        if children_count > 0:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, 
                                detail=f"Tag ID '{tag_id}' is a parent to {children_count} other tag(s). Delete children first or reassign parent.")

        # The assignments go with the tag, in this transaction (#1539): the foreign key
        # on entity_tag_associations.tag_id has no ON DELETE, so PostgreSQL refuses the
        # tag delete while any assignment exists. The entities that lose the tag get
        # their search entries rebuilt after the commit.
        affected = self._entity_assoc_repo.get_entities_for_tag(db, tag_id=tag_id)
        # Read before the assignments go: afterwards no asset carries the tag any more
        carrying_assets = self._asset_ids_for_tag(db, tag_id)
        tag_db = self._tag_repo.get(db, id=tag_id)
        tag_fqn = None
        if tag_db:
            ns = self._namespace_repo.get(db, id=tag_db.namespace_id) if tag_db.namespace_id else None
            tag_fqn = f"{(ns.name if ns else DEFAULT_NAMESPACE_NAME)}{TAG_NAMESPACE_SEPARATOR}{tag_db.name}"
        db.query(EntityTagAssociationDb).filter(EntityTagAssociationDb.tag_id == tag_id).delete(
            synchronize_session=False,
        )

        namespace_id = db.query(TagDb.namespace_id).filter(TagDb.id == tag_id).scalar()
        deleted_count = self._tag_repo.remove(db, id=tag_id)
        if deleted_count:
            self._notify_index_remove(f"tag::{tag_id}")
            # One TAG_REMOVE per entity that loses the tag, as a tag removal logs it,
            # in this transaction (#1539).
            for entity_id, entity_type in affected:
                self._log_tag_change(
                    db, False, entity_type=entity_type, entity_id=str(entity_id),
                    action="TAG_REMOVE", username=user_email,
                    details={
                        "tag": tag_fqn or str(tag_id),
                        "summary": f"Tag '{tag_fqn or str(tag_id)}' removed"
                        + (f" by {user_email}" if user_email else "")
                        + " (tag deleted)",
                    },
                )
            self._touch_assets(db, "asset", carrying_assets)
            db.commit()
            self._refresh_asset_search(db, carrying_assets)
            self._refresh_tagged_search_entries(db, affected)
            self._deliver_namespace_of_tag(db, namespace_id, user_email, background_tasks)
            return True
        return False

    def _refresh_tagged_search_entries(self, db: Session, affected: List[tuple]) -> None:
        """Rebuild the search entries of the entities that lost a tag (#1539).

        Products and contracts; assets index their tags from the shared store too, but
        are rebuilt in one batch by ``_refresh_asset_search``, so they are skipped here.
        Best effort: a failure is logged and never fails the delete.
        Products are built with this TagsManager, so the rebuilt entry keeps the tags
        the product still has (a manager without it indexes no tags at all).
        """
        from src.common.app_state import get_app_state_manager
        from src.controller.data_contracts_manager import reindex_contract_in_search_index
        from src.controller.data_products_manager import DataProductsManager
        from src.db_models.data_contracts import DataContractDb
        from src.db_models.data_products import DataProductDb

        search_manager = get_app_state_manager('search_manager')
        if search_manager is None:
            return
        for entity_id, entity_type in affected:
            # A savepoint per entity: on PostgreSQL a failed read would otherwise abort
            # the request transaction, and the audit write after this delete with it.
            try:
                with db.begin_nested():
                    if entity_type == 'data_product':
                        if db.get(DataProductDb, entity_id) is None:
                            continue
                        manager = DataProductsManager(
                            db=db,
                            notifications_manager=get_app_state_manager('notifications_manager'),
                            tags_manager=self,
                        )
                        manager.set_search_manager(search_manager)
                        product = manager.get_product(str(entity_id))
                        if product is not None:
                            manager._update_search_index(product)
                    elif entity_type == 'data_contract':
                        row = db.get(DataContractDb, entity_id)
                        if row is not None:
                            reindex_contract_in_search_index(row, db)
            except Exception as e:
                logger.warning(f"Search entry of {entity_type} {entity_id} not refreshed after tag delete: {e}")

    def _deliver_namespace_of_tag(
        self, db: Session, namespace_id: Optional[UUID], user_email: Optional[str],
        background_tasks: Optional[Any] = None,
    ) -> None:
        """A tag changed: its namespace's file, which lists the tags, is delivered again.

        Called after the commit. With ``background_tasks`` (the routes) the delivery
        runs after the response, off the event loop: a Git write can wait for the
        working-copy lock during a push. Without them it runs inline.
        """
        if namespace_id is None:
            return
        from src.controller.delivery_service import DeliveryChangeType
        db_namespace = self._namespace_repo.get(db, id=namespace_id)
        if db_namespace is not None:
            self._queue_delivery(
                entity=db_namespace, change_type=DeliveryChangeType.TAG_UPDATE, user=user_email,
                background_tasks=background_tasks,
            )

    # --- Namespace Permission Methods ---
    def add_permission_to_namespace(self, db: Session, *, namespace_id: UUID, perm_in: TagNamespacePermissionCreate, user_email: Optional[str]) -> TagNamespacePermission:
        ns = self._namespace_repo.get(db, id=namespace_id)
        if not ns:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Namespace with ID '{namespace_id}' not found.")
        
        existing_perm = self._permission_repo.get_by_namespace_and_group(db, namespace_id=namespace_id, group_id=perm_in.group_id)
        if existing_perm:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, 
                                detail=f"Permission for group '{perm_in.group_id}' on namespace '{namespace_id}' already exists.")
        
        perm_in.namespace_id = namespace_id # Ensure namespace_id is set if not already
        db_perm = self._permission_repo.create(db, obj_in=perm_in, user_email=user_email)
        db.commit()
        db.refresh(db_perm)
        return TagNamespacePermission.from_orm(db_perm)

    def get_namespace_permission(self, db: Session, *, perm_id: UUID) -> Optional[TagNamespacePermission]:
        db_perm = self._permission_repo.get(db, id=perm_id)
        return TagNamespacePermission.from_orm(db_perm) if db_perm else None

    def list_permissions_for_namespace(self, db: Session, *, namespace_id: UUID, skip: int = 0, limit: Optional[int] = None) -> List[TagNamespacePermission]:
        # Add skip/limit to repository method if needed, for now fetching all for a namespace.
        db_perms = self._permission_repo.get_permissions_for_namespace(db, namespace_id=namespace_id)
        # Apply skip/limit here if repo doesn't support it directly for this specific query
        return [TagNamespacePermission.from_orm(p) for p in db_perms[skip : skip + limit if limit is not None else None]]

    def update_namespace_permission(self, db: Session, *, perm_id: UUID, perm_in: TagNamespacePermissionUpdate, user_email: Optional[str]) -> Optional[TagNamespacePermission]:
        db_perm = self._permission_repo.get(db, id=perm_id)
        if not db_perm:
            return None
        
        # If group_id is changing, ensure it doesn't conflict with an existing perm for the new group_id on the same namespace
        if perm_in.group_id and perm_in.group_id != db_perm.group_id:
            existing_perm_for_new_group = self._permission_repo.get_by_namespace_and_group(
                db, namespace_id=db_perm.namespace_id, group_id=perm_in.group_id
            )
            if existing_perm_for_new_group and existing_perm_for_new_group.id != perm_id:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, 
                                    detail=f"A permission for group '{perm_in.group_id}' on this namespace already exists.")

        updated_db_perm = self._permission_repo.update(db, db_obj=db_perm, obj_in=perm_in) # user_email not used in CRUDBase.update
        db.commit()
        db.refresh(updated_db_perm)
        return TagNamespacePermission.from_orm(updated_db_perm)

    def remove_permission_from_namespace(self, db: Session, *, perm_id: UUID) -> bool:
        deleted_count = self._permission_repo.remove(db, id=perm_id)
        if deleted_count:
            db.commit()
            return True
        return False

    # --- Entity-Tag Relationship Methods ---
    def get_entities_for_tag(
        self, 
        db: Session, 
        *, 
        tag_id: UUID, 
        entity_type: Optional[str] = None
    ) -> List[dict]:
        """Get all entities that have a specific tag assigned.
        
        Returns a list of dicts containing entity_id, entity_type, assigned_value, 
        assigned_by, and assigned_at.
        """
        from src.db_models.tags import EntityTagAssociationDb
        
        query = db.query(EntityTagAssociationDb).filter(EntityTagAssociationDb.tag_id == tag_id)
        if entity_type:
            # An asset type in any casing filters on ``asset``, the type the writes store
            entity_type = self._entity_type(entity_type)
            query = query.filter(EntityTagAssociationDb.entity_type == entity_type)
        
        associations = query.all()
        return [
            {
                "entity_id": assoc.entity_id,
                "entity_type": assoc.entity_type,
                "assigned_value": assoc.assigned_value,
                "assigned_by": assoc.assigned_by,
                "assigned_at": assoc.assigned_at.isoformat() if assoc.assigned_at else None
            }
            for assoc in associations
        ]

    # --- SearchableAsset Implementation ---
    def _build_search_index_item(self, tag_db_obj: TagDb) -> Optional[SearchIndexItem]:
        """Build a SearchIndexItem from a TagDb model."""
        if not tag_db_obj.id or not tag_db_obj.name or not tag_db_obj.namespace:
            logger.warning(
                f"Skipping tag for search indexing due to missing id, name, or namespace: {tag_db_obj}"
            )
            return None
        tag_api_model = Tag.from_orm(tag_db_obj)
        extra_data = {
            "category": tag_api_model.namespace_name or DEFAULT_NAMESPACE_NAME,
            "status": tag_api_model.status.value if tag_api_model.status else "",
        }
        search_query = f"tag:{tag_api_model.fully_qualified_name}"
        return SearchIndexItem(
            id=f"tag::{tag_api_model.id}",
            type="tag",
            feature_id="tags",
            title=tag_api_model.fully_qualified_name,
            description=tag_api_model.description
            or f"Tag: {tag_api_model.name} in namespace {tag_api_model.namespace_name}",
            link=f"/search?tab=app&app_query={search_query}",
            tags=[
                tag_api_model.name,
                tag_api_model.namespace_name or DEFAULT_NAMESPACE_NAME,
                f"status:{tag_api_model.status.value}",
            ],
            extra_data=extra_data,
        )

    def _update_search_index(self, tag_db_obj: TagDb) -> None:
        """Upsert a single tag into the search index."""
        item = self._build_search_index_item(tag_db_obj)
        if item:
            self._notify_index_upsert(item)

    def get_search_index_items(self) -> List[SearchIndexItem]:
        logger.info("TagsManager: Fetching tags for search indexing...")
        items: List[SearchIndexItem] = []
        try:
            session_factory = get_session_factory()
            if not session_factory:
                logger.warning("Session factory not available; cannot index tags.")
                return []

            with session_factory() as db:
                # Fetch all tags with their namespaces for FQN
                db_tags = self._tag_repo.get_multi_with_filters(db, limit=10000)

                for tag_db_obj in db_tags:
                    item = self._build_search_index_item(tag_db_obj)
                    if item:
                        items.append(item)

            logger.info(f"TagsManager: Prepared {len(items)} tags for search index.")
            return items
        except Exception as e:
            logger.error(
                f"TagsManager: Error fetching or mapping tags for search: {e}", exc_info=True
            )
            return []
