"""Who may read and change the notes, links, documents and cost items of an entity.

The metadata and costs routes are gated by the ``data-domains`` feature. For
an asset (``entity_type == "asset"``) the asset's own rules apply instead
(issue #1342):

- reading needs the asset to be readable (``assets`` READ_WRITE, or a link to
  a Data Product the user can access, see ``asset_access``);
- changing needs ``assets`` READ_WRITE (attaching a shared or another
  entity's row also needs ``data-domains`` READ, the right to read that row);
- attaching a row that belongs to an asset to any other entity needs that asset
  to be readable too, as its merged metadata goes to every ``data-domains`` reader,
  and merged metadata leaves out attached rows of assets the user can't read
  (``readable_row_filter``); attaching an unknown row, or a row of an asset the user
  can't read, is the same 404 ``metadata_row_not_found``;
- the asset must exist (404 ``asset_not_found``), except on the routes that
  address a row by its own id, so orphaned rows can still be cleaned up.

The ``{entity_type}`` in the path must be one of ``ENTITY_TYPES``, as stored
(422 ``entity_type_not_supported``): rows are filtered under the exact type, so
``Asset`` would otherwise be a namespace outside the asset rules. A stored row
whose type is another casing of ``asset`` gets the asset rules.

An Authority Relation (``entity_type == "authority_relation"``, #1773) follows its
own feature, as an asset follows ``assets``: reading its notes, links, documents
and attachments needs ``authority-resolution`` READ_ONLY, changing them needs
READ_WRITE. Attaching a shared row, or a row of another entity, still needs
``data-domains`` READ. A row of a relation the user can't read answers as an
unknown row (404), so a row id doesn't tell whether it exists.

Every other entity type keeps the ``data-domains`` check, run exactly as the
``PermissionChecker`` dependency did before. Both checks are dependencies, so
they run before the request body and the query are validated, as before.
"""
from typing import Callable, Optional
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status

from src.common.asset_access import (
    ASSETS_FEATURE_ID, AssetNotFoundError, AssetReadDeniedError, AssetWriteDeniedError,
    ensure_asset_readable, user_has_assets_feature, user_has_feature,
)
from src.common.api_errors import CodedValueError
from src.common.authorization import PermissionChecker, get_user_details_from_sdk
from src.common.dependencies import get_db
from src.common.features import FeatureAccessLevel
from src.common.manager_dependencies import (
    get_assets_manager, get_auth_manager, get_costs_manager, get_metadata_manager,
)
from src.controller.costs_manager import CostsManager
from src.controller.metadata_manager import SHARED_ENTITY_ID

METADATA_FEATURE_ID = "data-domains"
ASSET_ENTITY_TYPE = "asset"
# The Authority Resolution feature (``routes/authority_resolution_routes.FEATURE_ID``)
# and the entity type of its relations (#1773).
AUTHORITY_FEATURE_ID = "authority-resolution"
AUTHORITY_ENTITY_TYPE = "authority_relation"
_ASSETS_WRITE_CHECKER = PermissionChecker(ASSETS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)
# The entity types the notes, links, documents and costs routes serve: the request
# models' types and the entity pages that show the metadata panel.
ENTITY_TYPES = frozenset({
    'data_domain', 'data_product', 'data_contract', 'dataset', ASSET_ENTITY_TYPE,
    'compliance_policy', 'concept', 'collection', 'authority_relation',
})


class EntityTypeNotSupportedError(CodedValueError):
    """The path names an entity type the routes don't serve, or not in its stored form."""

    code = 'entity_type_not_supported'


class MetadataRowNotFoundError(CodedValueError):
    """The note, link or document to attach doesn't exist."""

    code = 'metadata_row_not_found'


def _is_asset(entity_type: Optional[str]) -> bool:
    """Whether a stored entity type means an asset, whatever its case."""
    return str(entity_type or '').strip().lower() == ASSET_ENTITY_TYPE


def _is_asset_row(owner) -> bool:
    """Whether a stored row belongs to an asset.

    A shared library row keeps the type of the page it was created on, with
    ``entity_id`` ``__shared__``: it belongs to no asset, and the shared
    library's ``data-domains`` rule applies to it.
    """
    return owner is not None and _is_asset(owner[0]) and owner[1] != SHARED_ENTITY_ID


def _ensure_supported_entity_type(entity_type: Optional[str]) -> None:
    """Refuse (422) a type outside ``ENTITY_TYPES``, including another casing of one.

    Rows are stored and filtered under the exact type, so ``Asset`` would be a
    separate namespace that the asset rules don't cover.
    """
    if entity_type not in ENTITY_TYPES:
        _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY, EntityTypeNotSupportedError(
            f"Unsupported entity type '{entity_type}'.", entityType=str(entity_type),
        ))


