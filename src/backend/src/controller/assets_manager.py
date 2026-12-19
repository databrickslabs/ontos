from typing import Any, Callable, Dict, List, Optional
from uuid import UUID

from databricks.sdk import WorkspaceClient
from sqlalchemy import func
from sqlalchemy.orm import Session, object_session
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.exc import IntegrityError

from src.controller.entity_data_cleanup import remove_entity_rows
from src.repositories.assets_repository import asset_type_repo, asset_repo, asset_relationship_repo
from src.common.version_visibility import is_visible_consumer
from src.repositories.entity_domain_association_repository import entity_domain_repo
from src.common.uc_comments import split_column_location
from src.repositories.business_owners_repository import business_owner_repo
from src.repositories.maturity_repository import IN_CLAUSE_CHUNK, maturity_repo
from src.models.assets import (
    description_sync_state,
    AssetTypeCreate, AssetTypeUpdate, AssetTypeRead, AssetTypeSummary,
    AssetCreate, AssetUpdate, AssetRead, AssetSummary,
    AssetRelationshipCreate, AssetRelationshipRead,
    PaginatedAssetSummary,
    DeletePreviewItem, CascadeDeleteResult,
    PHYSICAL_TABLE_ASSET_TYPES, PROPERTIES_MODE_MERGE, public_properties, same_instant, same_json_value,
    updated_public_properties, with_internal_properties,
)
from src.db_models.assets import AssetTypeDb, AssetDb, AssetRelationshipDb
from src.common.api_errors import CodedValueError
from src.common.errors import ConflictError, NotFoundError, ValidationError
from src.common.logging import get_logger
from src.common.odcs_logical_types import column_logical_type, schemas_for_version
from src.common.search_interfaces import SearchableAsset, SearchIndexItem
from src.common.database import get_session_factory
from src.controller.change_log_manager import change_log_manager
from src.controller.asset_description_history import (
    current_description_source, record_description_change,
)
from src.controller.costs_manager import CostsManager
from src.controller.metadata_manager import MetadataManager
from src.controller.tags_manager import TagsManager
from src.common.asset_search_item import build_asset_search_item
from src.models.tags import AssignedTagCreate, TAG_NAMESPACE_SEPARATOR

logger = get_logger(__name__)

_UNSET = object()

ONTOS_NS = "http://ontos.app/ontology#"


def _retired_type_detail(type_name: str, used_for: str) -> Dict[str, Any]:
    """422 detail for a retired asset type; the UI translates ``code`` (#970)."""
    return {
        "code": "asset_type_retired",
        "message": f"Asset type '{type_name}' is retired and cannot be used for {used_for}.",
        "params": {"name": type_name},
    }


class BelowFirstLevelNeedsOwnerError(CodedValueError):
    """``below_first_maturity_level`` without ``owned_by_me``: refused, since it
    reads the caller's UC grant on every candidate table."""

    code = 'below_first_maturity_level_needs_owned_by_me'

    def __init__(self):
        super().__init__(
            "below_first_maturity_level=true needs owned_by_me=true: it reads each "
            "candidate table in Unity Catalog with your token."
        )


