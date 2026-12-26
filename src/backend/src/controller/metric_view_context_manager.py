"""Usage metadata and AI context of metric views and their fields (#2107).

Stored in Ontos (``metric_view_context``), keyed by the asset and the field's ``name``
in the definition: nothing is written to Unity Catalog, whose YAML has no keys for it.
The fields and their kinds come from the parsed spec stored on the asset
(``metric_view_consistency_manager.store_metric_view``).
"""
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger
from src.common.metric_views import is_time_dimension
from src.db_models.assets import AssetDb
from src.db_models.metric_view_context import VIEW_FIELD_NAME, MetricViewContextDb
from src.models.assets import METRIC_VIEW_ASSET_TYPE, METRIC_VIEW_PROPERTY
from src.models.metric_view_context import (
    MetricViewAiContext, MetricViewContext, MetricViewContextWrite, MetricViewFieldContext,
    MetricViewFieldContextWrite, MetricViewFieldUsage,
)
from src.repositories.assets_repository import asset_repo
from src.repositories.metric_view_context_repository import metric_view_context_repo

logger = get_logger(__name__)


class MetricViewContextNotFoundError(CodedValueError):
    """The asset is not a metric view asset."""

    code = 'metric_view_asset_not_found'


class MetricViewFieldNotFoundError(CodedValueError):
    """The dimension or measure is not in the stored definition."""

    code = 'metric_view_field_not_found'


class MetricViewSpecUnavailableError(CodedValueError):
    """No parsed definition is stored for the asset, so its fields are not known."""

    code = 'metric_view_spec_unavailable'


class TimeGranularityNotAllowedError(CodedValueError):
    """A default time granularity was set on a field that is not a time dimension."""

    code = 'metric_view_time_granularity_not_allowed'


def _key(name: str) -> str:
    """Unity Catalog names are case-insensitive, as the concept links of the fields."""
    return name.casefold()


def stored_spec(asset: AssetDb) -> Optional[Dict[str, Any]]:
    """The parsed definition stored on a metric view asset, or None."""
    stored = (asset.properties or {}).get(METRIC_VIEW_PROPERTY)
    spec = stored.get('spec') if isinstance(stored, dict) else None
    return spec if isinstance(spec, dict) else None


def spec_fields(spec: Optional[Dict[str, Any]]) -> List[Tuple[str, Dict[str, Any]]]:
    """``(kind, field)`` of every dimension, then every measure, of a parsed spec."""
    result: List[Tuple[str, Dict[str, Any]]] = []
    for kind, key in (('dimension', 'dimensions'), ('measure', 'measures')):
        result.extend((kind, f) for f in (spec or {}).get(key) or [])
    return result


def _usage(row: MetricViewContextDb) -> MetricViewFieldUsage:
    return MetricViewFieldUsage(
        desired_direction=row.desired_direction,
        default_aggregation=row.default_aggregation,
        default_time_granularity=row.default_time_granularity,
        hidden=bool(row.hidden),
    )


def _ai_context(row: MetricViewContextDb) -> MetricViewAiContext:
    return MetricViewAiContext(instructions=row.instructions, examples=row.examples or [])


def is_metric_view_asset(asset: Optional[AssetDb]) -> bool:
    return asset is not None and getattr(asset.asset_type, 'name', None) == METRIC_VIEW_ASSET_TYPE