def _asset_uuid(entity_id: Optional[str]) -> Optional[UUID]:
    try:
        return UUID(str(entity_id))
    except (TypeError, ValueError):
        return None


def _refuse(status_code: int, error) -> None:
    """Raise ``error`` as an HTTP error that carries its code (see ``api_errors``)."""
    raise HTTPException(status_code=status_code, detail=str(error)) from error


def _read_denied() -> None:
    _refuse(status.HTTP_403_FORBIDDEN, AssetReadDeniedError(
        "You don't have access to this asset. Viewing it needs read/write access to Assets, "
        "or access to a data product it belongs to."
    ))


def _asset_readable(request: Request, db, user_details, entity_id: Optional[str]) -> bool:
    """Whether the user may read the asset ``entity_id`` (see ``asset_access``).

    A failing lookup raises (500), never answers yes.
    """
    asset_id = _asset_uuid(entity_id)
    if asset_id is None:
        # No asset has this id: only a user who may read every asset learns that.
        return user_has_assets_feature(request, user_details, FeatureAccessLevel.READ_WRITE)
    try:
        ensure_asset_readable(request, db, user_details, get_assets_manager(request), asset_id)
    except HTTPException as denied:
        if denied.status_code != status.HTTP_403_FORBIDDEN:
            raise
        return False
    return True


def _is_authority_row(owner) -> bool:
    """Whether a stored row belongs to an Authority Relation (not the shared library)."""
    return owner is not None and owner[0] == AUTHORITY_ENTITY_TYPE and owner[1] != SHARED_ENTITY_ID


def readable_row_filter(request: Request, db, user_details) -> Callable[[str, str], bool]:
    """``(entity_type, entity_id) -> bool``: may the user read a row stored on that entity?

    For the rows attached to an entity (merged metadata): a row that belongs to
    an asset is kept only when the user may read that asset. The attach check
    doesn't cover rows attached before it, or access revoked since. Other rows
    are the shared library's or another entity's, which the route's
    ``data-domains`` check covers. One asset lookup per asset and request.
    """
    readable = {}
    authority_readable = {}

    def can_read(entity_type: str, entity_id: str) -> bool:
        if _is_authority_row((entity_type, entity_id)):
            if 'read' not in authority_readable:
                authority_readable['read'] = user_has_feature(
                    request, user_details, AUTHORITY_FEATURE_ID, FeatureAccessLevel.READ_ONLY,
                )
            return authority_readable['read']
        if not _is_asset_row((entity_type, entity_id)):
            return True
        if entity_id not in readable:
            readable[entity_id] = _asset_readable(request, db, user_details, entity_id)
        return readable[entity_id]

    return can_read


def asset_metadata_log_readable(
    request: Request, db, user_details, entity_type: Optional[str], entity_id: Optional[str],
) -> bool:
    """Whether the user may read the change log type ``entity_type`` of ``entity_id``.

    ``MetadataManager`` logs the changes of an asset's notes, links, documents and
    attachments under ``asset:rich_text``, ``asset:link``, ... with the asset's id:
    those need the asset to be readable, and so does the plain ``asset`` type (the
    asset's own changes, any casing). Every other type answers yes.
    """
    prefix, _sep, _kind = str(entity_type or '').partition(':')
    if prefix == AUTHORITY_ENTITY_TYPE:
        return user_has_feature(request, user_details, AUTHORITY_FEATURE_ID, FeatureAccessLevel.READ_ONLY)
    if not _is_asset(prefix):
        return True
    return _asset_readable(request, db, user_details, entity_id)


async def _ensure_asset(
    request: Request, db, user_details, auth_manager, entity_id: Optional[str],
    level: FeatureAccessLevel, *, require_asset: bool,
) -> None:
    asset_id = _asset_uuid(entity_id)
    if level == FeatureAccessLevel.READ_ONLY:
        if not _asset_readable(request, db, user_details, entity_id):
            _read_denied()
    else:
        try:
            await _ASSETS_WRITE_CHECKER(request, user_details, auth_manager)
        except HTTPException as denied:
            if denied.status_code != status.HTTP_403_FORBIDDEN:
                raise
            _refuse(status.HTTP_403_FORBIDDEN, AssetWriteDeniedError(
                "Changing the notes, links, documents and costs of an asset needs "
                "read/write access to Assets."
            ))

    if require_asset and (
        asset_id is None or not get_assets_manager(request).asset_exists(db, asset_id)
    ):
        _refuse(status.HTTP_404_NOT_FOUND, AssetNotFoundError(
            f"Asset '{entity_id}' not found.", assetId=str(entity_id),
        ))