class AssetsManager(SearchableAsset):
    def __init__(self, ontology_schema_manager=None):
        self._type_repo = asset_type_repo
        self._asset_repo = asset_repo
        self._rel_repo = asset_relationship_repo
        self._ontology = ontology_schema_manager
        self._metadata_manager = MetadataManager()
        self._costs_manager = CostsManager()
        self._tags_manager = TagsManager()
        logger.debug("AssetsManager initialized (ontology validation=%s).", self._ontology is not None)

    # --- Helpers ---

    def _type_to_read(self, db: Session, db_type: AssetTypeDb) -> AssetTypeRead:
        """Convert DB asset type to read model with asset count."""
        read = AssetTypeRead.model_validate(db_type)
        read.asset_count = self._type_repo.get_asset_count(db, db_type.id)
        return read

    def _type_to_summary(self, db_type: AssetTypeDb) -> AssetTypeSummary:
        return AssetTypeSummary.model_validate(db_type)

    def _asset_to_read(self, db_asset: AssetDb) -> AssetRead:
        read = AssetRead.model_validate(db_asset)
        if db_asset.asset_type:
            read.asset_type_name = db_asset.asset_type.name
        # Merge source and target relationships into a single list
        rels = []
        if db_asset.source_relationships:
            rels.extend([AssetRelationshipRead.model_validate(r) for r in db_asset.source_relationships])
        if db_asset.target_relationships:
            rels.extend([AssetRelationshipRead.model_validate(r) for r in db_asset.target_relationships])
        read.relationships = rels
        read.description_sync = description_sync_state(db_asset.properties)
        # Attach polymorphic domain assignments from the junction table.
        session = object_session(db_asset)
        if session is not None:
            assigned = entity_domain_repo.get_domains_for_entity(
                session, entity_type="asset", entity_id=str(db_asset.id)
            )
            read.domains = assigned
            read.domain_ids = [d.domain_id for d in assigned]
            read.primary_domain_id = next((d.domain_id for d in assigned if d.is_primary), None)
            read.tags = self._tags_manager.list_assigned_tags(
                session, entity_id=str(db_asset.id), entity_type="asset"
            )
        return read

    def _check_tags(
        self, db: Session, tags: Optional[List[AssignedTagCreate]], asset_id: Optional[UUID] = None,
    ) -> None:
        """Refuse tags whose namespace doesn't exist, whose name is empty, that would be
        created with a name a tag can't have, or whose value is outside the tag's possible
        values (422), before anything is written: the asset row is flushed before its tags,
        so a refusal there would leave it written in a transaction the caller commits.
        ``asset_id``: the stored asset, whose stored values are not checked again (#1421)."""
        for tag in tags or []:
            fqn = tag.tag_fqn or ""
            if fqn.startswith(TAG_NAMESPACE_SEPARATOR) or fqn.endswith(TAG_NAMESPACE_SEPARATOR):
                raise ValidationError(f"Invalid tag '{fqn}': give both the namespace and the name around '/'.")
        missing = self._tags_manager.unknown_tag_namespaces(db, tags or [])
        if missing:
            raise ValidationError(f"Tag namespace '{missing[0]}' not found.")
        invalid = self._tags_manager.invalid_new_tag_names(db, tags or [])
        if invalid:
            raise ValidationError(
                f"Invalid tag name in '{invalid[0]}': use letters, numbers, underscores or hyphens."
            )
        if tags:
            self._tags_manager.check_assigned_values(
                db, tags,
                entity_id=str(asset_id) if asset_id else None,
                entity_type="asset" if asset_id else None,
            )

    # Hierarchical relationship types where source = parent, target = child
    _HIERARCHICAL_RELS = {"hasColumn", "hasTable", "hasView", "hasDataset", "hasPart", "contains"}

    def _asset_to_summary(self, db_asset: AssetDb) -> AssetSummary:
        summary = AssetSummary.model_validate(db_asset)
        if db_asset.asset_type:
            summary.asset_type_name = db_asset.asset_type.name
        if db_asset.target_relationships:
            for rel in db_asset.target_relationships:
                if rel.relationship_type in self._HIERARCHICAL_RELS and rel.source_asset:
                    summary.parent_id = rel.source_asset.id
                    summary.parent_name = rel.source_asset.name
                    break
        return summary

    # --- JSON Schema validation ---

    # Fields that live on the Asset model itself and should not be required
    # inside the free-form ``properties`` dict.
    _TOP_LEVEL_ASSET_FIELDS = frozenset({
        "name", "description", "status", "platform", "location",
        "domain_ids", "primary_domain_id", "tags",
    })

    def _validate_properties(self, db: Session, asset_type_id: UUID, properties: Optional[Dict[str, Any]]) -> None:
        """Validate asset properties against ontology-derived JSON Schema."""
        if not self._ontology or not properties:
            return

        db_type = self._type_repo.get(db, asset_type_id)
        if not db_type:
            return

        type_iri = f"{ONTOS_NS}{db_type.name}"
        try:
            schema_def = self._ontology.get_entity_type_schema(type_iri)
        except Exception:
            return

        if not schema_def:
            return

        json_schema = schema_def.json_schema
        if not json_schema:
            return

        import copy
        schema = copy.deepcopy(json_schema)
        schema.pop("required", None)

        try:
            import jsonschema
            jsonschema.validate(instance=properties, schema=schema)
        except jsonschema.ValidationError as e:
            raise ValidationError(
                f"Asset properties validation failed for type '{db_type.name}': {e.message}"
            )

    # --- Asset Type CRUD ---

    def create_asset_type(self, db: Session, *, type_in: AssetTypeCreate, current_user_id: str) -> AssetTypeRead:
        """Creates a new asset type."""
        existing = self._type_repo.get_by_name(db, name=type_in.name)
        if existing:
            raise ConflictError(f"Asset type '{type_in.name}' already exists.")

        data = type_in.model_dump()
        data["created_by"] = current_user_id
        db_type = AssetTypeDb(**data)

        try:
            db.add(db_type)
            db.flush()
            db.refresh(db_type)
            logger.info(f"Created asset type '{db_type.name}' (id: {db_type.id})")
            return self._type_to_read(db, db_type)
        except IntegrityError as e:
            db.rollback()
            if "unique constraint" in str(e).lower():
                raise ConflictError(f"Asset type '{type_in.name}' already exists.")
            raise

    def get_asset_type(self, db: Session, type_id: UUID) -> Optional[AssetTypeRead]:
        db_type = self._type_repo.get(db, type_id)
        if not db_type:
            return None
        return self._type_to_read(db, db_type)

    def get_all_asset_types(
        self, db: Session, *, skip: int = 0, limit: Optional[int] = None,
        category: Optional[str] = None, status: Optional[str] = None, include_retired: bool = False,
    ) -> List[AssetTypeRead]:
        db_types = self._type_repo.get_multi_filtered(
            db, skip=skip, limit=limit, category=category, status=status, include_retired=include_retired,
        )
        return [self._type_to_read(db, t) for t in db_types]

    def get_asset_types_summary(self, db: Session) -> List[AssetTypeSummary]:
        db_types = self._type_repo.get_multi_filtered(db)
        return [self._type_to_summary(t) for t in db_types]

    def update_asset_type(self, db: Session, *, type_id: UUID, type_in: AssetTypeUpdate, current_user_id: str) -> AssetTypeRead:
        db_type = self._type_repo.get(db, type_id)
        if not db_type:
            raise NotFoundError(f"Asset type '{type_id}' not found.")

        if type_in.name and type_in.name != db_type.name:
            existing = self._type_repo.get_by_name(db, name=type_in.name)
            if existing:
                raise ConflictError(f"Asset type '{type_in.name}' already exists.")

        update_data = type_in.model_dump(exclude_unset=True)
        status = update_data.get("status")
        if db_type.is_system and status is not None and str(getattr(status, "value", status)) == "retired" \
                and db_type.status != "retired":
            # The ontology sync owns a system type's retirement (#970): it would make a
            # type the ontology defines active again at the next start
            raise ValidationError({
                "code": "asset_type_retire_system",
                "message": f"Asset type '{db_type.name}' is a system type; the ontology decides whether it is retired.",
                "params": {"name": db_type.name},
            })
        try:
            updated = self._type_repo.update(db=db, db_obj=db_type, obj_in=update_data)
            db.flush()
            db.refresh(updated)
            logger.info(f"Updated asset type '{updated.name}' (id: {type_id})")
            return self._type_to_read(db, updated)
        except IntegrityError as e:
            db.rollback()
            if "unique constraint" in str(e).lower():
                raise ConflictError(f"Asset type name conflict.")
            raise

    def delete_asset_type(self, db: Session, *, type_id: UUID) -> AssetTypeRead:
        db_type = self._type_repo.get(db, type_id)
        if not db_type:
            raise NotFoundError(f"Asset type '{type_id}' not found.")

        # Check for existing assets of this type
        count = self._type_repo.get_asset_count(db, type_id)
        if count > 0:
            raise ConflictError(f"Cannot delete asset type '{db_type.name}': {count} assets still reference it.")

        read = self._type_to_read(db, db_type)
        self._type_repo.remove(db=db, id=type_id)
        logger.info(f"Deleted asset type '{read.name}' (id: {type_id})")
        return read

    # --- Asset CRUD ---

    def create_asset(self, db: Session, *, asset_in: AssetCreate, current_user_id: str) -> AssetRead:
        """Creates a new asset; a table, view or column description is logged in its history."""
        db_type = self._type_repo.get(db, asset_in.asset_type_id)
        if not db_type:
            raise NotFoundError(f"Asset type '{asset_in.asset_type_id}' not found.")
        if db_type.status == "retired":
            raise ValidationError(_retired_type_detail(db_type.name, "new assets"))

        self._validate_properties(db, asset_in.asset_type_id, asset_in.properties)

        self._check_tags(db, asset_in.tags)
        data = asset_in.model_dump(exclude={"tags"})
        domain_ids = data.pop("domain_ids", None) or []
        primary_domain_id = data.pop("primary_domain_id", None)
        # A stage of its lifecycle stage group; without one, the group's first
        # active stage (assets were created active before stage groups)
        from src.controller.lifecycle_service import lifecycle_service
        data["lifecycle_stage_group_id"], data["status"] = lifecycle_service.stage_for_new(
            db, 'asset', data.get("lifecycle_stage_group_id"), data.get("status"),
            default_category='active',
        )
        data["created_by"] = current_user_id
        db_asset = AssetDb(**data)

        try:
            db.add(db_asset)
            db.flush()
            db.refresh(db_asset)
            # Assign domains via the junction table.
            if domain_ids:
                entity_domain_repo.set_domains_for_entity(
                    db, entity_type="asset", entity_id=str(db_asset.id),
                    domain_ids=domain_ids, primary_domain_id=primary_domain_id,
                    assigned_by=current_user_id,
                )
            if asset_in.tags is not None:
                self._set_asset_tags(db, db_asset.id, asset_in.tags, current_user_id)
            # Reload with relationships
            db_asset = self._asset_repo.get_with_relationships(db, db_asset.id)
            logger.info(f"Created asset '{db_asset.name}' (id: {db_asset.id})")
            # Not best-effort: the history is stored with the asset, or the creation fails
            record_description_change(
                db, db_asset, before=None, after=db_asset.description,
                source=current_description_source(), username=current_user_id)
            try:
                change_log_manager.log_change(
                    db,
                    entity_type="asset",
                    entity_id=str(db_asset.id),
                    action="created",
                    username=current_user_id,
                    details_json=f'{{"name": "{db_asset.name}", "asset_type": "{db_type.name}"}}',
                )
            except Exception as e:
                logger.warning(f"Failed to log change for asset creation: {e}")
            self._update_search_index(db_asset)
            return self._asset_to_read(db_asset)
        except IntegrityError as e:
            db.rollback()
            if "unique constraint" in str(e).lower():
                raise ConflictError(f"Asset identity conflict.")
            raise

    def get_asset(self, db: Session, asset_id: UUID) -> Optional[AssetRead]:
        db_asset = self._asset_repo.get_with_relationships(db, asset_id)
        if not db_asset:
            return None
        return self._asset_to_read(db_asset)

    def asset_exists(self, db: Session, asset_id: UUID) -> bool:
        """Whether an asset has this id (without loading its relationships)."""
        return self._asset_repo.get(db, asset_id) is not None

    # --- Data-Product asset scoping (issue #347) ---
    #
    # Data Consumers (and other non-admin users) should only see assets linked
    # to Data Products they can access. Admins are exempt — they see all assets.
    # The orchestration lives here on the Assets controller; the underlying DB
    # queries live on the data-products + entity-relationships repositories.

    def resolve_accessible_asset_ids(
        self,
        db: Session,
        *,
        data_products_manager,
        is_admin: bool,
    ) -> Optional[List[UUID]]:
        """Return asset UUIDs accessible to the current user.

        - Returns ``None`` to indicate "no restriction" (admin path).
        - Returns a (possibly empty) list of asset UUIDs the user is allowed
          to see (Producers + Consumers).

        Reuses ``DataProductsManager.list_products`` so there is one source of
        truth for "which DPs can this user access" — that listing already
        applies project-membership and admin filters.
        """
        if is_admin:
            return None
        try:
            products = data_products_manager.list_products(is_admin=True)
            products = [p for p in products if is_visible_consumer(p)]
        except Exception:
            logger.exception("Failed to list accessible data products for scoping")
            return []

        dp_ids = {str(p.id) for p in products if getattr(p, "id", None)}
        if not dp_ids:
            return []

        asset_ids = data_products_manager.list_linked_asset_ids_for_products(
            db, product_ids=dp_ids,
        )
        # The tree the product page's hierarchy shows (#1614): the product's
        # datasets, their tables and views, and those tables' and views' columns.
        from src.repositories.entity_relationships_repository import entity_relationship_repo

        tree = entity_relationship_repo.get_product_tree_asset_ids(db, product_ids=dp_ids)
        return list(set(asset_ids) | tree)

    def is_asset_accessible(
        self,
        db: Session,
        *,
        asset_id: UUID,
        data_products_manager,
        is_admin: bool,
    ) -> bool:
        """Single-asset variant for ``GET /api/assets/{id}``.

        Admins always pass. Non-admins pass iff the asset is linked to at least
        one accessible DP/OutputPort.
        """
        if is_admin:
            return True
        accessible_ids = self.resolve_accessible_asset_ids(
            db, data_products_manager=data_products_manager, is_admin=False,
        )
        if accessible_ids is None:
            return True
        return asset_id in set(accessible_ids)

    def get_all_assets(
        self, db: Session, *, skip: int = 0, limit: int = 100,
        asset_type_id: Optional[UUID] = None, asset_type_names: Optional[List[str]] = None,
        platform: Optional[str] = None, domain_id: Optional[str] = None,
        domain_ids: Optional[List[str]] = None,
        status: Optional[str] = None, name: Optional[str] = None,
        restrict_to_ids: Optional[List[UUID]] = None,
        owner_email: Optional[str] = None,
        below_first_maturity_level: bool = False,
        uc_workspace_client: Optional[Callable[[], Any]] = None,
    ) -> PaginatedAssetSummary:
        """Gets a paginated page of asset summaries.

        ``restrict_to_ids`` (when not None) limits results to the given asset
        UUIDs — used by role-aware Data Product scoping. An empty list
        intentionally yields zero results. Domain filtering (``domain_id`` /
        ``domain_ids``) is any-of via the junction table.

        ``owner_email`` (when not None) keeps only the assets with an active
        business-owner assignment for that user. It intersects with
        ``restrict_to_ids``, so it can only narrow the result.

        ``below_first_maturity_level`` keeps only the assets whose latest maturity
        evaluation reached no level (tables and views; never-evaluated assets are
        left out). It narrows the same way, and needs ``owner_email``
        (``BelowFirstLevelNeedsOwnerError`` without it): it reads a UC table per
        candidate. A stored level comes from the Unity Catalog read of whoever
        evaluated it, so an asset whose snapshot was evaluated against a UC table
        is kept only when ``uc_workspace_client`` (the caller's own client factory)
        reads that table now; without one, such assets are left out.
        """
        if below_first_maturity_level and owner_email is None:
            raise BelowFirstLevelNeedsOwnerError()
        if owner_email is not None:
            restrict_to_ids = self._narrow_to_owned(db, owner_email, restrict_to_ids)
        if below_first_maturity_level:
            restrict_to_ids = self._narrow_to_below_first_level(
                db, restrict_to_ids, uc_workspace_client,
            )
        filter_kwargs = dict(
            asset_type_id=asset_type_id, asset_type_names=asset_type_names,
            platform=platform, domain_id=domain_id, domain_ids=domain_ids, status=status, name=name,
            restrict_to_ids=restrict_to_ids,
        )
        db_assets = self._asset_repo.get_multi_filtered(
            db, skip=skip, limit=limit, **filter_kwargs,
        )
        total = self._asset_repo.count_filtered(db, **filter_kwargs)
        summaries = [self._asset_to_summary(a) for a in db_assets]
        if summaries:
            tags_map = self._tags_manager.list_assigned_tags_for_entities(
                db, entity_ids=[str(s.id) for s in summaries], entity_type="asset"
            )
            for s in summaries:
                s.tags = tags_map.get(str(s.id), [])
        # Batch-load domain assignments for the page (avoids N+1) and attach to summaries
        # so list rows show domain badges and edit dialogs preserve domains on save (#520).
        if summaries:
            domains_map = entity_domain_repo.get_domains_for_entities(
                db, entity_type="asset", entity_ids=[str(s.id) for s in summaries]
            )
            for s in summaries:
                assigned = domains_map.get(str(s.id), [])
                s.domains = assigned
                s.domain_ids = [d.domain_id for d in assigned]
                s.primary_domain_id = next((d.domain_id for d in assigned if d.is_primary), None)
        return PaginatedAssetSummary(
            items=summaries,
            total=total,
            skip=skip,
            limit=limit,
        )

    @staticmethod
    def _narrow_to_owned(
        db: Session, owner_email: str, restrict_to_ids: Optional[List[UUID]],
    ) -> List[UUID]:
        """Asset IDs the user actively owns, intersected with ``restrict_to_ids`` if set."""
        owned: set = set()
        if owner_email:
            for ownership in business_owner_repo.get_by_user(
                db, user_email=owner_email, active_only=True,
            ):
                if ownership.object_type != "asset":
                    continue
                try:
                    owned.add(UUID(str(ownership.object_id)))
                except ValueError:
                    logger.warning("Skipping ownership with a non-UUID asset id")
        if restrict_to_ids is not None:
            owned &= {UUID(str(i)) for i in restrict_to_ids}
        return sorted(owned, key=str)

    @staticmethod
    def _narrow_to_below_first_level(
        db: Session, restrict_to_ids: Optional[List[UUID]],
        uc_workspace_client: Optional[Callable[[], Any]] = None,
    ) -> List[UUID]:
        """Asset IDs below the first maturity level, intersected with ``restrict_to_ids``.

        The latest snapshot of an asset is kept only when ``uc_workspace_client``
        reads the UC table it was evaluated against (the history's rule: that
        table, or the asset's current one when the snapshot doesn't record it;
        one ``tables.get`` per table; fails closed).
        """
        from src.controller.entity_dict_builder import (
            SNAPSHOT_UC_TABLE_UNKNOWN, snapshot_uc_table, uc_table_name, uc_table_name_readable,
        )

        snapshot_of: Dict[UUID, Optional[str]] = {}
        candidates = None if restrict_to_ids is None else [str(i) for i in restrict_to_ids]
        for entity_id, gate_results_json in maturity_repo.latest_snapshots_below_first_level(
            db, entity_type="Asset", entity_ids=candidates,
        ):
            try:
                snapshot_of[UUID(str(entity_id))] = gate_results_json
            except ValueError:
                logger.warning("Skipping a maturity snapshot with a non-UUID asset id")
        below = sorted(snapshot_of, key=str)
        if restrict_to_ids is not None:
            allowed = {UUID(str(i)) for i in restrict_to_ids}
            below = [i for i in below if i in allowed]
        readable: Dict[Any, bool] = {}
        kept: List[UUID] = []
        # Chunked like the candidate list (bind-parameter limits)
        for start in range(0, len(below), IN_CLAUSE_CHUNK):
            chunk = below[start:start + IN_CLAUSE_CHUNK]
            for row in db.query(AssetDb).filter(AssetDb.id.in_(chunk)).all():
                table = snapshot_uc_table(
                    snapshot_of[row.id], uc_table_name(row.platform, row.location),
                )
                if table is SNAPSHOT_UC_TABLE_UNKNOWN:
                    continue
                if table not in readable:
                    readable[table] = uc_table_name_readable(
                        table, uc_workspace_client, asset_id=str(row.id),
                    )
                if readable[table]:
                    kept.append(row.id)
        return sorted(kept, key=str)

    def update_asset(
        self, db: Session, *, asset_id: UUID, asset_in: AssetUpdate, current_user_id: str,
        commit: bool = True, reindex: bool = True,
    ) -> AssetRead:
        """Update an asset. ``commit=False``: only flushed, the caller's transaction decides.

        ``reindex=False``: the search index is not touched; the caller upserts it once for
        all its assets (``upsert_search_index_for``) after its commit."""
        db_asset = self._asset_repo.get(db, asset_id)
        if not db_asset:
            raise NotFoundError(f"Asset '{asset_id}' not found.")
        previous_description = db_asset.description

        if asset_in.asset_type_id and asset_in.asset_type_id != db_asset.asset_type_id:
            db_type = self._type_repo.get(db, asset_in.asset_type_id)
            if not db_type:
                raise NotFoundError(f"Asset type '{asset_in.asset_type_id}' not found.")
            if db_type.status == "retired":
                raise ValidationError(_retired_type_detail(db_type.name, "assets"))

        self.check_unchanged_since(db_asset, asset_in.expected_updated_at)
        effective_type_id = asset_in.asset_type_id or db_asset.asset_type_id
        type_changed = str(effective_type_id) != str(db_asset.asset_type_id)
        update_data = asset_in.model_dump(
            exclude_unset=True, exclude={'properties_mode', 'expected_updated_at', 'tags'})
        if 'properties' in update_data:
            # Replace or merge (#1629). Clients never see the internal keys, so they
            # can't send them back: the stored ones are always kept
            new_public = updated_public_properties(
                update_data['properties'], db_asset.properties, asset_in.properties_mode)
            # Only what the update changes: a stored legacy value that doesn't fit the
            # schema doesn't block an edit of another field. A type change checks them
            # all: none was checked against the new type.
            stored = db_asset.properties or {}
            checked = new_public if type_changed else {
                k: v for k, v in new_public.items()
                if not same_json_value(stored.get(k, _UNSET), v)}
            self._validate_properties(db, effective_type_id, checked)
            if asset_in.properties_mode == PROPERTIES_MODE_MERGE and same_json_value(
                    new_public, public_properties(db_asset.properties) or {}):
                # A merge that changes nothing is no change
                update_data.pop('properties')
            else:
                update_data['properties'] = with_internal_properties(
                    new_public, db_asset.properties)
                if not same_json_value(update_data['properties'], db_asset.properties or {}):
                    # The JSON column compares with ==, which takes 30.0 for 30 and
                    # True for 1: set it here, marked changed, so such a change is saved
                    db_asset.properties = update_data['properties']
                    flag_modified(db_asset, 'properties')
        elif type_changed:
            # Omitted, the stored properties are kept: on a type change they must fit
            # the new type
            self._validate_properties(
                db, effective_type_id, public_properties(db_asset.properties))

        self._check_tags(db, asset_in.tags, asset_id)

        # A status change is a move its lifecycle stage group must allow
        # (coded invalid_status_transition otherwise); repeating it is no change
        from src.controller.lifecycle_service import lifecycle_service
        if 'status' in update_data:
            requested = (update_data.get('status') or '').strip().lower()
            if not requested or requested == (db_asset.status or '').lower():
                update_data.pop('status')
            else:
                _from, update_data['status'] = lifecycle_service.check_transition(
                    db, 'asset', db_asset, requested,
                )
        tags_changed = False
        domains_provided = 'domain_ids' in update_data
        domain_ids = update_data.pop('domain_ids', None) or []
        primary_domain_id = update_data.pop('primary_domain_id', None)
        try:
            updated = self._asset_repo.update(db=db, db_obj=db_asset, obj_in=update_data)
            db.flush()
            db.refresh(updated)
            # Replace domain assignments if the caller supplied domain_ids.
            if domains_provided:
                before = self._domain_assignment(db, updated.id)
                entity_domain_repo.set_domains_for_entity(
                    db, entity_type="asset", entity_id=str(updated.id),
                    domain_ids=domain_ids, primary_domain_id=primary_domain_id,
                    assigned_by=current_user_id,
                )
                if self._domain_assignment(db, updated.id) != before:
                    # The assignment lives in another table: mark the asset changed,
                    # so an expected_updated_at read before it no longer matches
                    updated.updated_at = func.now()
                    db.flush()
            if asset_in.tags is not None:
                tags_before = self._tag_assignment(db, updated.id)
                self._set_asset_tags(db, updated.id, asset_in.tags, current_user_id)
                tags_changed = self._tag_assignment(db, updated.id) != tags_before
                if tags_changed:
                    # Tags live on the shared tag store, another table: as for domains
                    updated.updated_at = func.now()
                    db.flush()
            updated = self._asset_repo.get_with_relationships(db, updated.id)
            logger.info(f"Updated asset '{updated.name}' (id: {asset_id})")
            if 'description' in update_data:
                # Not best-effort: the history is stored with the change, or the save fails
                record_description_change(
                    db, updated, before=previous_description, after=updated.description,
                    source=current_description_source(), username=current_user_id)
            try:
                change_log_manager.log_change_with_details(
                    db,
                    entity_type="asset",
                    entity_id=str(asset_id),
                    action="updated",
                    username=current_user_id,
                    # tags are written to the shared store, not through update_data
                    details={
                        "name": updated.name,
                        "changed_fields": list(update_data.keys()) + (["tags"] if tags_changed else []),
                    },
                    commit=commit,
                )
            except Exception as e:
                logger.warning(f"Failed to log change for asset update: {e}")
            if reindex:
                self._update_search_index(updated)
            return self._asset_to_read(updated)
        except IntegrityError as e:
            db.rollback()
            if "unique constraint" in str(e).lower():
                raise ConflictError("Asset identity conflict.")
            raise

    @staticmethod
    def _domain_assignment(db: Session, asset_id) -> tuple:
        """The asset's assigned domains and which is primary, comparable."""
        rows = entity_domain_repo.get_associations_for_entity(
            db, entity_type="asset", entity_id=str(asset_id))
        return tuple(sorted((str(r.domain_id), bool(r.is_primary)) for r in rows))

    def _tag_assignment(self, db: Session, asset_id) -> tuple:
        """The asset's assigned tags and their values, comparable."""
        rows = self._tags_manager.list_assigned_tags(db, entity_id=str(asset_id), entity_type="asset")
        return tuple(sorted((str(t.tag_id), t.assigned_value or "") for t in rows))

    @staticmethod
    def check_unchanged_since(db_asset: AssetDb, expected_updated_at) -> None:
        """Optimistic concurrency: ConflictError (409) when the asset was changed after
        the client read it at ``expected_updated_at``. None: no check."""
        if expected_updated_at is None or same_instant(db_asset.updated_at, expected_updated_at):
            return
        raise ConflictError(
            f"Asset '{db_asset.id}' was changed since it was read (updated_at "
            f"{db_asset.updated_at.isoformat() if db_asset.updated_at else None}); "
            "read it again and retry.")

    @staticmethod
    def update_table_column_snapshot(db: Session, column: AssetDb) -> None:
        """Copy a Column asset's new description into its table's ``properties.schema``.

        An imported table or view keeps a snapshot of its columns; the table is
        the asset on the same platform located at the column's location minus
        the column name. Called once the column's description is in Unity Catalog.
        """
        if getattr(column.asset_type, 'name', None) != 'Column':
            return
        split = split_column_location(column.location or '')
        if split is None:
            return
        table_location, column_name = split
        tables = db.query(AssetDb).filter(
            AssetDb.location == table_location, AssetDb.platform == column.platform,
            AssetDb.id != column.id,
        ).all()
        for table in tables:
            schema = (table.properties or {}).get('schema')
            columns = schema.get('columns') if isinstance(schema, dict) else None
            if not isinstance(columns, list):
                continue
            changed = False
            new_columns = []
            for entry in columns:
                if isinstance(entry, dict) and entry.get('name') == column_name \
                        and entry.get('description') != column.description:
                    entry = {**entry, 'description': column.description}
                    changed = True
                new_columns.append(entry)
            if changed:
                # New dicts, so the JSON column is seen as changed
                new_schema = {**schema, 'columns': new_columns}
                table.properties = {**table.properties, 'schema': new_schema}
        db.flush()

    def retype_asset(
        self, db: Session, *, asset_id: UUID, from_type: str, to_type: str,
        current_user_id: str, commit: bool = True,
    ) -> int:
        """Change an asset's type and the type name its entity_relationships rows carry.

        entity_relationships stores the asset type name in source_type / target_type, so
        both change together (one commit, with the change-log entry). With
        ``commit=False`` nothing is committed: the caller's transaction (or savepoint)
        keeps or drops the change. Does nothing unless the asset currently has
        ``from_type``. Returns the number of rows rewritten, or -1 when nothing changed.
        """
        from src.repositories.entity_relationships_repository import entity_relationship_repo

        db_asset = self._asset_repo.get(db, asset_id)
        new_type = self._type_repo.get_by_name(db, name=to_type)
        if not db_asset or not new_type or not db_asset.asset_type:
            return -1
        if db_asset.asset_type.name != from_type:
            return -1

        entity_id = str(db_asset.id)
        rewritten = 0
        for rel in entity_relationship_repo.get_for_entity(
                db, entity_type=from_type, entity_id=entity_id):
            source_type = to_type if rel.source_id == entity_id else rel.source_type
            target_type = to_type if rel.target_id == entity_id else rel.target_type
            duplicate = entity_relationship_repo.find_existing(
                db, source_type=source_type, source_id=rel.source_id,
                target_type=target_type, target_id=rel.target_id,
                relationship_type=rel.relationship_type,
            )
            if duplicate is not None:
                db.delete(rel)  # the same link already exists under the new type
            else:
                rel.source_type, rel.target_type = source_type, target_type
            rewritten += 1
        db_asset.asset_type_id = new_type.id
        db.flush()
        change_log_manager.log_change_with_details(
            db,
            entity_type="asset",
            entity_id=entity_id,
            action="retyped",
            username=current_user_id,
            details={
                "location": db_asset.location,
                "from_type": from_type,
                "to_type": to_type,
                "relationships_rewritten": rewritten,
            },
            commit=commit,
        )
        db.refresh(db_asset)
        self._update_search_index(db_asset)
        logger.info(
            "Retyped asset %s (%s) from %s to %s; %d relationship rows rewritten",
            entity_id, db_asset.location, from_type, to_type, rewritten,
        )
        return rewritten

    def _remove_asset_with_data(
        self, db: Session, asset_id: UUID, ws: Optional[WorkspaceClient] = None, user: Optional[str] = None,
    ) -> Dict[str, int]:
        """Delete an asset and what is stored for it (#1343), in the caller's transaction.

        Removes its domain associations, notes, links, documents, attachments
        and cost items (rows with ``entity_type == "asset"`` and its id), then
        the asset row, all in one savepoint: if any of it fails, none of it
        stays (a cascade goes on with the next asset, whose commit would
        otherwise keep this asset's partial deletes). The documents' files
        are deleted from the volume once the transaction commits (kept if it
        rolls back); a file that can't be deleted is logged, never raised.
        Returns the number of rows removed per kind, for the change log.
        """
        entity_id = str(asset_id)
        with db.begin_nested():
            removed: Dict[str, int] = {
                "domains": entity_domain_repo.remove_all_for_entity(
                    db, entity_type="asset", entity_id=entity_id,
                ),
            }
            # Tags, notes, links, documents and cost items (entity_data_cleanup, #1482)
            entity_rows, paths = remove_entity_rows(db, entity_type="asset", entity_id=entity_id, user=user)
            removed.update(entity_rows)
            self._asset_repo.remove(db=db, id=asset_id)
        self._metadata_manager.delete_document_files_after_commit(db, paths, ws)
        return removed

    def delete_asset(
        self, db: Session, *, asset_id: UUID, current_user_id: str = "system",
        ws: Optional[WorkspaceClient] = None,
    ) -> AssetRead:
        db_asset = self._asset_repo.get_with_relationships(db, asset_id)
        if not db_asset:
            raise NotFoundError(f"Asset '{asset_id}' not found.")

        read = self._asset_to_read(db_asset)
        removed = self._remove_asset_with_data(db, asset_id, ws, user=current_user_id)
        self._notify_index_remove(f"asset::{asset_id}")
        logger.info(f"Deleted asset '{read.name}' (id: {asset_id})")
        try:
            change_log_manager.log_change_with_details(
                db,
                entity_type="asset",
                entity_id=str(asset_id),
                action="deleted",
                username=current_user_id,
                details={"name": read.name, "asset_type": read.asset_type_name,
                         "removed": removed},
            )
        except Exception as e:
            logger.warning(f"Failed to log change for asset deletion: {e}")
        return read

    # --- Cascade delete operations ---

    def get_delete_preview(self, db: Session, *, asset_id: UUID) -> DeletePreviewItem:
        """Build a tree of the asset and all hierarchical descendants that would be cascade-deleted."""
        db_asset = self._asset_repo.get_with_relationships(db, asset_id)
        if not db_asset:
            raise NotFoundError(f"Asset '{asset_id}' not found.")
        visited: set = set()
        return self._build_delete_tree(db, db_asset, level=0, visited=visited)

    def _build_delete_tree(
        self, db: Session, db_asset: AssetDb, *, level: int, visited: set,
        relationship_type: Optional[str] = None,
    ) -> DeletePreviewItem:
        visited.add(str(db_asset.id))
        type_name = db_asset.asset_type.name if db_asset.asset_type else None

        children: List[DeletePreviewItem] = []
        if db_asset.source_relationships:
            for rel in db_asset.source_relationships:
                if rel.relationship_type not in self._HIERARCHICAL_RELS:
                    continue
                child_id = str(rel.target_asset_id)
                if child_id in visited:
                    continue
                child_asset = self._asset_repo.get_with_relationships(db, rel.target_asset_id)
                if child_asset:
                    children.append(self._build_delete_tree(
                        db, child_asset,
                        level=level + 1,
                        visited=visited,
                        relationship_type=rel.relationship_type,
                    ))

        return DeletePreviewItem(
            id=db_asset.id,
            name=db_asset.name,
            asset_type_name=type_name,
            relationship_type=relationship_type,
            level=level,
            children=children,
        )

    def cascade_delete_assets(
        self, db: Session, *, asset_ids: List[UUID], current_user_id: str = "system",
        ws: Optional[WorkspaceClient] = None,
    ) -> CascadeDeleteResult:
        """Delete multiple assets in leaf-first order within a single transaction."""
        ordered = self._topological_sort_for_delete(db, asset_ids)
        result = CascadeDeleteResult()
        for aid in ordered:
            try:
                db_asset = self._asset_repo.get_with_relationships(db, aid)
                if not db_asset:
                    result.failed.append({"id": str(aid), "name": "?", "error": "Not found"})
                    continue
                name = db_asset.name
                type_name = db_asset.asset_type.name if db_asset.asset_type else None
                removed = self._remove_asset_with_data(db, aid, ws, user=current_user_id)
                self._notify_index_remove(f"asset::{aid}")
                logger.info(f"Cascade-deleted asset '{name}' (id: {aid})")
                try:
                    change_log_manager.log_change_with_details(
                        db,
                        entity_type="asset",
                        entity_id=str(aid),
                        action="deleted",
                        username=current_user_id,
                        details={"name": name, "asset_type": type_name, "removed": removed},
                    )
                except Exception as e:
                    logger.warning(f"Failed to log change for cascade-deleted asset {aid}: {e}")
                result.deleted.append({"id": str(aid), "name": name, "asset_type_name": type_name})
            except Exception as e:
                logger.warning(f"Failed to cascade-delete asset {aid}: {e}")
                result.failed.append({"id": str(aid), "name": "?", "error": str(e)})
        return result

    def _topological_sort_for_delete(self, db: Session, asset_ids: List[UUID]) -> List[UUID]:
        """Order asset IDs so children come before parents (leaf-first)."""
        id_set = {str(aid) for aid in asset_ids}
        ordered: List[UUID] = []
        visited: set = set()

        def visit(aid: UUID):
            aid_str = str(aid)
            if aid_str in visited or aid_str not in id_set:
                return
            visited.add(aid_str)
            db_asset = self._asset_repo.get_with_relationships(db, aid)
            if db_asset and db_asset.source_relationships:
                for rel in db_asset.source_relationships:
                    if rel.relationship_type in self._HIERARCHICAL_RELS:
                        child_str = str(rel.target_asset_id)
                        if child_str in id_set and child_str not in visited:
                            visit(rel.target_asset_id)
            ordered.append(aid)

        for aid in asset_ids:
            visit(aid)
        return ordered

    # --- Relationship operations ---

    def add_relationship(
        self, db: Session, *, rel_in: AssetRelationshipCreate, current_user_id: str
    ) -> AssetRelationshipRead:
        """Creates a relationship between two assets."""
        # Validate both assets exist
        src = self._asset_repo.get(db, rel_in.source_asset_id)
        if not src:
            raise NotFoundError(f"Source asset '{rel_in.source_asset_id}' not found.")
        tgt = self._asset_repo.get(db, rel_in.target_asset_id)
        if not tgt:
            raise NotFoundError(f"Target asset '{rel_in.target_asset_id}' not found.")

        existing = self._rel_repo.find_existing(
            db,
            source_asset_id=rel_in.source_asset_id,
            target_asset_id=rel_in.target_asset_id,
            relationship_type=rel_in.relationship_type,
        )
        if existing:
            raise ConflictError(f"Relationship already exists.")

        db_rel = AssetRelationshipDb(
            source_asset_id=rel_in.source_asset_id,
            target_asset_id=rel_in.target_asset_id,
            relationship_type=rel_in.relationship_type,
            properties=rel_in.properties,
            created_by=current_user_id,
        )
        db.add(db_rel)
        db.flush()
        db.refresh(db_rel)
        logger.info(f"Created relationship {rel_in.relationship_type} between {rel_in.source_asset_id} -> {rel_in.target_asset_id}")
        return AssetRelationshipRead.model_validate(db_rel)

    def remove_relationship(self, db: Session, *, relationship_id: UUID) -> bool:
        result = self._rel_repo.remove(db=db, id=relationship_id)
        if not result:
            raise NotFoundError(f"Relationship '{relationship_id}' not found.")
        logger.info(f"Removed relationship {relationship_id}")
        return True

    # ------------------------------------------------------------------
    # SearchableAsset implementation
    # ------------------------------------------------------------------

    def _set_asset_tags(self, db: Session, asset_id: UUID, tags: List[AssignedTagCreate], user_email: Optional[str]) -> None:
        """Replace an asset's tags on the shared store, in the caller's transaction."""
        self._tags_manager.set_tags_for_entity(
            db, entity_id=str(asset_id), entity_type="asset",
            tags=tags, user_email=user_email, commit=False,
        )

    def _build_search_index_item(self, asset_db_obj: AssetDb, preloaded_domains=None, preloaded_tags=None) -> Optional[SearchIndexItem]:
        """Convert a single asset DB object to a SearchIndexItem. Returns None for retired assets."""
        return build_asset_search_item(
            asset_db_obj, self._tags_manager,
            preloaded_domains=preloaded_domains, preloaded_tags=preloaded_tags,
        )

    def refresh_search_entry(self, db: Session, asset_id: UUID) -> None:
        """Re-index one asset: its tags are edited on the shared store, not on the asset row."""
        db_asset = self._asset_repo.get_with_relationships(db, asset_id)
        if db_asset is not None:
            self._update_search_index(db_asset)

    def _update_search_index(self, asset_db_obj: AssetDb) -> None:
        """Upsert a single asset in the search index."""
        item = self._build_search_index_item(asset_db_obj)
        if item is not None:
            self._notify_index_upsert(item)
        else:
            # Retired assets have no item: drop any entry an earlier version indexed.
            self._notify_index_remove(f"asset::{asset_db_obj.id}")

    def upsert_search_index_for(self, db: Session, asset_ids: List[UUID]) -> None:
        """Upsert the given assets in the search index with one batch call.

        For writers that commit later (bulk import): call after the DB commit, so a
        rolled-back write never leaves index entries behind.
        """
        if not asset_ids:
            return
        assets = db.query(AssetDb).filter(AssetDb.id.in_(list(asset_ids))).all()
        if not assets:
            return
        ids = [str(a.id) for a in assets]
        domains_map = entity_domain_repo.get_domains_for_entities(
            db, entity_type="asset", entity_ids=ids
        )
        # Tags live on the shared store: one batch read, as for the domains
        tags_map = self._tags_manager.list_assigned_tags_for_entities(
            db, entity_ids=ids, entity_type="asset"
        )
        items = []
        for a in assets:
            item = self._build_search_index_item(
                a, preloaded_domains=domains_map.get(str(a.id), []),
                preloaded_tags=tags_map.get(str(a.id), []),
            )
            if item is not None:
                items.append(item)
            else:
                # Retired: drop an entry indexed while the asset was active.
                self._notify_index_remove(f"asset::{a.id}")
        self._notify_index_upsert_many(items)

    def get_search_index_items(self) -> List[SearchIndexItem]:
        """Index all active assets for unified search."""
        logger.info("AssetsManager: Fetching assets for search indexing...")
        items: List[SearchIndexItem] = []
        try:
            session_factory = get_session_factory()
            if not session_factory:
                logger.warning("Session factory not available; cannot index assets.")
                return []

            with session_factory() as db:
                from src.controller.lifecycle_service import lifecycle_service
                retired = lifecycle_service.category_filter(db, AssetDb, 'asset', ['retired'])
                all_assets = db.query(AssetDb).filter(~retired).all()
                # Batch-load domains once for the whole index build (avoids N+1).
                domains_map = entity_domain_repo.get_domains_for_entities(
                    db, entity_type="asset", entity_ids=[str(a.id) for a in all_assets]
                ) if all_assets else {}
                tags_map = self._tags_manager.list_assigned_tags_for_entities(
                    db, entity_ids=[str(a.id) for a in all_assets], entity_type="asset"
                ) if all_assets else {}
                for a in all_assets:
                    item = self._build_search_index_item(
                        a, preloaded_domains=domains_map.get(str(a.id), []),
                        preloaded_tags=tags_map.get(str(a.id), []),
                    )
                    if item is not None:
                        items.append(item)

                logger.info(f"Indexed {len(items)} assets for search.")
        except Exception as e:
            logger.error(f"Error indexing assets: {e}", exc_info=True)
        return items


    # ------------------------------------------------------------------
    # Infer schema from asset hierarchy
    # ------------------------------------------------------------------

    _TABLE_LIKE_TYPES = {*PHYSICAL_TABLE_ASSET_TYPES, "Dataset"}
    _CONTAINER_TYPES = {"Schema", "Catalog"}

    def infer_schema_from_asset(
        self, db: Session, asset_id: UUID, api_version: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Extract ODCS-compatible schema objects from an asset and its children.

        - Table/View/Dataset: returns one schema object with child Column assets as properties.
        - Schema: returns one schema object per child Table/View with their columns.
        - Catalog: returns schema objects for all Table/View descendants.

        Each returned dict has: name, physicalName, description, physicalType, properties.
        ``api_version`` is the target contract's ODCS version: below v3.1.0 the logical
        types are those that version lists (``timestamp`` -> ``date``, ``time`` -> ``string``).
        """
        return schemas_for_version(self._infer_schemas(db, asset_id), api_version)

    def _infer_schemas(self, db: Session, asset_id: UUID) -> List[Dict[str, Any]]:
        db_asset = self._asset_repo.get_with_relationships(db, asset_id)
        if not db_asset:
            raise NotFoundError(f"Asset '{asset_id}' not found")

        type_name = db_asset.asset_type.name if db_asset.asset_type else ""

        if type_name in self._TABLE_LIKE_TYPES:
            schema_obj = self._build_schema_object(db, db_asset)
            return [schema_obj] if schema_obj else []

        if type_name in self._CONTAINER_TYPES:
            return self._collect_schemas_from_container(db, db_asset, depth=2 if type_name == "Catalog" else 1)

        return []

    def _build_schema_object(self, db: Session, db_asset: AssetDb) -> Optional[Dict[str, Any]]:
        """Build a single ODCS schema object from a Table/View/Dataset asset."""
        columns = self._get_child_columns(db, db_asset)

        # Also check stored schema in properties
        if not columns and db_asset.properties and "schema" in db_asset.properties:
            stored = db_asset.properties["schema"]
            if isinstance(stored, dict) and "columns" in stored:
                columns = [
                    {
                        "name": c.get("name", ""),
                        "physicalType": c.get("data_type", ""),
                        "logicalType": column_logical_type(
                            c.get("logical_type"), c.get("data_type")
                        ),
                        "required": not c.get("nullable", True),
                        "description": c.get("description", ""),
                        "partitioned": c.get("is_partition_key", False),
                    }
                    for c in stored["columns"]
                ]

        return {
            "name": db_asset.name,
            "physicalName": db_asset.location or db_asset.name,
            "description": db_asset.description or "",
            "physicalType": (db_asset.asset_type.name if db_asset.asset_type else "table").lower(),
            "properties": columns,
        }

    def _get_child_columns(self, db: Session, db_asset: AssetDb) -> List[Dict[str, Any]]:
        """Get Column children of a table-like asset."""
        columns: List[Dict[str, Any]] = []
        if not db_asset.source_relationships:
            return columns

        for rel in db_asset.source_relationships:
            if rel.relationship_type != "hasColumn":
                continue
            child = self._asset_repo.get_with_relationships(db, rel.target_asset_id)
            if not child:
                continue
            props = child.properties or {}
            columns.append({
                "name": child.name,
                "physicalType": props.get("data_type", ""),
                "logicalType": column_logical_type(
                    props.get("logical_type"), props.get("data_type")
                ),
                "required": not props.get("nullable", True),
                "description": child.description or "",
                "partitioned": props.get("is_partition_key", False),
            })
        return columns

    def _collect_schemas_from_container(
        self, db: Session, db_asset: AssetDb, depth: int
    ) -> List[Dict[str, Any]]:
        """Recursively collect schema objects from container assets."""
        results: List[Dict[str, Any]] = []

        if not db_asset.source_relationships:
            return results

        for rel in db_asset.source_relationships:
            if rel.relationship_type not in self._HIERARCHICAL_RELS:
                continue
            child = self._asset_repo.get_with_relationships(db, rel.target_asset_id)
            if not child or not child.asset_type:
                continue
            child_type = child.asset_type.name
            if child_type in self._TABLE_LIKE_TYPES:
                schema_obj = self._build_schema_object(db, child)
                if schema_obj:
                    results.append(schema_obj)
            elif child_type in self._CONTAINER_TYPES and depth > 0:
                results.extend(self._collect_schemas_from_container(db, child, depth - 1))

        return results


# Singleton instance
assets_manager = AssetsManager()
