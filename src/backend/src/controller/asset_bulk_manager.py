"""
Bulk Asset Import/Export Manager

Handles CSV/XLSX export of assets and bulk import with preview,
validation, cycle detection, duplicate detection, and size caps.
"""

import csv
import io
import json
import os
from fastapi import HTTPException
from collections import defaultdict
from enum import Enum
from collections.abc import Iterable
from typing import Any, Callable, Dict, List, Optional, Tuple
from uuid import UUID

from openpyxl import Workbook
from openpyxl import load_workbook
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.common.errors import ValidationError
from src.common.logging import get_logger
from src.controller.asset_description_history import SOURCE_BULK_IMPORT, record_description_change
from src.controller.assets_manager import AssetsManager, _retired_type_detail
from src.controller.tags_manager import TagsManager
from src.controller.uc_description_sync_manager import (
    preview_import_warning, uc_comment_target_for,
)
from src.db_models.assets import AssetDb, AssetRelationshipDb
from src.models.assets import (
    CodedWarning, without_internal_properties,
    AssetCreate,
    AssetUpdate,
    public_properties,
    with_internal_properties,
)
from src.models.tags import (
    DEFAULT_NAMESPACE_NAME,
    TAG_NAMESPACE_SEPARATOR,
    AssignedTag,
    AssignedTagCreate,
)
from src.repositories.assets_repository import (
    asset_repo,
    asset_relationship_repo,
    asset_type_repo,
)

logger = get_logger(__name__)

BULK_IMPORT_MAX_ROWS = int(os.environ.get("BULK_IMPORT_MAX_ROWS", "10000"))
MAX_RELATIONSHIP_DEPTH = 10

EXPORT_COLUMNS = [
    "id",
    "name",
    "asset_type",
    "description",
    "platform",
    "location",
    "domain_ids",
    "status",
    "tags",
    "properties",
    "parent_asset",
    "parent_relationship_type",
    "created_by",
    "created_at",
    "updated_at",
]

IMPORT_COLUMNS = [
    "id",
    "name",
    "asset_type",
    "description",
    "platform",
    "location",
    "domain_ids",
    "status",
    "tags",
    "properties",
    "parent_asset",
    "parent_relationship_type",
]


def _uuids(ids: Iterable[str]) -> list[UUID]:
    """The ids that are UUIDs, as UUIDs (``AssetDb.id`` is a UUID column)."""
    out: list[UUID] = []
    for i in ids:
        try:
            out.append(UUID(str(i)))
        except (TypeError, ValueError):
            continue
    return out


def _asset_stage_keys(db: Session) -> List[str]:
    """The stage keys of every asset lifecycle stage group."""
    from src.controller.lifecycle_service import lifecycle_service

    keys: List[str] = []
    for group in lifecycle_service.groups(db, 'asset'):
        keys.extend(k for k in group.stages if k not in keys)
    return keys


def _new_asset_status_error(db: Session, requested: Optional[str]) -> Optional[str]:
    """Why a bulk row can't create an asset with ``requested``: a new asset starts in
    the default asset group, so its status must be a stage of that group."""
    from src.controller.lifecycle_service import lifecycle_service

    keys = list(lifecycle_service.default_group(db, 'asset').stages)
    if not requested or requested in keys:
        return None
    return (
        f"Invalid status for a new asset: '{requested}'. "
        f"Must be one of: {', '.join(keys)}"
    )


def _bulk_status(db: Session, existing: Any, requested: Optional[str]) -> str:
    """The status a bulk row gives an existing asset: unchanged without one, else a
    move its lifecycle stage group must allow (raises ``InvalidStatusTransitionError``)."""
    from src.controller.lifecycle_service import lifecycle_service

    current = (existing.status or '').lower()
    if not requested or requested == current:
        return existing.status
    return lifecycle_service.check_transition(db, 'asset', existing, requested)[1]


def _bulk_status_update(db: Session, existing: Any, requested: Optional[str]) -> Dict[str, str]:
    """``AssetUpdate`` keyword for a bulk row's status: none without one, so the
    update leaves the stored status alone instead of writing it back."""
    if not requested:
        return {}
    return {'status': _bulk_status(db, existing, requested)}


class ImportAction(str, Enum):
    CREATE = "create"
    UPDATE = "update"
    SKIP = "skip"
    ERROR = "error"


class ImportPreviewItem(BaseModel):
    row: int = Field(..., description="1-based row number in the file")
    name: str = Field("", description="Asset name from the row")
    asset_type: str = Field("", description="Asset type name from the row")
    action: ImportAction = Field(..., description="What will happen with this row")
    message: Optional[str] = Field(None, description="Error or info message")
    # A coded error the UI translates (e.g. asset_type_retired); message is its English text
    code: Optional[str] = Field(None, description="Code of the error, when it has one")
    params: Dict[str, Any] = Field(default_factory=dict, description="Parameters of the coded error")
    existing_asset_id: Optional[str] = Field(None, description="ID of existing asset if updating")
    # What the row will do beyond its action, e.g. write its description to Unity Catalog
    warnings: List[CodedWarning] = Field(default_factory=list)


class ImportPreviewResult(BaseModel):
    total_rows: int = 0
    will_create: int = 0
    will_update: int = 0
    will_skip: int = 0
    errors: int = 0
    items: List[ImportPreviewItem] = Field(default_factory=list)
    error_messages: List[str] = Field(default_factory=list)