async def _ensure_attached_row_readable(request: Request, db, user_details) -> None:
    """The row to attach must exist and, if it belongs to an asset, be readable.

    Both refusals are the same 404 ``metadata_row_not_found``, as on the routes
    by row id: a row id doesn't tell whether it belongs to an unreadable asset.

    The attach body isn't validated yet (dependencies run first): a body that
    isn't a JSON object, or doesn't name a row, is left to the route's 422. A
    row that fails to load fails the request (500), never lets it through.
    """
    try:
        body = await request.json()
        asset_type, row_id = body.get('asset_type'), body.get('asset_id')
    except (ValueError, AttributeError):
        return
    if asset_type not in ('rich_text', 'link', 'document') or row_id is None:
        return
    owner = get_metadata_manager(request).get_row_owner(db, kind=asset_type, id=str(row_id))
    if owner is None or (
        _is_asset_row(owner) and not _asset_readable(request, db, user_details, owner[1])
    ) or (
        _is_authority_row(owner) and not user_has_feature(
            request, user_details, AUTHORITY_FEATURE_ID, FeatureAccessLevel.READ_ONLY,
        )
    ):
        # An attachment must point at a row the caller may read.
        _refuse(status.HTTP_404_NOT_FOUND, MetadataRowNotFoundError(
            f"No {asset_type} has the id '{row_id}'.", kind=asset_type, rowId=str(row_id),
        ))


class EntityMetadataPermission:
    """Dependency for the routes with ``{entity_type}`` in the path.

    ``entity_id`` is read from the path (costs) or the query (metadata).

    ``contract_ids_need_domains`` (merged metadata): the route also returns
    the inheritable metadata of the contracts in ``contract_ids``, which the
    asset rules don't cover, so a request that names contracts still needs
    the ``data-domains`` check.

    ``attaching`` (attach route): the row to attach is picked by id from the
    shared library or another entity, which only ``data-domains`` READ may
    read, and merged metadata then returns it to every reader of the asset.
    Attaching to an asset also needs ``data-domains`` READ.
    """

    def __init__(
        self, level: FeatureAccessLevel, *,
        contract_ids_need_domains: bool = False, attaching: bool = False,
    ):
        self.level = level
        self.contract_ids_need_domains = contract_ids_need_domains
        self.attaching = attaching
        self._domain_checker = PermissionChecker(METADATA_FEATURE_ID, level)
        self._domain_read_checker = PermissionChecker(
            METADATA_FEATURE_ID, FeatureAccessLevel.READ_ONLY,
        )
        self._authority_checker = PermissionChecker(AUTHORITY_FEATURE_ID, level)

    async def __call__(
        self,
        request: Request,
        db=Depends(get_db),
        user_details=Depends(get_user_details_from_sdk),
        auth_manager=Depends(get_auth_manager),
    ) -> None:
        entity_type = request.path_params.get('entity_type')
        _ensure_supported_entity_type(entity_type)
        if entity_type == AUTHORITY_ENTITY_TYPE:
            await self._authority_checker(request, user_details, auth_manager)
            contract_ids = (request.query_params.get('contract_ids') or '').split(',')
            if self.contract_ids_need_domains and any(cid.strip() for cid in contract_ids):
                await self._domain_checker(request, user_details, auth_manager)
            if self.attaching:
                await self._domain_read_checker(request, user_details, auth_manager)
                await _ensure_attached_row_readable(request, db, user_details)
            return
        if entity_type != ASSET_ENTITY_TYPE:
            await self._domain_checker(request, user_details, auth_manager)
            if self.attaching:
                await _ensure_attached_row_readable(request, db, user_details)
            return
        entity_id = request.path_params.get('entity_id') or request.query_params.get('entity_id')
        await _ensure_asset(
            request, db, user_details, auth_manager, entity_id, self.level, require_asset=True,
        )
        contract_ids = (request.query_params.get('contract_ids') or '').split(',')
        if self.contract_ids_need_domains and any(cid.strip() for cid in contract_ids):
            await self._domain_checker(request, user_details, auth_manager)
        if self.attaching:
            await self._domain_read_checker(request, user_details, auth_manager)
            await _ensure_attached_row_readable(request, db, user_details)


def _rich_text_owner(request: Request, db):
    return get_metadata_manager(request).get_row_owner(
        db, kind='rich_text', id=request.path_params['id'],
    )


