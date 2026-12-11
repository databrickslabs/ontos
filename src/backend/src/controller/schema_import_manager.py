"""
Schema Import Manager

Bridges external connectors with persisted Ontos assets.  Provides browse,
preview, and import operations.
"""

import threading
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from src.common.config import get_settings
from src.common.ontology_type_names import canonical_type_name
from src.common.logging import get_logger
from src.connectors.base import AssetConnector, ListAssetsOptions
from src.controller.connections_manager import ConnectionsManager
from src.controller.asset_description_history import SOURCE_UC_IMPORT, description_source
from src.controller.uc_description_baseline import make_baseline
from src.controller.assets_manager import AssetsManager
from src.controller.metric_view_consistency_manager import (
    STORE_KEY as METRIC_VIEW_PROPERTY, build_stored_metric_view, store_metric_view,
)
from src.db_models.assets import AssetDb
from src.db_models.connections import ConnectionDb
from src.models.assets import (
    DESCRIPTION_BASELINE_PROPERTY,
    METRIC_VIEW_ASSET_TYPE,
    METRIC_VIEW_DEFINITION_KEY,
    STORAGE_PROPERTIES_PROPERTY,
    AssetCreate,
    AssetRelationshipCreate,
    AssetStatus,
    UnifiedAssetType,
)
from src.models.schema_import import (
    BrowseNode,
    BrowseResponse,
    ImportDepth,
    ImportPreviewItem,
    ImportRequest,
    ImportResult,
    ImportResultItem,
)
from src.db_models.entity_relationships import EntityRelationshipDb
from src.controller.downstream_use_lineage import app_lineage_runner, refresh_downstream_use
from src.controller.downstream_use import (
    CONSUMER_ASSET_TYPES, READ_ASSET_TYPES, READS_PROPERTY, link_consumers_of, record_reads,
    resolve_imported_consumer,
)
from src.repositories.assets_repository import asset_repo, asset_type_repo
from src.repositories.connections_repository import connections_repo
from src.repositories.app_settings_repository import app_settings_repo

logger = get_logger(__name__)

# Persisted app_settings key (and bounds) for the per-path child fetch limit.
# The bounds mirror the connector contract (ListAssetsOptions: 1..10000).
# The default matches Settings.SCHEMA_IMPORT_CHILD_LIMIT and preserves the
# historic hardcoded value; the runtime source of truth is the persisted
# app_settings row (written by SettingsManager), read here per request.
_CHILD_LIMIT_SETTING_KEY = "SCHEMA_IMPORT_CHILD_LIMIT"
_CHILD_LIMIT_DEFAULT = 500
_CHILD_LIMIT_MIN = 1
_CHILD_LIMIT_MAX = 10000


# ---------------------------------------------------------------------------
# UnifiedAssetType  ->  (Ontos AssetType name, relationship from parent)
# ---------------------------------------------------------------------------

_TYPE_MAP: Dict[str, tuple] = {
    # Databricks / Unity Catalog — structural containers
    UnifiedAssetType.UC_CATALOG.value: ("Catalog", "hasCatalog"),
    UnifiedAssetType.UC_SCHEMA.value: ("Schema", "hasSchema"),
    # Databricks / Unity Catalog — leaf assets
    UnifiedAssetType.UC_TABLE.value: ("Table", "hasTable"),
    UnifiedAssetType.UC_VIEW.value: ("View", "hasView"),
    UnifiedAssetType.UC_MATERIALIZED_VIEW.value: ("View", "hasView"),
    UnifiedAssetType.UC_METRIC.value: (METRIC_VIEW_ASSET_TYPE, "hasView"),
    UnifiedAssetType.DATABRICKS_DASHBOARD.value: ("Dashboard", "hasPart"),
    UnifiedAssetType.DATABRICKS_GENIE_AGENT.value: ("Genie Agent", "hasPart"),
    UnifiedAssetType.UC_STREAMING_TABLE.value: ("Table", "hasTable"),
    UnifiedAssetType.UC_FUNCTION.value: ("System", "hasPart"),
    UnifiedAssetType.UC_MODEL.value: ("ML Model", "hasPart"),
    UnifiedAssetType.UC_VOLUME.value: ("System", "hasPart"),
    # BigQuery — structural containers
    UnifiedAssetType.BQ_PROJECT.value: ("Catalog", "hasCatalog"),
    UnifiedAssetType.BQ_DATASET.value: ("Schema", "hasSchema"),
    # BigQuery — leaf assets
    UnifiedAssetType.BQ_TABLE.value: ("Table", "hasTable"),
    UnifiedAssetType.BQ_VIEW.value: ("View", "hasView"),
    UnifiedAssetType.BQ_MATERIALIZED_VIEW.value: ("View", "hasView"),
    UnifiedAssetType.BQ_EXTERNAL_TABLE.value: ("Table", "hasTable"),
    UnifiedAssetType.BQ_ROUTINE.value: ("System", "hasPart"),
    UnifiedAssetType.BQ_MODEL.value: ("ML Model", "hasPart"),
    # Snowflake — structural containers
    UnifiedAssetType.SNOWFLAKE_DATABASE.value: ("Catalog", "hasCatalog"),
    UnifiedAssetType.SNOWFLAKE_SCHEMA.value: ("Schema", "hasSchema"),
    # Snowflake — leaf assets
    UnifiedAssetType.SNOWFLAKE_TABLE.value: ("Table", "hasTable"),
    UnifiedAssetType.SNOWFLAKE_VIEW.value: ("View", "hasView"),
    UnifiedAssetType.SNOWFLAKE_MATERIALIZED_VIEW.value: ("View", "hasView"),
    UnifiedAssetType.SNOWFLAKE_FUNCTION.value: ("System", "hasPart"),
    UnifiedAssetType.SNOWFLAKE_PROCEDURE.value: ("System", "hasPart"),
    # Kafka
    UnifiedAssetType.KAFKA_TOPIC.value: ("Dataset", "hasDataset"),
    UnifiedAssetType.KAFKA_SCHEMA.value: ("Dataset", "hasDataset"),
    # Power BI
    UnifiedAssetType.POWERBI_DATASET.value: ("Dataset", "hasDataset"),
    UnifiedAssetType.POWERBI_DASHBOARD.value: ("Dashboard", "hasPart"),
    UnifiedAssetType.POWERBI_REPORT.value: ("Dashboard", "hasPart"),
}

