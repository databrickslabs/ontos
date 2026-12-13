"""A Unity Catalog metric view behind an Ontos asset: its definition and concept links."""
from typing import Optional
from uuid import UUID

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import BadRequest, NotFound, PermissionDenied, Unauthenticated
from databricks.sdk.service.catalog import TableType
from sqlalchemy.orm import Session

# One UserTokenRequiredError for the app; re-exported for this module's importers
from src.common.api_errors import CodedValueError, UserTokenRequiredError  # noqa: F401
from src.common.logging import get_logger
from src.common.metric_views import metric_view_entity_id, parse_metric_view_definition
from src.controller.metric_view_baselines_manager import MetricViewBaselinesManager
from src.controller.metric_view_consistency_manager import store_metric_view
from src.controller.metric_view_refresh import read_refresh_state
from src.controller.semantic_links_manager import SemanticLinksManager
from src.models.assets import METRIC_VIEW_ASSET_TYPE, metric_view_snapshot
from src.models.metric_views import MetricViewLinks, MetricViewRead
from src.repositories.assets_repository import asset_repo

logger = get_logger(__name__)


class MetricViewNotFoundError(CodedValueError):
    """The asset is not a Unity Catalog metric view the app can read."""

    code = 'metric_view_not_found'


class UserClientUnavailableError(CodedValueError):
    """The user's workspace client could not be built from their token."""

    code = 'user_client_unavailable'


def _uc_fqn(location: Optional[str]) -> Optional[str]:
    """``catalog.schema.name`` from an asset's location, or None when it isn't one."""
    parts = (location or '').strip().split('.')
    if len(parts) != 3 or not all(p.strip() for p in parts):
        return None
    return '.'.join(p.strip() for p in parts)


class MetricViewsManager:
    def __init__(self, db: Session, links_manager: SemanticLinksManager):
        self._db = db
        self._links = links_manager

    def get_snapshot(self, asset_id: UUID, include_links: bool = True) -> MetricViewRead:
        """The metric view stored on an asset (its snapshot), without reading Unity Catalog.

        Writes nothing: the drift state is the one the last check recorded, and
        the refresh state (read from Unity Catalog) is left out. Anyone who can
        read the asset may read it (docs/decisions/asset-detail-renders-from-snapshot.md).

        Raises ``MetricViewNotFoundError`` when the asset doesn't exist or holds no
        metric view definition (not imported as a Metric View yet, or never read).
        """
        asset = asset_repo.get(self._db, id=asset_id)
        snapshot = metric_view_snapshot(asset.properties) if asset is not None else None
        fqn = _uc_fqn(asset.location) if asset is not None else None
        if snapshot is None or fqn is None:
            raise MetricViewNotFoundError(
                'This asset holds no metric view definition.', assetId=str(asset_id)
            )
        baseline, drift = MetricViewBaselinesManager(self._db).last_result(fqn)
        return MetricViewRead(
            definition=snapshot.definition or '',
            metric_view=snapshot.spec,
            links=(
                self._links.list_for_metric_view(fqn, snapshot.spec) if include_links
                else MetricViewLinks(view_entity_id=metric_view_entity_id(fqn))
            ),
            baseline=baseline,
            drift=drift,
            synced_at=snapshot.synced_at,
        )

    def get_for_asset(
        self, asset_id: UUID, ws_client: Optional[WorkspaceClient],
        user_email: Optional[str] = None,
        include_links: bool = True,
    ) -> MetricViewRead:
        """The metric view an asset points at (its ``location`` is the view's FQN),
        read live from Unity Catalog: the explicit check
        (``POST /api/assets/{id}/metric-view/check``), not a page view.

        The spec and YAML read are stored on a Metric View asset with its measure
        fingerprints (``metric_view_consistency_manager.store_metric_view``), which
        refreshes the snapshot ``get_snapshot`` returns.

        ``ws_client`` is the requesting user's client, so Unity Catalog decides
        whether they may read the definition. The definition read is checked
        for drift against the view's baseline (``MetricViewBaselinesManager``);
        ``user_email`` is recorded on a baseline this read creates.
        ``include_links=False`` leaves the concept links out (an empty
        ``MetricViewLinks``), for a caller without ``semantic-models``. A
        materialized view's refresh state is read with the same client.

        Raises ``MetricViewNotFoundError`` when the asset doesn't exist, isn't a
        Databricks asset with a ``catalog.schema.name`` location, or Unity
        Catalog doesn't return a ``METRIC_VIEW`` for it (not found, no access,
        a name it refuses, or another kind of table), and
        ``UserTokenRequiredError`` when Unity Catalog doesn't accept the user's
        token (expired or revoked).
        """
        asset = asset_repo.get(self._db, id=asset_id)
        fqn = _uc_fqn(asset.location) if asset is not None else None
        if asset is None or fqn is None or (asset.platform or '').lower() != 'databricks':
            raise MetricViewNotFoundError(
                'This asset is not a Unity Catalog metric view.', assetId=str(asset_id)
            )
        if ws_client is None:
            raise MetricViewNotFoundError(
                'The workspace client is not available.', assetId=str(asset_id)
            )
        try:
            table = ws_client.tables.get(full_name=fqn)
        except Unauthenticated:
            logger.info("Unity Catalog refused the user's token reading %s (asset %s)",
                        fqn, asset_id)
            raise UserTokenRequiredError(
                "Unity Catalog didn't accept the user's Databricks token. Sign in again."
            )
        except (NotFound, PermissionDenied, BadRequest):
            logger.info("Metric view %s of asset %s not found, not accessible or refused",
                        fqn, asset_id)
            raise MetricViewNotFoundError(
                'The metric view was not found in Unity Catalog, or access was denied.',
                assetId=str(asset_id),
            )
        if getattr(table, 'table_type', None) != TableType.METRIC_VIEW:
            raise MetricViewNotFoundError(
                'This asset is not a Unity Catalog metric view.', assetId=str(asset_id)
            )
        definition = getattr(table, 'view_definition', None) or ''
        spec = parse_metric_view_definition(definition)
        self._store_fingerprints(asset, spec, definition)
        baseline, drift = MetricViewBaselinesManager(self._db).check(
            fqn, spec, asset_id=asset_id, user_email=user_email,
        )
        return MetricViewRead(
            definition=definition,
            metric_view=spec,
            links=(
                self._links.list_for_metric_view(fqn, spec) if include_links
                else MetricViewLinks(view_entity_id=metric_view_entity_id(fqn))
            ),
            baseline=baseline,
            drift=drift,
            refresh=read_refresh_state(ws_client, table, spec),
            synced_at=getattr(metric_view_snapshot(asset.properties), 'synced_at', None),
        )

    def _store_fingerprints(self, asset, spec, definition: Optional[str] = None) -> None:
        """Refresh the spec and measure fingerprints stored on a Metric View asset (#1263).

        Never fails the read: an error is logged and the stored ones stay as they were.
        """
        type_name = getattr(getattr(asset, 'asset_type', None), 'name', None)
        if spec is None or type_name != METRIC_VIEW_ASSET_TYPE:
            return
        try:
            with self._db.begin_nested():
                store_metric_view(self._db, asset, spec, definition)
        except Exception:
            logger.warning("Could not store the fingerprints of metric view asset %s",
                           asset.id, exc_info=True)