class ImportResultItem(BaseModel):
    row: int
    name: str = ""
    asset_type: str = ""
    action: ImportAction
    asset_id: Optional[str] = None
    message: Optional[str] = None
    # A coded error the UI translates (e.g. asset_type_retired); message is its English text
    code: Optional[str] = None
    params: Dict[str, Any] = Field(default_factory=dict)
    # What the row's save could not do (it still succeeded), e.g. a description
    # that was not written to Unity Catalog
    warnings: List[CodedWarning] = Field(default_factory=list)


class ImportResult(BaseModel):
    created: int = 0
    updated: int = 0
    skipped: int = 0
    errors: int = 0
    warnings: int = 0
    # What the import as a whole could not do (it still succeeded); per-row ones are on the items
    warning_messages: List[CodedWarning] = Field(default_factory=list)
    items: List[ImportResultItem] = Field(default_factory=list)
    error_messages: List[str] = Field(default_factory=list)


_TAG_CELL_ESCAPED = (";", "=", "\\")


def _split_unescaped(raw: str, sep: str, maxsplit: int = -1) -> List[str]:
    """Split on ``sep`` where it isn't escaped with a backslash. The escapes stay in the parts."""
    parts: List[str] = []
    current: List[str] = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw) and raw[i + 1] in _TAG_CELL_ESCAPED:
            current.append(raw[i:i + 2])
            i += 2
            continue
        if ch == sep and (maxsplit < 0 or len(parts) < maxsplit):
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    parts.append("".join(current))
    return parts


def _unescape_tag_part(part: str) -> str:
    r"""``\;``, ``\=`` and ``\\`` read as the character; any other backslash as itself."""
    out: List[str] = []
    i = 0
    while i < len(part):
        if part[i] == "\\" and i + 1 < len(part) and part[i + 1] in _TAG_CELL_ESCAPED:
            out.append(part[i + 1])
            i += 2
        else:
            out.append(part[i])
            i += 1
    return "".join(out)


def _escape_tag_part(part: str) -> str:
    return part.replace("\\", "\\\\").replace(";", "\\;").replace("=", "\\=")


def _parse_tags(raw: Optional[str]) -> List[AssignedTagCreate]:
    r"""Tag cell: ``;``-separated entries, each ``name`` or ``namespace/name``, optionally
    ``=value``. An entry without ``=`` keeps the value stored on the asset (#1420). In a
    name or a value, ``\;`` is a ``;``, ``\=`` a ``=`` and ``\\`` a backslash, as
    ``_format_tags`` writes them; any other backslash reads as itself."""
    if not raw or not raw.strip():
        return []
    tags: List[AssignedTagCreate] = []
    for entry in _split_unescaped(raw, ";"):
        parts = _split_unescaped(entry, "=", maxsplit=1)
        fqn = _unescape_tag_part(parts[0]).strip()
        has_value = len(parts) == 2
        if not fqn:
            continue
        if fqn.startswith(TAG_NAMESPACE_SEPARATOR) or fqn.endswith(TAG_NAMESPACE_SEPARATOR):
            raise ValueError(f"Invalid tag '{fqn}': give both the namespace and the name around '/'.")
        tags.append(AssignedTagCreate(
            tag_fqn=fqn,
            assigned_value=_unescape_tag_part(parts[1]).strip() if has_value else None,
        ))
    return tags


def _format_tags(tags: Optional[List[AssignedTag]]) -> str:
    """The inverse of ``_parse_tags``: a default-namespace tag by name, others as FQN.
    A default-namespace name with a ``/`` (a legacy name) is written as its FQN too, or it
    would read back as ``namespace/name`` (the import splits at the first ``/``).
    ``;``, ``=`` and backslashes in names and values are escaped, so an export imports
    back unchanged (surrounding spaces of a value are not kept)."""
    parts = []
    for tag in tags or []:
        bare = tag.namespace_name == DEFAULT_NAMESPACE_NAME and TAG_NAMESPACE_SEPARATOR not in tag.tag_name
        name = tag.tag_name if bare else tag.fully_qualified_name
        name = _escape_tag_part(name)
        parts.append(name if tag.assigned_value is None else f"{name}={_escape_tag_part(tag.assigned_value)}")
    return ";".join(parts)