# Container node types used for recursive browsing (list_containers returns
# these types). They are now also importable via _TYPE_MAP above.
_CONTAINER_TYPES = {"catalog", "schema", "dataset", "database", "project"}

# Leaf asset types whose children (columns) come from schema_info, not from
# list_assets / list_containers.  Recursing further would re-list siblings.
_LEAF_ASSET_TYPES = {
    UnifiedAssetType.UC_TABLE.value,
    UnifiedAssetType.UC_VIEW.value,
    UnifiedAssetType.UC_MATERIALIZED_VIEW.value,
    UnifiedAssetType.UC_METRIC.value,
    UnifiedAssetType.UC_STREAMING_TABLE.value,
    UnifiedAssetType.BQ_TABLE.value,
    UnifiedAssetType.BQ_VIEW.value,
    UnifiedAssetType.BQ_MATERIALIZED_VIEW.value,
    UnifiedAssetType.BQ_EXTERNAL_TABLE.value,
    UnifiedAssetType.SNOWFLAKE_TABLE.value,
    UnifiedAssetType.SNOWFLAKE_VIEW.value,
    UnifiedAssetType.SNOWFLAKE_MATERIALIZED_VIEW.value,
    UnifiedAssetType.BQ_ROUTINE.value,
    UnifiedAssetType.BQ_MODEL.value,
    UnifiedAssetType.UC_FUNCTION.value,
    UnifiedAssetType.UC_MODEL.value,
    UnifiedAssetType.SNOWFLAKE_FUNCTION.value,
    UnifiedAssetType.SNOWFLAKE_PROCEDURE.value,
    UnifiedAssetType.DATABRICKS_DASHBOARD.value,
    UnifiedAssetType.DATABRICKS_GENIE_AGENT.value,
}


def _lineage_on_import() -> bool:
    """Whether imports read Downstream Use from lineage (DOWNSTREAM_USE_LINEAGE_ON_IMPORT)."""
    try:
        return get_settings().DOWNSTREAM_USE_LINEAGE_ON_IMPORT is True
    except Exception:
        return False