class MetricViewContextManager:
    def __init__(self, db: Session):
        self._db = db

    def _asset(self, asset_id: UUID) -> AssetDb:
        asset = asset_repo.get(self._db, id=asset_id)
        if not is_metric_view_asset(asset):
            raise MetricViewContextNotFoundError(
                'This asset is not a metric view.', assetId=str(asset_id))
        return asset

    def get(self, asset_id: UUID) -> MetricViewContext:
        """The metadata of the view and of each field of its stored definition."""
        asset = self._asset(asset_id)
        spec = stored_spec(asset)
        rows = metric_view_context_repo.list_for_asset(self._db, asset.id)
        return build_context(asset, spec, rows)

    def put_view(
        self, asset_id: UUID, body: MetricViewContextWrite, user_email: Optional[str]
    ) -> MetricViewContext:
        """Replace the AI context of the view itself."""
        asset = self._asset(asset_id)
        self._store(asset.id, VIEW_FIELD_NAME, MetricViewFieldUsage(), body.ai_context, user_email)
        return self.get(asset_id)

    def put_field(
        self, asset_id: UUID, name: str, body: MetricViewFieldContextWrite,
        user_email: Optional[str],
    ) -> MetricViewContext:
        """Replace the usage metadata and AI context of a dimension or measure.

        Raises ``MetricViewSpecUnavailableError`` without a stored definition,
        ``MetricViewFieldNotFoundError`` for a name that is not in it, and
        ``TimeGranularityNotAllowedError`` for a time granularity on a measure or on a
        dimension that is not a time dimension.
        """
        asset = self._asset(asset_id)
        spec = stored_spec(asset)
        if spec is None:
            raise MetricViewSpecUnavailableError(
                'The definition of this metric view has not been read yet.',
                assetId=str(asset_id))
        match = next(((k, f) for k, f in spec_fields(spec) if _key(f['name']) == _key(name)), None)
        if match is None:
            raise MetricViewFieldNotFoundError(
                'The metric view has no dimension or measure with this name.',
                assetId=str(asset_id), fieldName=name)
        kind, field = match
        if body.usage.default_time_granularity is not None and not (
                kind == 'dimension' and is_time_dimension(field)):
            raise TimeGranularityNotAllowedError(
                'A default time granularity applies to time dimensions only.',
                assetId=str(asset_id), fieldName=field['name'], kind=kind)
        self._store(asset.id, field['name'], body.usage, body.ai_context, user_email)
        return self.get(asset_id)

    def delete_field(self, asset_id: UUID, name: str) -> MetricViewContext:
        """Delete the metadata of a field, including that of a field no longer in the definition."""
        asset = self._asset(asset_id)
        rows = [r for r in metric_view_context_repo.list_for_asset(self._db, asset.id)
                if r.field_name != VIEW_FIELD_NAME and _key(r.field_name) == _key(name)]
        if not rows:
            raise MetricViewFieldNotFoundError(
                'There is no metadata for a field with this name.',
                assetId=str(asset_id), fieldName=name)
        for row in rows:
            self._db.delete(row)
        self._db.flush()
        return self.get(asset_id)

    def _store(
        self, asset_id: UUID, field_name: str, usage: MetricViewFieldUsage,
        ai_context: MetricViewAiContext, user_email: Optional[str],
    ) -> None:
        """Upsert a row; a row with nothing set is deleted."""
        values = {
            'desired_direction': usage.desired_direction,
            'default_aggregation': usage.default_aggregation,
            'default_time_granularity': usage.default_time_granularity,
            'hidden': usage.hidden,
            'instructions': ai_context.instructions,
            'examples': [e.model_dump() for e in ai_context.examples] or None,
            'updated_by': user_email,
        }
        empty = not any(values[k] for k in values if k != 'updated_by')
        row = metric_view_context_repo.get_one(self._db, asset_id, field_name)
        if row is not None and empty:
            self._db.delete(row)
        elif row is not None:
            for key, value in values.items():
                setattr(row, key, value)
            row.field_name = field_name
        elif not empty:
            try:
                with self._db.begin_nested():
                    self._db.add(MetricViewContextDb(
                        asset_id=asset_id, field_name=field_name, **values))
            except IntegrityError:
                # A concurrent request stored it first: this one replaces it
                row = metric_view_context_repo.get_one(self._db, asset_id, field_name)
                if row is None:
                    raise
                for key, value in values.items():
                    setattr(row, key, value)
                row.field_name = field_name
        self._db.flush()


def build_context(
    asset: AssetDb, spec: Optional[Dict[str, Any]], rows: List[MetricViewContextDb]
) -> MetricViewContext:
    """The metadata of an asset from its rows and its stored definition.

    A row whose field is not in ``spec`` (or any field row when there is no spec) is
    listed as orphaned.
    """
    view_row = next((r for r in rows if r.field_name == VIEW_FIELD_NAME), None)
    by_key = {_key(r.field_name): r for r in rows if r.field_name != VIEW_FIELD_NAME}
    fields: List[MetricViewFieldContext] = []
    seen = set()
    for kind, field in spec_fields(spec):
        key = _key(field['name'])
        if key in seen:
            continue
        seen.add(key)
        row = by_key.get(key)
        fields.append(MetricViewFieldContext(
            name=field['name'], kind=kind,
            time_dimension=kind == 'dimension' and is_time_dimension(field),
            usage=_usage(row) if row else MetricViewFieldUsage(),
            ai_context=_ai_context(row) if row else MetricViewAiContext(),
            updated_by=row.updated_by if row else None,
            updated_at=row.updated_at if row else None,
        ))
    orphaned = [
        MetricViewFieldContext(
            name=row.field_name, orphaned=True, usage=_usage(row), ai_context=_ai_context(row),
            updated_by=row.updated_by, updated_at=row.updated_at,
        )
        for key, row in sorted(by_key.items()) if key not in seen
    ]
    return MetricViewContext(
        asset_id=str(asset.id),
        ai_context=_ai_context(view_row) if view_row else MetricViewAiContext(),
        updated_by=view_row.updated_by if view_row else None,
        updated_at=view_row.updated_at if view_row else None,
        definition_available=spec is not None,
        fields=fields, orphaned=orphaned,
    )