def _link_owner(request: Request, db):
    return get_metadata_manager(request).get_row_owner(
        db, kind='link', id=request.path_params['id'],
    )


def _document_owner(request: Request, db):
    return get_metadata_manager(request).get_row_owner(
        db, kind='document', id=request.path_params['id'],
    )


class RowMetadataPermission:
    """Dependency for the routes that address a row by its id (``/rich-texts/{id}``, ...).

    The stored row is read to learn its entity (``load_owner`` returns
    ``(entity_type, entity_id)``, or ``None`` when no row has the id). An unknown
    row gets the ``data-domains`` check, and the route answers 404 as before. A
    failing lookup fails the request (500), never falls back to that check.

    A row of an asset the user can't read answers as an unknown row (the
    ``data-domains`` check, then 404 with the route's ``not_found`` text), so a
    row id doesn't tell whether it belongs to such an asset. A reader of the
    asset gets the asset rules, ``asset_write_denied`` included.
    """

    def __init__(self, load_owner: Callable, level: FeatureAccessLevel, not_found: str):
        self.load_owner = load_owner
        self.level = level
        self.not_found = not_found
        self._domain_checker = PermissionChecker(METADATA_FEATURE_ID, level)
        self._authority_checker = PermissionChecker(AUTHORITY_FEATURE_ID, level)
        self._authority_read_checker = PermissionChecker(
            AUTHORITY_FEATURE_ID, FeatureAccessLevel.READ_ONLY,
        )

    async def __call__(
        self,
        request: Request,
        db=Depends(get_db),
        user_details=Depends(get_user_details_from_sdk),
        auth_manager=Depends(get_auth_manager),
    ) -> None:
        await self._check(request, db, user_details, auth_manager, self.load_owner(request, db))

    async def _check(self, request: Request, db, user_details, auth_manager, owner) -> None:
        if _is_authority_row(owner):
            # An unreadable relation answers as an unknown row (404), as an asset does.
            try:
                await self._authority_read_checker(request, user_details, auth_manager)
            except HTTPException as denied:
                if denied.status_code != status.HTTP_403_FORBIDDEN:
                    raise
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=self.not_found)
            if self.level != FeatureAccessLevel.READ_ONLY:
                await self._authority_checker(request, user_details, auth_manager)
            return
        if not _is_asset_row(owner):
            await self._domain_checker(request, user_details, auth_manager)
            return
        if self.level != FeatureAccessLevel.READ_ONLY:
            try:
                # The write rule decides first, so its role resolution alone grants the write.
                await _ensure_asset(
                    request, db, user_details, auth_manager, owner[1], self.level,
                    require_asset=False,
                )
                return
            except HTTPException as denied:
                if denied.status_code != status.HTTP_403_FORBIDDEN:
                    raise
                write_denied = denied
        try:
            await _ensure_asset(
                request, db, user_details, auth_manager, owner[1], FeatureAccessLevel.READ_ONLY,
                require_asset=False,
            )
        except HTTPException as denied:
            if denied.status_code != status.HTTP_403_FORBIDDEN:
                raise
            await self._domain_checker(request, user_details, auth_manager)
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=self.not_found)
        if self.level != FeatureAccessLevel.READ_ONLY:
            raise write_denied


def rich_text_permission(level: FeatureAccessLevel) -> RowMetadataPermission:
    return RowMetadataPermission(_rich_text_owner, level, "Rich text not found")


def link_permission(level: FeatureAccessLevel) -> RowMetadataPermission:
    return RowMetadataPermission(_link_owner, level, "Link not found")


def document_permission(level: FeatureAccessLevel) -> RowMetadataPermission:
    return RowMetadataPermission(_document_owner, level, "Document not found")


class CostItemPermission(RowMetadataPermission):
    """``RowMetadataPermission`` for ``/cost-items/{id}``: the owner is read with the
    costs routes' manager (``get_costs_manager``), the one the route itself uses."""

    def __init__(self, level: FeatureAccessLevel):
        super().__init__(None, level, "Cost item not found")

    async def __call__(
        self,
        request: Request,
        db=Depends(get_db),
        user_details=Depends(get_user_details_from_sdk),
        auth_manager=Depends(get_auth_manager),
        costs_manager: CostsManager = Depends(get_costs_manager),
    ) -> None:
        owner = costs_manager.get_owner(db, id=request.path_params['id'])
        await self._check(request, db, user_details, auth_manager, owner)


def cost_item_permission(level: FeatureAccessLevel) -> RowMetadataPermission:
    return CostItemPermission(level)