class SchemaImportManager:
    """Manages browsing remote systems and importing their structure as Ontos assets."""

    def __init__(
        self,
        connections_manager: ConnectionsManager,
        assets_manager: AssetsManager,
    ):
        self._connections = connections_manager
        self._assets = assets_manager

    def _child_limit(self, db: Session) -> int:
        """Resolve the per-path child fetch limit.

        Precedence: persisted General Setting (SCHEMA_IMPORT_CHILD_LIMIT) →
        module default (500, matching Settings.SCHEMA_IMPORT_CHILD_LIMIT). The
        value is clamped to the connector contract's 1..10000 range so a
        stale/invalid persisted value can never violate ListAssetsOptions.
        """
        raw = app_settings_repo.get_by_key(db, _CHILD_LIMIT_SETTING_KEY)
        if raw is None:
            limit = _CHILD_LIMIT_DEFAULT
        else:
            try:
                limit = int(raw)
            except (ValueError, TypeError):
                logger.warning(
                    f"Invalid {_CHILD_LIMIT_SETTING_KEY} value '{raw}'; falling back to {_CHILD_LIMIT_DEFAULT}"
                )
                limit = _CHILD_LIMIT_DEFAULT
        return max(_CHILD_LIMIT_MIN, min(_CHILD_LIMIT_MAX, limit))

    # ------------------------------------------------------------------
    # Browse
    # ------------------------------------------------------------------

    def browse(
        self,
        db: Session,
        connection_id: UUID,
        path: Optional[str] = None,
    ) -> BrowseResponse:
        """Browse the remote system hierarchy for a given connection."""
        connector = self._connections.get_connector_for_connection(connection_id)
        if connector is None:
            raise ValueError(f"Connection '{connection_id}' not found or connector unavailable")

        nodes: List[BrowseNode] = []
        browse_error = None
        browse_error_detail = None

        # Use list_containers for top-level / container navigation
        try:
            containers = connector.list_containers(parent_path=path)
        except Exception as exc:
            logger.warning(f"Connector error browsing {connection_id}: {exc}")
            browse_error = "Connection error"
            browse_error_detail = str(exc)
            containers = []

        # Sort containers alphabetically (case-insensitive) so the tree is
        # scannable regardless of the order the connector/API returns them.
        containers = sorted(containers, key=lambda c: (c.get("name") or "").lower())

        for c in containers:
            nodes.append(BrowseNode(
                name=c.get("name", ""),
                node_type=c.get("type", "unknown").lower(),
                path=c.get("path", ""),
                has_children=c.get("has_children", False),
                description=c.get("comment"),
                connector_type=connector.connector_type,
            ))

        # Also list leaf assets at this path
        child_limit = self._child_limit(db)
        truncated = False
        try:
            options = ListAssetsOptions(path=path or "", limit=child_limit)
            assets = connector.list_assets(options=options)
            # A full page back from the connector means there may be more leaf
            # assets than the configured limit — signal truncation to the UI.
            # Only when this level is a *leaf-asset* level, though: at container
            # levels (catalogs → schemas) list_containers already returned the
            # complete, unbounded set and this list_assets call just re-lists the
            # same containers (deduped below), so a full page here is not real
            # truncation. Guarding on `not containers` avoids that false positive.
            if not containers and len(assets) >= child_limit:
                truncated = True
            # Sort leaf assets alphabetically within their group; container
            # nodes stay first (above), columns keep metadata order (below).
            assets = sorted(assets, key=lambda a: (a.name or "").lower())
            container_paths = {n.path for n in nodes}
            for asset in assets:
                if asset.identifier in container_paths:
                    continue
                nodes.append(BrowseNode(
                    name=asset.name,
                    node_type=_display_type(asset.asset_type),
                    path=asset.identifier,
                    has_children=_has_children(asset.asset_type),
                    description=asset.description,
                    asset_type=asset.asset_type.value if asset.asset_type else None,
                    connector_type=connector.connector_type,
                ))
        except Exception as exc:
            logger.debug(f"list_assets at path '{path}' failed (OK for top-level): {exc}")

        # Enrich with column nodes when the current path identifies a leaf asset
        # whose metadata exposes a column schema. Columns are not "listable"
        # siblings — they live inside the asset's metadata. Failures here must
        # degrade silently to listing-only nodes (see PRD: Failure model).
        if path:
            try:
                metadata = connector.get_asset_metadata(path)
                schema_info = getattr(metadata, "schema_info", None) if metadata else None
                columns = getattr(schema_info, "columns", None) if schema_info else None
                if columns:
                    existing_paths = {n.path for n in nodes}
                    for col in columns:
                        col_path = f"{path}.{col.name}"
                        if col_path in existing_paths:
                            continue
                        nodes.append(BrowseNode(
                            name=col.name,
                            node_type="column",
                            path=col_path,
                            has_children=False,
                            description=getattr(col, "description", None),
                            connector_type=connector.connector_type,
                        ))
                        existing_paths.add(col_path)
            except Exception as exc:
                logger.debug(f"Column enrichment for path '{path}' failed: {exc}")

        return BrowseResponse(
            connection_id=connection_id,
            path=path,
            nodes=nodes,
            error=browse_error,
            error_detail=browse_error_detail,
            truncated=truncated,
            truncated_at=child_limit if truncated else None,
        )

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------

    def preview_import(
        self,
        db: Session,
        request: ImportRequest,
    ) -> List[ImportPreviewItem]:
        """Dry-run: compute what assets would be created or skipped."""
        connector = self._connections.get_connector_for_connection(request.connection_id)
        if connector is None:
            raise ValueError(f"Connection '{request.connection_id}' not found or connector unavailable")

        items: List[ImportPreviewItem] = []
        selected_set = set(request.selected_paths)
        expanded = self._expand_with_ancestors(request.selected_paths)

        # Prepend System preview item
        system_item = self._build_system_preview_item(db, request.connection_id, connector)
        if system_item:
            items.append(system_item)

        for path, parent_path, is_selected in expanded:
            self._collect_items(
                db=db,
                connector=connector,
                path=path,
                depth=request.depth if is_selected else ImportDepth.SELECTED_ONLY,
                items=items,
                parent_path=parent_path,
                current_depth=0,
                _is_ancestor=not is_selected,
            )

        return items

    # ------------------------------------------------------------------
    # Execute import
    # ------------------------------------------------------------------

    def execute_import(
        self,
        db: Session,
        request: ImportRequest,
        current_user_id: str,
        progress_callback: Optional[Callable[[int, int, "ImportResult"], None]] = None,
        cancel_event: Optional["threading.Event"] = None,
    ) -> ImportResult:
        """Import selected resources (and nested children) as Ontos assets.

        Args:
            progress_callback: optional ``(processed, total, result)`` hook invoked
                as assets are created, so an async caller can persist live progress.
            cancel_event: optional ``threading.Event``; when set, the creation loop
                stops early and the (partial) result is returned. The caller inspects
                the event to record a ``cancelled`` status.
        """
        connector = self._connections.get_connector_for_connection(request.connection_id)
        if connector is None:
            raise ValueError(f"Connection '{request.connection_id}' not found or connector unavailable")

        excluded = set(request.excluded_paths)
        path_mappings = request.path_mappings or {}

        # 0. Resolve System: use mapped asset if provided, otherwise auto-resolve
        system_path = f"__system__{request.connection_id}"
        if system_path in path_mappings:
            system_asset_id = path_mappings[system_path]
        elif system_path not in excluded:
            system_asset_id = self._resolve_system_asset(
                db, request.connection_id, connector, current_user_id,
            )
        else:
            system_asset_id = None

        # 1. Collect all items to import (ancestors first so parents exist)
        preview_items: List[ImportPreviewItem] = []
        expanded = self._expand_with_ancestors(request.selected_paths)
        for path, parent_path, is_selected in expanded:
            self._collect_items(
                db=db,
                connector=connector,
                path=path,
                depth=request.depth if is_selected else ImportDepth.SELECTED_ONLY,
                items=preview_items,
                parent_path=parent_path,
                current_depth=0,
            )

        result = ImportResult()
        result.system_asset_id = system_asset_id

        # path -> created asset UUID (used for relationship wiring)
        created_assets: Dict[str, UUID] = {}
        type_cache: Dict[str, Any] = {}
        metadata_cache: Dict[str, Any] = {}

        # 2. Create assets (parents before children — items are in BFS order)
        total_items = len(preview_items)
        processed = 0
        if progress_callback:
            progress_callback(0, total_items, result)

        for item in preview_items:
            # Cooperative cancellation: stop before starting the next item.
            if cancel_event is not None and cancel_event.is_set():
                logger.info("Import cancelled after %d/%d items", processed, total_items)
                break

            processed += 1
            if progress_callback:
                progress_callback(processed, total_items, result)

            # Skip items the user explicitly excluded
            if item.path in excluded:
                continue

            # Use mapped existing asset instead of creating
            if item.path in path_mappings:
                mapped_id = path_mappings[item.path]
                created_assets[item.path] = mapped_id
                result.skipped += 1
                result.items.append(ImportResultItem(
                    path=item.path,
                    name=item.name,
                    asset_type=item.asset_type,
                    action="skipped",
                    asset_id=mapped_id,
                    parent_path=item.parent_path,
                ))
                continue

            if not item.will_create:
                if item.asset_type == METRIC_VIEW_ASSET_TYPE and item.existing_asset_id:
                    # Unity Catalog reports a metric view here: convert a legacy View
                    # asset (no-op when it already is a Metric View). In a savepoint and
                    # without committing, so a failure drops only this conversion and the
                    # import goes on; the conversion is committed with the import.
                    try:
                        with db.begin_nested():
                            self._assets.retype_asset(
                                db, asset_id=item.existing_asset_id, from_type="View",
                                to_type=METRIC_VIEW_ASSET_TYPE, current_user_id=current_user_id,
                                commit=False,
                            )
                    except Exception:
                        logger.error("Failed to convert the View asset at %s to a Metric View",
                                     item.path, exc_info=True)
                        message = "The existing View asset could not be converted to a Metric View."
                        result.errors += 1
                        result.error_messages.append(f"{item.path}: {message}")
                        result.items.append(ImportResultItem(
                            path=item.path,
                            name=item.name,
                            asset_type=item.asset_type,
                            action="error",
                            asset_id=item.existing_asset_id,
                            error=message,
                            parent_path=item.parent_path,
                        ))
                        # Still a View: no relationships are wired to it as a Metric View
                        continue
                    self._refresh_metric_view(db, connector, item)
                elif item.asset_type in CONSUMER_ASSET_TYPES and item.existing_asset_id:
                    self._refresh_consumer(db, connector, item)
                result.skipped += 1
                result.items.append(ImportResultItem(
                    path=item.path,
                    name=item.name,
                    asset_type=item.asset_type,
                    action="skipped",
                    asset_id=item.existing_asset_id,
                    parent_path=item.parent_path,
                ))
                if item.existing_asset_id:
                    created_assets[item.path] = item.existing_asset_id
                continue

            try:
                asset_read = self._create_asset_from_item(
                    db=db,
                    connector=connector,
                    item=item,
                    current_user_id=current_user_id,
                    _type_cache=type_cache,
                    _metadata_cache=metadata_cache,
                )
                created_assets[item.path] = asset_read.id
                result.created += 1
                result.items.append(ImportResultItem(
                    path=item.path,
                    name=item.name,
                    asset_type=item.asset_type,
                    action="created",
                    asset_id=asset_read.id,
                    parent_path=item.parent_path,
                ))
            except Exception as exc:
                logger.error(f"Failed to create asset for '{item.path}': {exc}", exc_info=True)
                result.errors += 1
                result.error_messages.append(f"{item.path}: {exc}")
                result.items.append(ImportResultItem(
                    path=item.path,
                    name=item.name,
                    asset_type=item.asset_type,
                    action="error",
                    error=str(exc),
                    parent_path=item.parent_path,
                ))

        # 3. Wire relationships (both asset_relationships and entity_relationships)
        # Build a lookup from path -> (asset_type_name, asset_id) for entity relationships
        path_to_type: Dict[str, str] = {}
        for item in preview_items:
            if item.path in created_assets:
                path_to_type[item.path] = item.asset_type

        for item in preview_items:
            if item.parent_path and item.parent_path in created_assets and item.path in created_assets:
                rel_type = self._relationship_type_for(item.asset_type)
                source_id = created_assets[item.parent_path]
                target_id = created_assets[item.path]
                try:
                    self._assets.add_relationship(
                        db,
                        rel_in=AssetRelationshipCreate(
                            source_asset_id=source_id,
                            target_asset_id=target_id,
                            relationship_type=rel_type,
                        ),
                        current_user_id=current_user_id,
                    )
                except Exception as exc:
                    logger.debug(f"Relationship {item.parent_path} -> {item.path}: {exc}")

                # Also write to entity_relationships so the detail page shows them
                source_type = path_to_type.get(item.parent_path, "Asset")
                target_type = path_to_type.get(item.path, "Asset")
                try:
                    existing = db.query(EntityRelationshipDb).filter(
                        EntityRelationshipDb.source_type == canonical_type_name(source_type),
                        EntityRelationshipDb.source_id == str(source_id),
                        EntityRelationshipDb.target_type == canonical_type_name(target_type),
                        EntityRelationshipDb.target_id == str(target_id),
                        EntityRelationshipDb.relationship_type == rel_type,
                    ).first()
                    if not existing:
                        db.add(EntityRelationshipDb(
                            source_type=source_type,
                            source_id=str(source_id),
                            target_type=target_type,
                            target_id=str(target_id),
                            relationship_type=rel_type,
                            created_by=current_user_id,
                        ))
                        db.flush()
                except Exception as exc:
                    logger.debug(f"Entity relationship {item.parent_path} -> {item.path}: {exc}")

        # 4. Wire System -> top-level Catalog/Schema assets
        if system_asset_id:
            for item in preview_items:
                if item.parent_path is None and item.path in created_assets:
                    rel_type = self._relationship_type_for(item.asset_type)
                    target_id = created_assets[item.path]
                    try:
                        self._assets.add_relationship(
                            db,
                            rel_in=AssetRelationshipCreate(
                                source_asset_id=system_asset_id,
                                target_asset_id=target_id,
                                relationship_type=rel_type,
                            ),
                            current_user_id=current_user_id,
                        )
                    except Exception as exc:
                        logger.debug(f"System -> {item.path} relationship: {exc}")

                    try:
                        existing = db.query(EntityRelationshipDb).filter(
                            EntityRelationshipDb.source_type == "System",
                            EntityRelationshipDb.source_id == str(system_asset_id),
                            EntityRelationshipDb.target_type == canonical_type_name(item.asset_type),
                            EntityRelationshipDb.target_id == str(target_id),
                            EntityRelationshipDb.relationship_type == rel_type,
                        ).first()
                        if not existing:
                            db.add(EntityRelationshipDb(
                                source_type="System",
                                source_id=str(system_asset_id),
                                target_type=item.asset_type,
                                target_id=str(target_id),
                                relationship_type=rel_type,
                                created_by=current_user_id,
                            ))
                            db.flush()
                    except Exception as exc:
                        logger.debug(f"Entity relationship System -> {item.path}: {exc}")

        # 5. Link the consumers already in Ontos that read the imported tables and views
        self._link_downstream_use(db, result, current_user_id)

        return result

    @staticmethod
    def _link_downstream_use(db: Session, result: "ImportResult", current_user_id: str) -> None:
        """Downstream Use (``downstream_use``) for what was just imported: dashboards and
        Genie Agents are linked to the tables they read, and imported tables to the
        consumers already in Ontos that read them. In a savepoint: never fails the import.
        """
        ids = [
            item.asset_id for item in result.items
            if item.asset_id and item.asset_type in READ_ASSET_TYPES
        ]
        consumer_ids = [
            item.asset_id for item in result.items
            if item.asset_id and item.asset_type in CONSUMER_ASSET_TYPES
        ]
        if not ids and not consumer_ids:
            return
        try:
            with db.begin_nested():
                linked = 0
                for consumer in db.query(AssetDb).filter(AssetDb.id.in_(consumer_ids)).all():
                    # A dashboard or Genie Agent: linked to the tables it reads, and
                    # to the ones lineage had named it for
                    reads = (consumer.properties or {}).get(READS_PROPERTY) or []
                    linked += record_reads(db, consumer, reads, current_user_id)
                    linked += resolve_imported_consumer(db, consumer, current_user_id)
                if ids:
                    assets = db.query(AssetDb).filter(AssetDb.id.in_(ids)).all()
                    linked += link_consumers_of(db, assets, current_user_id)
                    if _lineage_on_import():
                        lineage = refresh_downstream_use(
                            db, app_lineage_runner(), assets, current_user_id)
                        linked += lineage[0] if lineage else 0
            if linked:
                logger.info("Linked %d Downstream Use(s) to imported assets", linked)
        except Exception:
            logger.warning("Could not link the Downstream Uses of imported assets", exc_info=True)

    def _refresh_metric_view(
        self, db: Session, connector: AssetConnector, item: ImportPreviewItem,
    ) -> None:
        """Store the current spec and fingerprints on a re-imported Metric View (#1263).

        In a savepoint: a failure is logged and leaves the stored ones as they were.
        """
        try:
            meta = connector.get_asset_metadata(item.path)
            spec = (meta.properties or {}).get(METRIC_VIEW_PROPERTY) if meta else None
            definition = (meta.properties or {}).get(METRIC_VIEW_DEFINITION_KEY) if meta else None
            asset = asset_repo.get(db, id=item.existing_asset_id)
            if spec and asset is not None:
                with db.begin_nested():
                    store_metric_view(db, asset, spec, definition)
        except Exception:
            logger.warning("Could not refresh the metric view fingerprints of %s",
                           item.path, exc_info=True)

    def _refresh_consumer(
        self, db: Session, connector: AssetConnector, item: ImportPreviewItem,
    ) -> None:
        """Store what a re-imported dashboard or Genie Agent reads now (and its
        platform_ref and URL), so the import links it to tables it started reading.

        In a savepoint: a failure is logged and leaves the stored ones as they were.
        """
        try:
            meta = connector.get_asset_metadata(item.path)
            asset = asset_repo.get(db, id=item.existing_asset_id)
            if meta is None or asset is None:
                return
            with db.begin_nested():
                # A new dict, so SQLAlchemy sees the JSON column change
                asset.properties = {**(asset.properties or {}), **(meta.properties or {})}
                db.flush()
        except Exception:
            logger.warning("Could not refresh what %s reads", item.path, exc_info=True)

    # ------------------------------------------------------------------
    # Ancestor expansion
    # ------------------------------------------------------------------

    @staticmethod
    def _expand_with_ancestors(
        selected_paths: List[str],
    ) -> List[tuple]:
        """Expand selected paths to include ancestor paths (catalog, schema).

        Returns a list of ``(path, parent_path, is_selected)`` tuples ordered
        so that ancestors are processed before their descendants.  Duplicates
        are removed so each path appears at most once.  ``is_selected`` is
        *True* only for paths that were in the original *selected_paths* list;
        auto-added ancestors are marked *False*.

        Example:
          Input:  ["cat.sch.table1", "cat.sch.table2"]
          Output: [("cat", None, False),
                   ("cat.sch", "cat", False),
                   ("cat.sch.table1", "cat.sch", True),
                   ("cat.sch.table2", "cat.sch", True)]
        """
        seen: set = set()
        selected_set: set = set(selected_paths)
        result: List[tuple] = []

        for selected in selected_paths:
            parts = selected.split(".")
            for i in range(1, len(parts) + 1):
                path = ".".join(parts[:i])
                if path in seen:
                    continue
                seen.add(path)
                parent = ".".join(parts[: i - 1]) if i > 1 else None
                result.append((path, parent, path in selected_set))

        return result

    # ------------------------------------------------------------------
    # System asset resolution
    # ------------------------------------------------------------------

    def _resolve_system_asset(
        self,
        db: Session,
        connection_id: UUID,
        connector: AssetConnector,
        current_user_id: str,
    ) -> Optional[UUID]:
        """Return the System asset id for a connection, creating one if needed."""
        conn_db = connections_repo.get(db, connection_id)
        if conn_db is None:
            return None

        if conn_db.system_asset_id:
            existing = asset_repo.get(db, conn_db.system_asset_id)
            if existing:
                return existing.id

        system_type_db = asset_type_repo.get_by_name(db, name="System")
        if not system_type_db:
            logger.warning("Ontos asset type 'System' not found — skipping System creation")
            return None

        # Check if a System asset already exists for this platform + connection name
        existing = asset_repo.get_by_identity(
            db,
            name=conn_db.name,
            asset_type_id=system_type_db.id,
            platform=connector.connector_type,
            location=connector.connector_type,
        )
        if existing:
            conn_db.system_asset_id = existing.id
            db.flush()
            return existing.id

        system_asset = self._assets.create_asset(
            db,
            asset_in=AssetCreate(
                name=conn_db.name,
                description=f"Auto-created system for connection '{conn_db.name}'",
                asset_type_id=system_type_db.id,
                platform=connector.connector_type,
                location=connector.connector_type,
                properties={"connector_type": connector.connector_type},
                status=AssetStatus.ACTIVE,
            ),
            current_user_id=current_user_id,
        )
        conn_db.system_asset_id = system_asset.id
        db.flush()
        logger.info(f"Created System asset '{conn_db.name}' (id={system_asset.id}) for connection {connection_id}")
        return system_asset.id

    def _build_system_preview_item(
        self,
        db: Session,
        connection_id: UUID,
        connector: AssetConnector,
    ) -> Optional[ImportPreviewItem]:
        """Build a read-only preview item for the System asset (no creation)."""
        conn_db = connections_repo.get(db, connection_id)
        if conn_db is None:
            return None

        system_type_db = asset_type_repo.get_by_name(db, name="System")
        if not system_type_db:
            return None

        # Check if already linked or exists by identity
        existing_id: Optional[UUID] = None
        if conn_db.system_asset_id:
            existing = asset_repo.get(db, conn_db.system_asset_id)
            if existing:
                existing_id = existing.id
        if not existing_id:
            existing = asset_repo.get_by_identity(
                db,
                name=conn_db.name,
                asset_type_id=system_type_db.id,
                platform=connector.connector_type,
                location=connector.connector_type,
            )
            if existing:
                existing_id = existing.id

        system_path = f"__system__{connection_id}"
        return ImportPreviewItem(
            path=system_path,
            name=conn_db.name,
            asset_type="System",
            will_create=existing_id is None,
            existing_asset_id=existing_id,
            parent_path=None,
            is_ancestor=True,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _collect_items(
        self,
        db: Session,
        connector: AssetConnector,
        path: str,
        depth: ImportDepth,
        items: List[ImportPreviewItem],
        parent_path: Optional[str],
        current_depth: int,
        _type_cache: Optional[Dict[str, Any]] = None,
        _is_ancestor: bool = False,
    ) -> None:
        """Recursively collect ImportPreviewItem entries for a given path."""
        seen_paths = {i.path for i in items}

        if _type_cache is None:
            _type_cache = {}

        def _get_asset_type_db(type_name: str):
            if type_name not in _type_cache:
                _type_cache[type_name] = asset_type_repo.get_by_name(db, name=type_name)
            return _type_cache[type_name]

        metadata = None
        try:
            metadata = connector.get_asset_metadata(path)
        except Exception:
            pass

        is_leaf = False

        platform = connector.connector_type

        if metadata and metadata.asset_type:
            is_leaf = metadata.asset_type.value in _LEAF_ASSET_TYPES
            mapped = _TYPE_MAP.get(metadata.asset_type.value)
            if mapped and path not in seen_paths:
                ontos_type_name = mapped[0]
                at_db = _get_asset_type_db(ontos_type_name)
                existing = None
                if at_db:
                    existing = asset_repo.get_by_identity(
                        db, name=metadata.name, asset_type_id=at_db.id,
                        platform=platform, location=path,
                    )
                if existing is None and ontos_type_name == METRIC_VIEW_ASSET_TYPE:
                    # A metric view imported as a View before the Metric View type
                    # existed is reused, and execute_import converts it. Without the
                    # seeded Metric View type it stays (or is imported as) a View.
                    view_db = _get_asset_type_db("View")
                    legacy = view_db and asset_repo.get_by_identity(
                        db, name=metadata.name, asset_type_id=view_db.id,
                        platform=platform, location=path,
                    )
                    existing = legacy or None
                    if not at_db:
                        ontos_type_name = "View"

                items.append(ImportPreviewItem(
                    path=path,
                    name=metadata.name,
                    asset_type=ontos_type_name,
                    will_create=existing is None,
                    existing_asset_id=existing.id if existing else None,
                    parent_path=parent_path,
                    is_ancestor=_is_ancestor,
                ))
                seen_paths.add(path)

                if metadata.schema_info and depth != ImportDepth.SELECTED_ONLY:
                    col_type_db = _get_asset_type_db("Column")
                    for col in metadata.schema_info.columns:
                        col_path = f"{path}.{col.name}"
                        if col_path in seen_paths:
                            continue
                        col_existing = None
                        if col_type_db:
                            col_existing = asset_repo.get_by_identity(
                                db, name=col.name, asset_type_id=col_type_db.id,
                                platform=platform, location=col_path,
                            )
                        items.append(ImportPreviewItem(
                            path=col_path,
                            name=col.name,
                            asset_type="Column",
                            will_create=col_existing is None,
                            existing_asset_id=col_existing.id if col_existing else None,
                            parent_path=path,
                        ))
                        seen_paths.add(col_path)

        # Leaf assets (tables, views, routines, models) have no structural
        # children beyond columns (already extracted from schema_info above).
        # Recursing via list_assets/list_containers would re-list all siblings
        # in the parent container, causing an explosion of redundant API calls.
        if is_leaf:
            return

        should_recurse = (
            (depth == ImportDepth.ONE_LEVEL and current_depth == 0)
            or depth == ImportDepth.FULL_RECURSIVE
        )

        if should_recurse:
            try:
                options = ListAssetsOptions(path=path, limit=self._child_limit(db))
                children = connector.list_assets(options=options)
                for child in children:
                    if child.identifier in seen_paths or child.identifier == path:
                        continue
                    child_mapped = _TYPE_MAP.get(child.asset_type.value) if child.asset_type else None
                    if child_mapped:
                        self._collect_items(
                            db=db,
                            connector=connector,
                            path=child.identifier,
                            depth=depth,
                            items=items,
                            parent_path=path,
                            current_depth=current_depth + 1,
                            _type_cache=_type_cache,
                        )
            except Exception as exc:
                logger.debug(f"Cannot list children at '{path}': {exc}")

            try:
                containers = connector.list_containers(parent_path=path)
                for c in containers:
                    c_path = c.get("path", "")
                    if c_path in seen_paths or c_path == path:
                        continue
                    c_type = c.get("type", "").lower()
                    if c_type in _CONTAINER_TYPES:
                        self._collect_items(
                            db=db,
                            connector=connector,
                            path=c_path,
                            depth=depth,
                            items=items,
                            parent_path=path,
                            current_depth=current_depth + 1,
                            _type_cache=_type_cache,
                        )
            except Exception as exc:
                logger.debug(f"Cannot list containers at '{path}': {exc}")

    def _create_asset_from_item(
        self,
        db: Session,
        connector: AssetConnector,
        item: ImportPreviewItem,
        current_user_id: str,
        _type_cache: Optional[Dict[str, Any]] = None,
        _metadata_cache: Optional[Dict[str, Any]] = None,
    ):
        """Create a single Ontos asset from a preview item."""
        if _type_cache is not None and item.asset_type in _type_cache:
            asset_type_db = _type_cache[item.asset_type]
        else:
            asset_type_db = asset_type_repo.get_by_name(db, name=item.asset_type)
            if _type_cache is not None:
                _type_cache[item.asset_type] = asset_type_db
        if not asset_type_db:
            raise ValueError(f"Ontos asset type '{item.asset_type}' not found in database")

        properties: Dict[str, Any] = {}
        description = None
        uc_comment_read = False  # the description is what Unity Catalog held just now

        if item.asset_type == "Column":
            parent_path = item.parent_path or ".".join(item.path.split(".")[:-1])
            col_info = self._find_column_in_cache(
                _metadata_cache, parent_path, item.name, connector,
            )
            if col_info:
                description = col_info.description
                uc_comment_read = True
                properties = {
                    "data_type": col_info.data_type,
                    "logical_type": col_info.logical_type,
                    "nullable": col_info.nullable,
                    "is_primary_key": col_info.is_primary_key,
                    "is_partition_key": col_info.is_partition_key,
                    "source_path": item.path,
                }
                if col_info.tags:
                    properties["source_tags"] = col_info.tags
                properties.update(self._metric_view_field_properties(
                    (_metadata_cache or {}).get(parent_path), item.name))
            else:
                properties = {"source_path": item.path}
        else:
            try:
                meta = connector.get_asset_metadata(item.path)
                if meta:
                    if _metadata_cache is not None:
                        _metadata_cache[item.path] = meta
                    description = meta.description
                    uc_comment_read = True
                    if meta.schema_info:
                        properties["schema"] = {
                            "column_count": meta.schema_info.column_count,
                            "columns": [
                                {
                                    "name": c.name,
                                    "data_type": c.data_type,
                                    "logical_type": c.logical_type,
                                    "nullable": c.nullable,
                                    "description": c.description,
                                    "is_partition_key": c.is_partition_key,
                                }
                                for c in (meta.schema_info.columns or [])
                            ],
                        }
                    if meta.statistics:
                        properties["statistics"] = meta.statistics.model_dump(exclude_none=True)
                    if meta.ownership:
                        properties["ownership"] = meta.ownership.model_dump(exclude_none=True)
                    if meta.tags:
                        properties["source_tags"] = meta.tags
                    properties["source_path"] = item.path
                    properties["connector_type"] = connector.connector_type
                    if item.asset_type in CONSUMER_ASSET_TYPES:
                        # What a dashboard or Genie Agent is and reads (platform_ref,
                        # reads, URL): linked as Downstream Use after the import
                        properties.update(meta.properties or {})
                    storage = {} if item.asset_type in CONSUMER_ASSET_TYPES else {
                        k: v for k, v in (meta.properties or {}).items()
                        if k not in (METRIC_VIEW_PROPERTY, METRIC_VIEW_DEFINITION_KEY)
                        and not k.startswith("tag_")
                    }
                    if storage:
                        # The platform's own settings of the object (e.g. Delta
                        # table properties), apart from its business metadata
                        properties[STORAGE_PROPERTIES_PROPERTY] = storage
                    if item.asset_type == METRIC_VIEW_ASSET_TYPE:
                        # The parsed spec and its measure fingerprints (#1263)
                        stored = build_stored_metric_view(
                            (meta.properties or {}).get(METRIC_VIEW_PROPERTY),
                            (meta.properties or {}).get(METRIC_VIEW_DEFINITION_KEY))
                        if stored:
                            properties[METRIC_VIEW_PROPERTY] = stored
            except Exception as exc:
                logger.debug(f"Could not fetch metadata for '{item.path}': {exc}")

        if (uc_comment_read and connector.connector_type == "databricks"
                and item.asset_type in ("Table", "View", "Column")):
            # What Unity Catalog holds now, to tell a later change there (drift)
            properties = {**properties, DESCRIPTION_BASELINE_PROPERTY: make_baseline(description)}

        asset_in = AssetCreate(
            name=item.name,
            description=description,
            asset_type_id=asset_type_db.id,
            platform=connector.connector_type,
            location=item.path,
            properties=properties or None,
            status=AssetStatus.ACTIVE,
        )

        with description_source(SOURCE_UC_IMPORT):
            return self._assets.create_asset(
                db, asset_in=asset_in, current_user_id=current_user_id)

    @staticmethod
    def _metric_view_field_properties(parent_meta, column_name: str) -> Dict[str, Any]:
        """A metric view column's role and expression in its view's definition.

        ``{metric_role: 'measure' | 'dimension', expression}`` when the parent is a
        metric view defining ``column_name``; empty otherwise.
        """
        spec = (getattr(parent_meta, "properties", None) or {}).get(METRIC_VIEW_PROPERTY)
        if not isinstance(spec, dict):
            return {}
        for role, key in (("measure", "measures"), ("dimension", "dimensions")):
            for field in spec.get(key) or []:
                if isinstance(field, dict) and field.get("name") == column_name:
                    return {"metric_role": role, "expression": field.get("expr")}
        return {}

    @staticmethod
    def _find_column_in_cache(
        metadata_cache: Optional[Dict[str, Any]],
        parent_path: str,
        column_name: str,
        connector: AssetConnector,
    ):
        """Look up a ColumnInfo from the cached parent metadata, fetching if needed."""
        if metadata_cache is None:
            metadata_cache = {}
        meta = metadata_cache.get(parent_path)
        if meta is None:
            try:
                meta = connector.get_asset_metadata(parent_path)
                metadata_cache[parent_path] = meta
            except Exception:
                return None
        if meta and meta.schema_info and meta.schema_info.columns:
            for col in meta.schema_info.columns:
                if col.name == column_name:
                    return col
        return None

    @staticmethod
    def _relationship_type_for(asset_type_name: str) -> str:
        """Return the ontology relationship type for a given Ontos asset type."""
        mapping = {
            "Catalog": "hasCatalog",
            "Schema": "hasSchema",
            "Table": "hasTable",
            "View": "hasView",
            METRIC_VIEW_ASSET_TYPE: "hasView",
            "Column": "hasColumn",
            "Dataset": "hasDataset",
            "ML Model": "hasPart",
            "Dashboard": "hasPart",
            "System": "hasPart",
        }
        return mapping.get(asset_type_name, "hasPart")


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------

# Per-asset-type display labels for the browse tree (drives the
# `node_type` field on BrowseNode and the icon picked by the frontend).
#
# Distinct from `_TYPE_MAP` on purpose: `_TYPE_MAP` collapses source-system
# concepts to a smaller Ontos asset-type vocabulary used at *import* time
# (e.g. UC_FUNCTION/UC_VOLUME -> "System"), but at *browse* time we want
# to preserve the source label so users can tell a function from a volume.
_DISPLAY_TYPE_MAP: Dict[str, str] = {
    # Databricks / Unity Catalog
    UnifiedAssetType.UC_CATALOG.value: "catalog",
    UnifiedAssetType.UC_SCHEMA.value: "schema",
    UnifiedAssetType.DATABRICKS_DASHBOARD.value: "dashboard",
    UnifiedAssetType.DATABRICKS_GENIE_AGENT.value: "genie_agent",
    UnifiedAssetType.UC_TABLE.value: "table",
    UnifiedAssetType.UC_VIEW.value: "view",
    UnifiedAssetType.UC_MATERIALIZED_VIEW.value: "view",
    UnifiedAssetType.UC_METRIC.value: "metric",
    UnifiedAssetType.UC_STREAMING_TABLE.value: "table",
    UnifiedAssetType.UC_FUNCTION.value: "function",
    UnifiedAssetType.UC_MODEL.value: "model",
    UnifiedAssetType.UC_VOLUME.value: "volume",
    # BigQuery
    UnifiedAssetType.BQ_PROJECT.value: "project",
    UnifiedAssetType.BQ_DATASET.value: "dataset",
    UnifiedAssetType.BQ_TABLE.value: "table",
    UnifiedAssetType.BQ_VIEW.value: "view",
    UnifiedAssetType.BQ_MATERIALIZED_VIEW.value: "view",
    UnifiedAssetType.BQ_EXTERNAL_TABLE.value: "table",
    UnifiedAssetType.BQ_ROUTINE.value: "routine",
    UnifiedAssetType.BQ_MODEL.value: "model",
    # Snowflake
    UnifiedAssetType.SNOWFLAKE_DATABASE.value: "database",
    UnifiedAssetType.SNOWFLAKE_SCHEMA.value: "schema",
    UnifiedAssetType.SNOWFLAKE_TABLE.value: "table",
    UnifiedAssetType.SNOWFLAKE_VIEW.value: "view",
    UnifiedAssetType.SNOWFLAKE_MATERIALIZED_VIEW.value: "view",
    UnifiedAssetType.SNOWFLAKE_FUNCTION.value: "function",
    UnifiedAssetType.SNOWFLAKE_PROCEDURE.value: "procedure",
}


def _display_type(asset_type: Optional[UnifiedAssetType]) -> str:
    """Human-friendly type label for browse nodes.

    Drives the `node_type` field returned to the UI, which selects the
    Lucide icon and the small label printed next to each node name.
    """
    if asset_type is None:
        return "unknown"
    label = _DISPLAY_TYPE_MAP.get(asset_type.value)
    if label:
        return label
    # Last-resort fallback for newly-added asset types: take the trailing
    # segment of the enum value (e.g. "powerbi_dashboard" -> "dashboard").
    return asset_type.value.split("_")[-1].lower()


def _has_children(asset_type: Optional[UnifiedAssetType]) -> bool:
    """Whether an asset type may have child nodes (e.g., columns).

    Used to set ``BrowseNode.has_children`` so the UI renders an expand
    chevron. The set must include every leaf type whose
    ``get_asset_metadata().schema_info`` is populated by the connector,
    otherwise the user has no way to drill into its columns/parameters.

    Excluded by design: models, volumes, datasets — they have no
    column-level schema, so an expand chevron would yield an empty list.
    """
    if asset_type is None:
        return False
    return asset_type.value in {
        # Containers
        UnifiedAssetType.UC_CATALOG.value,
        UnifiedAssetType.UC_SCHEMA.value,
        UnifiedAssetType.BQ_PROJECT.value,
        UnifiedAssetType.BQ_DATASET.value,
        UnifiedAssetType.SNOWFLAKE_DATABASE.value,
        UnifiedAssetType.SNOWFLAKE_SCHEMA.value,
        # UC leaves with column-bearing metadata
        UnifiedAssetType.UC_TABLE.value,
        UnifiedAssetType.UC_VIEW.value,
        UnifiedAssetType.UC_MATERIALIZED_VIEW.value,
        UnifiedAssetType.UC_METRIC.value,
        UnifiedAssetType.UC_STREAMING_TABLE.value,
        UnifiedAssetType.UC_FUNCTION.value,
        # BigQuery leaves with column-bearing metadata
        UnifiedAssetType.BQ_TABLE.value,
        UnifiedAssetType.BQ_VIEW.value,
        UnifiedAssetType.BQ_MATERIALIZED_VIEW.value,
        UnifiedAssetType.BQ_EXTERNAL_TABLE.value,
        UnifiedAssetType.BQ_ROUTINE.value,
        # Snowflake leaves with column-bearing metadata
        UnifiedAssetType.SNOWFLAKE_TABLE.value,
        UnifiedAssetType.SNOWFLAKE_VIEW.value,
        UnifiedAssetType.SNOWFLAKE_MATERIALIZED_VIEW.value,
        UnifiedAssetType.SNOWFLAKE_FUNCTION.value,
        UnifiedAssetType.SNOWFLAKE_PROCEDURE.value,
    }