def _parse_properties(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    if not raw or not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError(f"Invalid JSON in properties: {raw[:100]}")


def _row_properties_update(
    properties: Optional[Dict[str, Any]], stored: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """The ``properties`` field of an update row, as ``AssetUpdate`` keyword arguments.

    A row's properties replace the stored ones, as on ``PUT /api/assets/{id}``, but
    the internal keys are kept (they aren't exported, so the file can't carry them).
    An empty properties cell sets nothing: the stored properties are kept.
    """
    if properties is None:
        return {}
    return {"properties": with_internal_properties(properties, stored)}


def _format_properties(props: Optional[dict]) -> str:
    props = public_properties(props)
    if not props:
        return ""
    return json.dumps(props, ensure_ascii=False)


class AssetBulkManager:
    def __init__(self, assets_manager: Optional[AssetsManager] = None):
        self._assets_manager = assets_manager
        self._type_repo = asset_type_repo
        self._asset_repo = asset_repo
        self._rel_repo = asset_relationship_repo
        self._tags_manager = TagsManager()
        logger.debug("AssetBulkManager initialized.")

    def _validate_row_properties(
        self, db: Session, type_id: UUID, properties: Optional[Dict[str, Any]],
    ) -> None:
        """Check a row's properties against the type's JSON schema, as POST/PUT /api/assets do.

        Needs the wired AssetsManager (it carries the ontology); without one
        there is nothing to check.
        Raises ValidationError (422) on a violation.
        """
        if self._assets_manager is None or not properties:
            return
        self._assets_manager._validate_properties(db, type_id, properties)

    def _validate_kept_properties(
        self, db: Session, type_id: UUID, properties: Optional[Dict[str, Any]], existing: Any,
    ) -> None:
        """An empty properties cell keeps the stored properties: when the row changes the
        asset's type, they must fit the new type's schema. Raises ValidationError (422)."""
        if properties is not None or str(existing.asset_type_id) == str(type_id):
            return
        self._validate_row_properties(db, type_id, public_properties(existing.properties))

    def index_committed_import(self, db: Session, result: "ImportResult") -> None:
        """Index the assets an import wrote, in one batch. Call only after the DB commit.

        Indexing inside execute_import ran before the request committed: a rollback
        left index entries for assets that do not exist. Failures here are logged,
        not raised: the data is already committed.
        """
        if self._assets_manager is None:
            return
        asset_ids = [
            UUID(item.asset_id)
            for item in result.items
            if item.asset_id and item.action in (ImportAction.CREATE, ImportAction.UPDATE)
        ]
        if not asset_ids:
            return
        try:
            self._assets_manager.upsert_search_index_for(db, asset_ids)
        except Exception:
            logger.warning(
                "Failed to index %d assets after bulk import", len(asset_ids), exc_info=True,
            )

    def _set_asset_domains(self, db, asset_id, domain_ids, primary_domain_id, user):
        """Replace an asset's domain assignments from a bulk-import row (no-op if empty)."""
        from src.repositories.entity_domain_association_repository import entity_domain_repo
        if not domain_ids:
            return
        try:
            entity_domain_repo.set_domains_for_entity(
                db, entity_type="asset", entity_id=str(asset_id),
                domain_ids=domain_ids, primary_domain_id=primary_domain_id, assigned_by=user,
            )
        except ValueError as e:
            # Unknown domain IDs in the CSV — log and skip rather than fail the whole import.
            logger.warning(f"Bulk import: domain assignment skipped for asset {asset_id}: {e}")

    def _stored_asset_for_row(self, db, row, name, type_id):
        """The asset a row updates (by its id, or by its identity), or None for a new one."""
        row_id = row.get("id", "").strip()
        if row_id:
            try:
                asset_id = UUID(row_id)
            except ValueError:
                return None
            return self._asset_repo.get(db, asset_id)
        platform_val = row.get("platform", "").strip() or None
        location_val = row.get("location", "").strip() or None
        return self._asset_repo.get_by_identity(
            db, name=name, asset_type_id=type_id,
            platform=platform_val or "", location=location_val or "",
        )

    def _set_asset_tags(self, db, asset_id, tags, user):
        """Replace an asset's tags from a bulk-import row, in the import's transaction."""
        self._tags_manager.set_tags_for_entity(
            db, entity_id=str(asset_id), entity_type="asset",
            tags=tags, user_email=user, commit=False,
        )

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def export_assets(
        self,
        db: Session,
        *,
        fmt: str = "csv",
        asset_ids: Optional[List[UUID]] = None,
        asset_type_id: Optional[UUID] = None,
        platform: Optional[str] = None,
        domain_id: Optional[str] = None,
        status: Optional[str] = None,
        readable_ids: set[str] | None = None,
    ) -> Tuple[bytes, str, str]:
        """Export filtered assets. Returns (file_bytes, filename, content_type).

        When asset_ids is provided, only those specific assets are exported
        and other filters are ignored. ``readable_ids`` (the caller's readable
        assets, ``asset_access.readable_asset_id_set``) limits every export;
        ``None`` exports every asset the filters select.
        """
        from sqlalchemy.orm import selectinload

        query = db.query(AssetDb).options(selectinload(AssetDb.asset_type)).order_by(AssetDb.name)

        if asset_ids:
            query = query.filter(AssetDb.id.in_(asset_ids))
        else:
            if asset_type_id:
                query = query.filter(AssetDb.asset_type_id == asset_type_id)
            if platform:
                query = query.filter(AssetDb.platform == platform)
            if domain_id:
                from src.repositories.entity_domain_association_repository import entity_domain_repo
                asset_ids_for_domain = entity_domain_repo.find_entity_ids_by_domain(
                    db, domain_id=domain_id, entity_type="asset"
                )
                # Empty list -> always-false predicate (no rows). A string sentinel
                # would crash: AssetDb.id is a Postgres UUID column.
                query = query.filter(AssetDb.id.in_(asset_ids_for_domain))
            if status:
                query = query.filter(AssetDb.status == status)

        if readable_ids is not None:
            # An empty list selects no rows. An id that is no UUID names no asset.
            query = query.filter(AssetDb.id.in_(_uuids(readable_ids)))

        assets = query.limit(BULK_IMPORT_MAX_ROWS).all()
        rows = self._assets_to_rows(assets)

        if fmt == "xlsx":
            return self._rows_to_xlsx(rows), "assets-export.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return self._rows_to_csv(rows), "assets-export.csv", "text/csv"

    def export_template(
        self,
        db: Session,
        *,
        asset_type_name: Optional[str] = None,
        fmt: str = "csv",
    ) -> Tuple[bytes, str, str]:
        """Export an empty template with headers and an example row."""
        example = {col: "" for col in IMPORT_COLUMNS}
        example["name"] = "Example Asset"
        example["status"] = "draft"

        if asset_type_name:
            example["asset_type"] = asset_type_name
            db_type = self._type_repo.get_by_name(db, name=asset_type_name)
            if db_type and db_type.required_fields:
                props = {}
                for field_name, field_def in db_type.required_fields.items():
                    if isinstance(field_def, dict):
                        props[field_name] = f"<{field_def.get('type', 'value')}>"
                    else:
                        props[field_name] = "<value>"
                example["properties"] = json.dumps(props, ensure_ascii=False)
        else:
            example["asset_type"] = "Table"

        rows = [example]
        if fmt == "xlsx":
            return self._rows_to_xlsx(rows, columns=IMPORT_COLUMNS), "assets-template.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return self._rows_to_csv(rows, columns=IMPORT_COLUMNS), "assets-template.csv", "text/csv"

    def _assets_to_rows(self, assets: List[AssetDb]) -> List[Dict[str, str]]:
        from sqlalchemy.orm import object_session
        from src.repositories.entity_domain_association_repository import entity_domain_repo

        # Batch-load domains once for the whole export (avoids N+1), mirroring the
        # list/search paths. get_domains_for_entities already orders primary-first.
        _session = object_session(assets[0]) if assets else None
        domains_map = entity_domain_repo.get_domains_for_entities(
            _session, entity_type="asset", entity_ids=[str(a.id) for a in assets]
        ) if _session is not None and assets else {}
        tags_map = self._tags_manager.list_assigned_tags_for_entities(
            _session, entity_ids=[str(a.id) for a in assets], entity_type="asset"
        ) if _session is not None and assets else {}

        rows = []
        for a in assets:
            # Emit domain_ids as a semicolon-separated list, primary first (round-trips on import).
            assigned = domains_map.get(str(a.id), [])
            domain_ids_str = ";".join(d.domain_id for d in assigned)
            rows.append({
                "id": str(a.id),
                "name": a.name or "",
                "asset_type": a.asset_type.name if a.asset_type else "",
                "description": a.description or "",
                "platform": a.platform or "",
                "location": a.location or "",
                "domain_ids": domain_ids_str,
                "status": a.status or "",
                "tags": _format_tags(tags_map.get(str(a.id), [])),
                "properties": _format_properties(a.properties),
                "parent_asset": "",
                "parent_relationship_type": "",
                "created_by": a.created_by or "",
                "created_at": str(a.created_at) if a.created_at else "",
                "updated_at": str(a.updated_at) if a.updated_at else "",
            })
        return rows

    def _rows_to_csv(self, rows: List[Dict[str, str]], columns: Optional[List[str]] = None) -> bytes:
        cols = columns or EXPORT_COLUMNS
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in cols})
        return buf.getvalue().encode("utf-8")

    def _rows_to_xlsx(self, rows: List[Dict[str, str]], columns: Optional[List[str]] = None) -> bytes:
        cols = columns or EXPORT_COLUMNS
        wb = Workbook()
        ws = wb.active
        ws.title = "Assets"
        ws.append(cols)
        for row in rows:
            ws.append([row.get(c, "") for c in cols])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    # ------------------------------------------------------------------
    # Import - Parse
    # ------------------------------------------------------------------

    def _parse_file(self, file_bytes: bytes, filename: str) -> List[Dict[str, str]]:
        """Parse CSV or XLSX into list of row dicts."""
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext in ("xlsx", "xls"):
            return self._parse_xlsx(file_bytes)
        return self._parse_csv(file_bytes)

    def _parse_csv(self, data: bytes) -> List[Dict[str, str]]:
        text = data.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        rows = []
        for row in reader:
            cleaned = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            rows.append(cleaned)
        return rows

    def _parse_xlsx(self, data: bytes) -> List[Dict[str, str]]:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        try:
            header = [str(c).strip().lower() if c else "" for c in next(rows_iter)]
        except StopIteration:
            wb.close()
            return []

        rows = []
        for row_values in rows_iter:
            row = {}
            for i, val in enumerate(row_values):
                if i < len(header) and header[i]:
                    row[header[i]] = str(val).strip() if val is not None else ""
            rows.append(row)

        wb.close()
        return rows

    # ------------------------------------------------------------------
    # Import - Validate & Preview
    # ------------------------------------------------------------------

    def _resolve_asset_types(self, db: Session) -> Tuple[Dict[str, UUID], Dict[UUID, str]]:
        """The name->id map of all asset types, and the names of the retired ones by id.

        Retired types are in the map (#970): an exported file must re-import to
        update its archived assets (e.g. Legacy Business Term). A row may only
        update an asset that already has such a type; see ``_retired_row_refusal``.
        """
        all_types = self._type_repo.get_multi_filtered(db, limit=10000, include_retired=True)
        type_map = {t.name.lower(): t.id for t in all_types}
        retired = {t.id: t.name for t in all_types if t.status == "retired"}
        return type_map, retired

    @staticmethod
    def _retired_row_refusal(
        item: Any, type_id: UUID, retired: Dict[UUID, str], existing: Any,
    ) -> bool:
        """Refuse a row that would create an asset of a retired type, or move an asset
        to one, with the coded ``asset_type_retired`` (as POST/PUT /api/assets do).
        Updating an asset that already has the type is allowed. True when refused."""
        name = retired.get(type_id)
        if name is None:
            return False
        if existing is not None and str(existing.asset_type_id) == str(type_id):
            return False
        detail = _retired_type_detail(name, "new assets" if existing is None else "assets")
        item.message = detail["message"]
        item.code = detail["code"]
        item.params = detail["params"]
        return True

    def _detect_duplicates(self, rows: List[Dict[str, str]]) -> Dict[str, int]:
        """Find duplicate identity tuples within the file. Returns identity_key -> first_row (1-based)."""
        seen: Dict[str, int] = {}
        duplicates: Dict[str, int] = {}
        for idx, row in enumerate(rows):
            key = (
                row.get("name", "").lower(),
                row.get("asset_type", "").lower(),
                row.get("platform", "").lower(),
                row.get("location", "").lower(),
            )
            key_str = "|".join(key)
            if key_str in seen:
                duplicates[key_str] = seen[key_str]
            else:
                seen[key_str] = idx + 1
        return duplicates

    def _detect_parent_cycles(self, rows: List[Dict[str, str]]) -> List[str]:
        """Check for cycles in parent_asset references within the file."""
        graph: Dict[str, List[str]] = defaultdict(list)
        nodes = set()

        for row in rows:
            name = row.get("name", "").strip()
            parent = row.get("parent_asset", "").strip()
            if name and parent:
                graph[parent].append(name)
                nodes.add(name)
                nodes.add(parent)

        # Topological sort via DFS to detect cycles
        WHITE, GRAY, BLACK = 0, 1, 2
        color = {n: WHITE for n in nodes}
        cycles = []

        def dfs(node: str, path: List[str]) -> bool:
            color[node] = GRAY
            for child in graph.get(node, []):
                if color.get(child, WHITE) == GRAY:
                    cycle_start = path.index(child) if child in path else 0
                    cycle_path = path[cycle_start:] + [child]
                    cycles.append(" -> ".join(cycle_path))
                    return True
                if color.get(child, WHITE) == WHITE:
                    if dfs(child, path + [child]):
                        return True
            color[node] = BLACK
            return False

        for node in nodes:
            if color.get(node, WHITE) == WHITE:
                dfs(node, [node])

        return cycles

    def _check_row_tags(
        self, db: Session, row: Dict[str, str], name: str, type_id: Any,
    ) -> Tuple[List[str], Optional[str]]:
        """The row's tags, and why the import refuses them (None when it doesn't).

        Refused: a cell that doesn't parse, an unknown namespace, a new tag's name the
        tag model refuses, a value outside the tag's possible values (a value the row's
        asset already stores is not checked again, #1421). Checked before the row writes
        anything, in a savepoint: on PostgreSQL a failed query aborts the transaction,
        and the following rows would fail with it.
        """
        try:
            tags = _parse_tags(row.get("tags", ""))
        except ValueError as e:
            return [], str(e)
        try:
            with db.begin_nested():
                unknown_namespaces = self._tags_manager.unknown_tag_namespaces(db, tags)
                if unknown_namespaces:
                    return tags, f"Unknown tag namespace: '{unknown_namespaces[0]}'"
                invalid_names = self._tags_manager.invalid_new_tag_names(db, tags)
                if invalid_names:
                    return tags, (
                        f"Invalid tag name in '{invalid_names[0]}': use letters, numbers, underscores or hyphens"
                    )
                stored_asset = self._stored_asset_for_row(db, row, name, type_id)
                self._tags_manager.check_assigned_values(
                    db, tags,
                    entity_id=str(stored_asset.id) if stored_asset else None,
                    entity_type='asset' if stored_asset else None,
                )
        except HTTPException as e:
            detail = e.detail
            message = detail.get('message') if isinstance(detail, dict) else None
            return tags, f"Invalid tag value: {message or detail}"
        except Exception as e:
            logger.warning(f"Checking the tags of import row '{name}' failed: {e}")
            return tags, "Could not check the tags"
        return tags, None

    def preview_import(
        self, db: Session, *, file_bytes: bytes, filename: str, write_to_uc: bool = False,
        read_uc_comment: Optional[
            Callable[[str, Optional[str]], Optional[Tuple[Optional[str], Optional[str]]]]
        ] = None,
    ) -> ImportPreviewResult:
        """Parse and validate file, return preview of what would happen.

        With ``write_to_uc`` (the Unity Catalog description setting), a row whose
        import would change a Unity Catalog comment gets a warning: written, replaced,
        or kept because Unity Catalog has another comment. ``read_uc_comment(table_fqn,
        column_name)`` reads the comment as the user (``(table_type, comment)``, or None
        once the preview read enough); without it, or when it fails, the row only says
        its description will be written. Metric views get no warning.
        """
        result = ImportPreviewResult()

        rows = self._parse_file(file_bytes, filename)
        result.total_rows = len(rows)

        if len(rows) == 0:
            result.error_messages.append("File is empty or has no data rows.")
            return result

        if len(rows) > BULK_IMPORT_MAX_ROWS:
            result.error_messages.append(
                f"File contains {len(rows)} rows, maximum is {BULK_IMPORT_MAX_ROWS}. Split into multiple files."
            )
            return result

        type_map, retired_types = self._resolve_asset_types(db)

        # Duplicate detection within file
        dup_first_rows = self._detect_duplicates(rows)
        dup_keys = set()
        for idx, row in enumerate(rows):
            key = "|".join([
                row.get("name", "").lower(),
                row.get("asset_type", "").lower(),
                row.get("platform", "").lower(),
                row.get("location", "").lower(),
            ])
            if key in dup_first_rows and (idx + 1) != dup_first_rows[key]:
                dup_keys.add((idx, key))

        # Cycle detection
        cycles = self._detect_parent_cycles(rows)
        if cycles:
            result.error_messages.append(
                f"Circular parent references detected: {'; '.join(cycles)}"
            )

        for idx, row in enumerate(rows):
            row_num = idx + 1
            name = row.get("name", "").strip()
            asset_type_raw = row.get("asset_type", "").strip()
            item = ImportPreviewItem(row=row_num, name=name, asset_type=asset_type_raw, action=ImportAction.ERROR)

            if not name:
                item.message = "Missing required field: name"
                result.errors += 1
                result.items.append(item)
                continue

            if not asset_type_raw:
                item.message = "Missing required field: asset_type"
                result.errors += 1
                result.items.append(item)
                continue

            type_id = type_map.get(asset_type_raw.lower())
            if not type_id:
                item.message = f"Unknown asset type: '{asset_type_raw}'"
                result.errors += 1
                result.items.append(item)
                continue

            # Check for duplicate in file
            dup_key = "|".join([
                name.lower(), asset_type_raw.lower(),
                row.get("platform", "").strip().lower(),
                row.get("location", "").strip().lower(),
            ])
            if (idx, dup_key) in dup_keys:
                item.message = f"Duplicate of row {dup_first_rows[dup_key]} in this file"
                item.action = ImportAction.ERROR
                result.errors += 1
                result.items.append(item)
                continue

            # Validate status
            status_raw = row.get("status", "").strip().lower()
            stage_keys = _asset_stage_keys(db)
            if status_raw and status_raw not in stage_keys:
                item.message = (
                    f"Invalid status: '{status_raw}'. Must be one of: {', '.join(stage_keys)}"
                )
                result.errors += 1
                result.items.append(item)
                continue

            # Validate properties JSON and the type's schema
            try:
                preview_props = _parse_properties(row.get("properties", ""))
            except ValueError as e:
                item.message = str(e)
                result.errors += 1
                result.items.append(item)
                continue
            try:
                self._validate_row_properties(db, type_id, preview_props)
            except ValidationError as e:
                item.message = str(e.detail)
                result.errors += 1
                result.items.append(item)
                continue

            # The import refuses a row with a tag it can't assign: the preview says so too
            _, tag_error = self._check_row_tags(db, row, name, type_id)
            if tag_error:
                item.message = tag_error
                result.errors += 1
                result.items.append(item)
                continue

            # Determine create vs update
            row_id = row.get("id", "").strip()
            if row_id:
                try:
                    existing = self._asset_repo.get(db, UUID(row_id))
                except (ValueError, Exception):
                    existing = None
                if existing:
                    if self._retired_row_refusal(item, type_id, retired_types, existing):
                        result.errors += 1
                        result.items.append(item)
                        continue
                    try:
                        self._validate_kept_properties(db, type_id, preview_props, existing)
                    except ValidationError as e:
                        item.message = str(e.detail)
                        result.errors += 1
                        result.items.append(item)
                        continue
                    item.action = ImportAction.UPDATE
                    item.existing_asset_id = str(existing.id)
                    result.will_update += 1
                else:
                    item.message = f"Asset with ID '{row_id}' not found (stale ID)"
                    result.errors += 1
                    result.items.append(item)
                    continue
            else:
                platform_val = row.get("platform", "").strip()
                location_val = row.get("location", "").strip()
                existing = self._asset_repo.get_by_identity(
                    db, name=name, asset_type_id=type_id,
                    platform=platform_val, location=location_val,
                )
                if existing:
                    item.action = ImportAction.UPDATE
                    item.existing_asset_id = str(existing.id)
                    result.will_update += 1
                else:
                    if self._retired_row_refusal(item, type_id, retired_types, None):
                        result.errors += 1
                        result.items.append(item)
                        continue
                    create_error = _new_asset_status_error(db, status_raw)
                    if create_error:
                        item.message = create_error
                        result.errors += 1
                        result.items.append(item)
                        continue
                    item.action = ImportAction.CREATE
                    result.will_create += 1

            if write_to_uc and item.action != ImportAction.ERROR:
                self._preview_uc_write(item, row, asset_type_raw, existing, read_uc_comment)

            result.items.append(item)

        return result

    # ------------------------------------------------------------------
    # Import - Execute
    # ------------------------------------------------------------------

    def execute_import(
        self, db: Session, *, file_bytes: bytes, filename: str, current_user_id: str,
        after_save: Optional[Callable[[UUID, Optional[str], bool], None]] = None,
    ) -> ImportResult:
        """Parse, validate, and execute the import in one transaction (not committed).

        Each row runs in a savepoint: a row that fails rolls back on its own. The
        ``after_save(asset_id, previous_description, described)`` records each saved row;
        ``described`` is False when the file has no description column (the description is
        then left alone, not cleared),
        for the caller to write its description to Unity Catalog after the commit.
        """
        result = ImportResult()

        rows = self._parse_file(file_bytes, filename)
        if not rows:
            result.error_messages.append("File is empty or has no data rows.")
            return result

        if len(rows) > BULK_IMPORT_MAX_ROWS:
            result.error_messages.append(
                f"File contains {len(rows)} rows, maximum is {BULK_IMPORT_MAX_ROWS}. Split into multiple files."
            )
            return result

        type_map, retired_types = self._resolve_asset_types(db)
        dup_first_rows = self._detect_duplicates(rows)
        cycles = self._detect_parent_cycles(rows)
        has_cycles = len(cycles) > 0

        # Track created assets for parent wiring
        created_assets: Dict[str, UUID] = {}  # name -> asset id
        # A file without a description column leaves every description alone
        has_description_column = "description" in rows[0]
        # A file without a tags column leaves every asset's tags alone (an absent
        # cell would otherwise read as "no tags" and remove them)
        has_tags_column = "tags" in rows[0]

        for idx, row in enumerate(rows):
            row_num = idx + 1
            name = row.get("name", "").strip()
            asset_type_raw = row.get("asset_type", "").strip()
            item = ImportResultItem(row=row_num, name=name, asset_type=asset_type_raw, action=ImportAction.ERROR)

            if not name or not asset_type_raw:
                item.message = f"Missing required field: {'name' if not name else 'asset_type'}"
                result.errors += 1
                result.items.append(item)
                continue

            type_id = type_map.get(asset_type_raw.lower())
            if not type_id:
                item.message = f"Unknown asset type: '{asset_type_raw}'"
                result.errors += 1
                result.items.append(item)
                continue

            # Duplicate detection
            dup_key = "|".join([
                name.lower(), asset_type_raw.lower(),
                row.get("platform", "").strip().lower(),
                row.get("location", "").strip().lower(),
            ])
            if dup_key in dup_first_rows and (idx + 1) != dup_first_rows[dup_key]:
                item.message = f"Duplicate of row {dup_first_rows[dup_key]} in this file"
                result.errors += 1
                result.items.append(item)
                continue

            # Validate status
            status_raw = row.get("status", "").strip().lower()
            if status_raw and status_raw not in _asset_stage_keys(db):
                item.message = f"Invalid status: '{status_raw}'"
                result.errors += 1
                result.items.append(item)
                continue

            # Parse properties, then check them against the type's schema (as the single routes do)
            try:
                properties = _parse_properties(row.get("properties", ""))
            except ValueError as e:
                item.message = str(e)
                result.errors += 1
                result.items.append(item)
                continue
            # The internal keys (e.g. the Unity Catalog sync mark) are never imported
            properties = without_internal_properties(properties)
            try:
                self._validate_row_properties(db, type_id, properties)
            except ValidationError as e:
                item.message = str(e.detail)
                result.errors += 1
                result.items.append(item)
                continue

            tags, tag_error = self._check_row_tags(db, row, name, type_id)
            if tag_error:
                item.message = tag_error
                result.errors += 1
                result.items.append(item)
                continue
            description = row.get("description", "").strip() or None
            description_field = {"description": description} if has_description_column else {}
            platform_val = row.get("platform", "").strip() or None
            location_val = row.get("location", "").strip() or None
            # domain_ids: semicolon-separated; the first entry is treated as primary.
            # Accept the legacy single-value "domain_id" header too, so CSVs exported by
            # the pre-#520 version still round-trip their domain on re-import.
            domain_ids_raw = row.get("domain_ids", "") or row.get("domain_id", "")
            domain_ids_val = [d.strip() for d in domain_ids_raw.split(";") if d.strip()]
            primary_domain_val = domain_ids_val[0] if domain_ids_val else None
            status_val = status_raw or None

            # Determine create vs update
            row_id = row.get("id", "").strip()
            try:
                # A row is all or nothing: a failed row rolls back to its savepoint
                with db.begin_nested():
                    if row_id:
                        try:
                            existing = self._asset_repo.get(db, UUID(row_id))
                        except (ValueError, Exception):
                            existing = None
                        if not existing:
                            item.message = f"Asset with ID '{row_id}' not found"
                            result.errors += 1
                            result.items.append(item)
                            continue
                        if self._retired_row_refusal(item, type_id, retired_types, existing):
                            result.errors += 1
                            result.items.append(item)
                            continue
                        try:
                            self._validate_kept_properties(db, type_id, properties, existing)
                        except ValidationError as e:
                            item.message = str(e.detail)
                            result.errors += 1
                            result.items.append(item)
                            continue

                        previous_description = existing.description
                        update_data = AssetUpdate(
                            name=name,
                            **description_field,
                            asset_type_id=type_id,
                            platform=platform_val,
                            location=location_val,
                            tags=tags,
                            **_bulk_status_update(db, existing, status_val),
                            **_row_properties_update(properties, existing.properties),
                        )
                        updated = self._asset_repo.update(
                            db=db, db_obj=existing, obj_in=update_data.model_dump(exclude_unset=True, exclude={"tags"})
                        )
                        db.flush()
                        self._record_description(
                            db, updated, previous_description, description_field, current_user_id)
                        self._set_asset_domains(db, updated.id, domain_ids_val, primary_domain_val, current_user_id)
                        if has_tags_column:
                            self._set_asset_tags(db, updated.id, tags, current_user_id)
                        item.action = ImportAction.UPDATE
                        item.asset_id = str(updated.id)
                        result.updated += 1
                        created_assets[name.lower()] = updated.id
                    else:
                        existing = self._asset_repo.get_by_identity(
                            db, name=name, asset_type_id=type_id,
                            platform=platform_val or "", location=location_val or "",
                        )
                        if existing:
                            previous_description = existing.description
                            update_data = AssetUpdate(
                                **description_field,
                                tags=tags,
                                **_bulk_status_update(db, existing, status_val),
                                **_row_properties_update(
                                    properties, existing.properties),
                            )
                            updated = self._asset_repo.update(
                                db=db, db_obj=existing,
                                obj_in=update_data.model_dump(exclude_unset=True, exclude={"tags"})
                            )
                            db.flush()
                            self._record_description(
                                db, updated, previous_description, description_field,
                                current_user_id)
                            self._set_asset_domains(
                                db, updated.id, domain_ids_val, primary_domain_val, current_user_id)
                            if has_tags_column:
                                self._set_asset_tags(db, updated.id, tags, current_user_id)
                            item.action = ImportAction.UPDATE
                            item.asset_id = str(updated.id)
                            result.updated += 1
                            created_assets[name.lower()] = updated.id
                        else:
                            previous_description = None
                            if self._retired_row_refusal(item, type_id, retired_types, None):
                                result.errors += 1
                                result.items.append(item)
                                continue
                            create_error = _new_asset_status_error(db, status_val)
                            if create_error:
                                item.message = create_error
                                result.errors += 1
                                result.items.append(item)
                                continue
                            create_data = {
                                "name": name,
                                "description": description,
                                "asset_type_id": type_id,
                                "platform": platform_val,
                                "location": location_val,
                                "properties": without_internal_properties(properties),
                                "created_by": current_user_id,
                            }
                            # A stage of the default asset lifecycle; without one, active
                            from src.controller.lifecycle_service import lifecycle_service
                            (create_data["lifecycle_stage_group_id"],
                             create_data["status"]) = lifecycle_service.stage_for_new(
                                db, 'asset', None, status_val, default_category='active',
                            )
                            db_asset = AssetDb(**create_data)
                            db.add(db_asset)
                            db.flush()
                            db.refresh(db_asset)
                            self._record_description(
                                db, db_asset, None, {"description": description}, current_user_id)
                            self._set_asset_domains(
                                db, db_asset.id, domain_ids_val, primary_domain_val,
                                current_user_id)
                            if has_tags_column:
                                self._set_asset_tags(db, db_asset.id, tags, current_user_id)
                            item.action = ImportAction.CREATE
                            item.asset_id = str(db_asset.id)
                            result.created += 1
                            created_assets[name.lower()] = db_asset.id


            except Exception as e:
                item.message = f"Error: {str(e)[:200]}"
                result.errors += 1
                result.items.append(item)
                continue

            if after_save is not None:
                try:
                    after_save(UUID(item.asset_id), previous_description, has_description_column)
                except Exception:
                    logger.warning(
                        "Post-save step failed for import row %s", item.row, exc_info=True)
            result.items.append(item)

        # Wire parent relationships (skip if cycles detected)
        if not has_cycles:
            self._wire_parent_relationships(db, rows, type_map, created_assets, result)

        return result

    @staticmethod
    def _record_description(
        db: Session, asset: AssetDb, previous: Optional[str],
        description_field: Dict[str, Any], username: str,
    ) -> None:
        """Log a table, view or column description the row set (a file without a
        description column leaves it alone). Inside the row's savepoint: a row fails
        whole, history included."""
        if "description" in description_field:
            record_description_change(
                db, asset, before=previous, after=description_field["description"],
                source=SOURCE_BULK_IMPORT, username=username)

    @staticmethod
    def _preview_uc_write(item: ImportPreviewItem, row: Dict[str, str], asset_type_raw: str,
                          existing: Optional[AssetDb], read_uc_comment) -> None:
        target = uc_comment_target_for(
            row.get("platform", ""), asset_type_raw, row.get("location", ""))
        if target is None or "description" not in row:
            # A file without a description column leaves the descriptions alone
            return
        description = row.get("description", "").strip() or None
        warning = preview_import_warning(target, description, existing, read_uc_comment)
        if warning is not None:
            item.warnings.append(warning)

    def _wire_parent_relationships(
        self,
        db: Session,
        rows: List[Dict[str, str]],
        type_map: Dict[str, UUID],
        created_assets: Dict[str, UUID],
        result: ImportResult,
    ) -> None:
        """Create parent-child relationships from parent_asset column."""
        for idx, row in enumerate(rows):
            parent_ref = row.get("parent_asset", "").strip()
            rel_type = row.get("parent_relationship_type", "").strip()
            name = row.get("name", "").strip()

            if not parent_ref or not name:
                continue
            if not rel_type:
                rel_type = "contains"

            child_id = created_assets.get(name.lower())
            if not child_id:
                continue

            # Resolve parent: first check created assets, then DB by name
            parent_id = created_assets.get(parent_ref.lower())
            if not parent_id:
                parent_assets = db.query(AssetDb).filter(
                    AssetDb.name.ilike(parent_ref)
                ).first()
                if parent_assets:
                    parent_id = parent_assets.id

            if not parent_id:
                logger.warning(f"Row {idx + 1}: Parent asset '{parent_ref}' not found, skipping relationship.")
                continue

            # Check depth limit
            depth = self._get_ancestor_depth(db, parent_id)
            if depth >= MAX_RELATIONSHIP_DEPTH:
                logger.warning(f"Row {idx + 1}: Max relationship depth ({MAX_RELATIONSHIP_DEPTH}) exceeded for parent '{parent_ref}'.")
                continue

            existing_rel = self._rel_repo.find_existing(
                db,
                source_asset_id=parent_id,
                target_asset_id=child_id,
                relationship_type=rel_type,
            )
            if not existing_rel:
                db_rel = AssetRelationshipDb(
                    source_asset_id=parent_id,
                    target_asset_id=child_id,
                    relationship_type=rel_type,
                    created_by="bulk-import",
                )
                db.add(db_rel)
                db.flush()

    def _get_ancestor_depth(self, db: Session, asset_id: UUID, max_depth: int = MAX_RELATIONSHIP_DEPTH) -> int:
        """Count how many ancestors an asset has (to prevent excessively deep hierarchies)."""
        depth = 0
        current_id = asset_id
        visited = set()
        while depth < max_depth:
            if current_id in visited:
                break
            visited.add(current_id)
            parent_rel = db.query(AssetRelationshipDb).filter(
                AssetRelationshipDb.target_asset_id == current_id
            ).first()
            if not parent_rel:
                break
            current_id = parent_rel.source_asset_id
            depth += 1
        return depth
