"""Who may read and change the notes, links, documents and cost items of an entity.

Every entity kind is gated by the feature that owns it (``METADATA_ENTITY_FEATURES``,
``COST_ENTITY_FEATURES``; issues #960, #1089): a note on a data product needs
``data-products``, one on a contract ``data-contracts``, and so on. Shared library
rows (``entity_id`` ``__shared__``) keep ``data-domains``, whatever page they were
created on. No entity-scoped route accepts ``__shared__`` as the entity id (400
``shared_scope_not_allowed``): the library is served by ``/metadata/shared...``.
For an asset (``entity_type == "asset"``) the asset's own rules apply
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

Every other entity type gets a ``PermissionChecker`` check on its own feature, and
attaching a row also needs read access to the row's feature. Both checks are
dependencies, so they run before the request body and the query are validated.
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
from src.controller.metadata_manager import SHARED_ENTITY_ID, SharedScopeNotAllowedError
from src.models.metadata import METADATA_ENTITY_FEATURES

# The shared library's feature (and the check for a row id that matches no row).
METADATA_FEATURE_ID = "data-domains"
# An Authority Relation's notes, links and documents follow its own feature (#1773): reading needs
# READ_ONLY, changing needs READ_WRITE. Scoped to that entity type; the other kinds keep their features.
AUTHORITY_ENTITY_TYPE = "authority_relation"
AUTHORITY_FEATURE_ID = "authority-resolution"
ASSET_ENTITY_TYPE = "asset"
_ASSETS_WRITE_CHECKER = PermissionChecker(ASSETS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)
# The entity types the notes, links, documents and costs routes serve: the request
# models' types and the entity pages that show the metadata panel.
ENTITY_TYPES = frozenset(METADATA_ENTITY_FEATURES)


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


def _ensure_supported_entity_type(entity_type: Optional[str], entity_types=ENTITY_TYPES) -> None:
    """Refuse (422) a type outside ``entity_types``, including another casing of one.

    Rows are stored and filtered under the exact type, so ``Asset`` would be a
    separate namespace that the asset rules don't cover.
    """
    if entity_type not in entity_types:
        _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY, EntityTypeNotSupportedError(
            f"Unsupported entity type '{entity_type}'.", entityType=str(entity_type),
        ))


def _row_feature(owner) -> str:
    """The feature that authorizes a stored row that isn't an asset's.

    Library rows (``entity_id`` ``__shared__``) are the shared library's
    (``data-domains``); others belong to their entity kind's feature. A stored
    type outside the map (legacy rows) keeps ``data-domains``.
    """
    entity_type, entity_id = owner
    if entity_id == SHARED_ENTITY_ID:
        return METADATA_FEATURE_ID
    return METADATA_ENTITY_FEATURES.get(entity_type, METADATA_FEATURE_ID)


def _refuse_shared_entity_id(entity_id: Optional[str]) -> None:
    """Entity-scoped routes never address the shared library (``__shared__``).

    Its rows are stored under that id with the type of the page they were
    created on: a list, merged view, upload or attach on ``(kind, __shared__)``
    would read or write library rows under the kind's feature.
    """
    if entity_id == SHARED_ENTITY_ID:
        _refuse(status.HTTP_400_BAD_REQUEST, SharedScopeNotAllowedError(
            "Shared library records are served by the shared metadata routes.",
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


def is_asset_entity_type(entity_type: Optional[str]) -> bool:
    """Whether a stored or requested entity type means an asset, whatever its case."""
    return _is_asset(entity_type)


def ensure_asset_entity_readable(request: Request, db, user_details, entity_id: Optional[str]) -> None:
    """403 ``asset_read_denied`` unless the user may read the asset ``entity_id``.

    The answer the asset's notes, links and documents give (``_ensure_asset``), for
    the other routes that serve data of an asset by its id (its tags). An id that
    is no asset id is readable only by a user who reads every asset.
    """
    if not _asset_readable(request, db, user_details, entity_id):
        _read_denied()


def readable_row_filter(request: Request, db, user_details) -> Callable[[str, str], bool]:
    """``(entity_type, entity_id) -> bool``: may the user read a row stored on that entity?

    For the rows attached to an entity (merged metadata): a row that belongs to
    an asset is kept only when the user may read that asset, and a row of another
    entity only when the user may read that entity kind's feature. The attach
    check doesn't cover rows attached before it, or access revoked since. Shared
    library rows are kept: attaching one needs library read access, and the
    attached row is then part of the entity. One lookup per asset or feature and
    request.
    """
    readable = {}
    features = {}

    def can_read(entity_type: str, entity_id: str) -> bool:
        if entity_id == SHARED_ENTITY_ID:
            return True
        if not _is_asset_row((entity_type, entity_id)):
            feature = _row_feature((entity_type, entity_id))
            if feature not in features:
                features[feature] = user_has_feature(
                    request, user_details, feature, FeatureAccessLevel.READ_ONLY,
                )
            return features[feature]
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


async def _ensure_attached_row_readable(request: Request, db, user_details, auth_manager) -> None:
    """The row to attach must exist and be readable by the caller.

    An unknown row and a row of an unreadable asset are the same 404
    ``metadata_row_not_found``, as on the routes by row id: a row id doesn't
    tell whether it belongs to an unreadable asset. Any other row needs read
    access to its feature (``_row_feature``: the shared library's
    ``data-domains``, or the feature of the entity it belongs to), else 403.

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
    ):
        # An attachment must point at a row the caller may read.
        _refuse(status.HTTP_404_NOT_FOUND, MetadataRowNotFoundError(
            f"No {asset_type} has the id '{row_id}'.", kind=asset_type, rowId=str(row_id),
        ))
    if not _is_asset_row(owner):
        await PermissionChecker(_row_feature(owner), FeatureAccessLevel.READ_ONLY)(
            request, user_details, auth_manager,
        )


class EntityMetadataPermission:
    """Dependency for the routes with ``{entity_type}`` in the path.

    ``entity_id`` is read from the path (costs) or the query (metadata).

    ``features``: entity kind -> feature that authorizes it (the metadata
    kinds by default; the costs routes pass ``COST_ENTITY_FEATURES``). A kind
    outside it is refused (422 ``entity_type_not_supported``).

    ``contract_ids_need_domains`` (merged metadata): the route also returns
    the inheritable metadata of the contracts in ``contract_ids``, which the
    asset rules don't cover, so a request that names contracts still needs
    the ``data-domains`` check.

    ``attaching`` (attach route): the row to attach is picked by id from the
    shared library or another entity, which only ``data-domains`` READ may
    read, and merged metadata then returns it to every reader of the asset.
    Attaching to an asset also needs ``data-domains`` READ, and attaching to
    any entity needs read access to the attached row (``_row_feature``).
    """

    def __init__(
        self, level: FeatureAccessLevel, *, features=None,
        contract_ids_need_domains: bool = False, attaching: bool = False,
    ):
        self.level = level
        self.features = dict(features if features is not None else METADATA_ENTITY_FEATURES)
        self.contract_ids_need_domains = contract_ids_need_domains
        self.attaching = attaching
        self._domain_checker = PermissionChecker(METADATA_FEATURE_ID, level)
        self._domain_read_checker = PermissionChecker(
            METADATA_FEATURE_ID, FeatureAccessLevel.READ_ONLY,
        )

    async def __call__(
        self,
        request: Request,
        db=Depends(get_db),
        user_details=Depends(get_user_details_from_sdk),
        auth_manager=Depends(get_auth_manager),
    ) -> None:
        entity_type = request.path_params.get('entity_type')
        _ensure_supported_entity_type(entity_type, self.features)
        entity_id = request.path_params.get('entity_id') or request.query_params.get('entity_id')
        _refuse_shared_entity_id(entity_id)
        if entity_type != ASSET_ENTITY_TYPE:
            await PermissionChecker(self.features[entity_type], self.level)(
                request, user_details, auth_manager,
            )
            # Merged metadata of a relation also returns its contracts' inheritable metadata (#1773).
            contract_ids = (request.query_params.get('contract_ids') or '').split(',')
            if (self.contract_ids_need_domains and entity_type == AUTHORITY_ENTITY_TYPE
                    and any(cid.strip() for cid in contract_ids)):
                await self._domain_checker(request, user_details, auth_manager)
            if self.attaching:
                await _ensure_attached_row_readable(request, db, user_details, auth_manager)
            return
        await _ensure_asset(
            request, db, user_details, auth_manager, entity_id, self.level, require_asset=True,
        )
        contract_ids = (request.query_params.get('contract_ids') or '').split(',')
        if self.contract_ids_need_domains and any(cid.strip() for cid in contract_ids):
            await self._domain_checker(request, user_details, auth_manager)
        if self.attaching:
            await self._domain_read_checker(request, user_details, auth_manager)
            await _ensure_attached_row_readable(request, db, user_details, auth_manager)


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


def _is_authority_relation_row(owner) -> bool:
    """A stored row of an Authority Relation (not the shared library's)."""
    return owner is not None and owner[0] == AUTHORITY_ENTITY_TYPE and owner[1] != SHARED_ENTITY_ID


class RowMetadataPermission:
    """Dependency for the routes that address a row by its id (``/rich-texts/{id}``, ...).

    The stored row is read to learn its entity (``load_owner`` returns
    ``(entity_type, entity_id)``, or ``None`` when no row has the id). An unknown
    row gets the ``data-domains`` check, and the route answers 404 as before. A
    row that isn't an asset's gets its own feature's check (``_row_feature``). A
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

    async def __call__(
        self,
        request: Request,
        db=Depends(get_db),
        user_details=Depends(get_user_details_from_sdk),
        auth_manager=Depends(get_auth_manager),
    ) -> None:
        await self._check(request, db, user_details, auth_manager, self.load_owner(request, db))

    async def _check(self, request: Request, db, user_details, auth_manager, owner) -> None:
        if owner is None:
            await self._domain_checker(request, user_details, auth_manager)
            return
        if _is_authority_relation_row(owner):
            # An unreadable relation's row answers as an unknown row (404), so the id doesn't
            # say whether the row exists (#1773). A read-only user is refused the change (403).
            try:
                await PermissionChecker(AUTHORITY_FEATURE_ID, FeatureAccessLevel.READ_ONLY)(
                    request, user_details, auth_manager,
                )
            except HTTPException as denied:
                if denied.status_code != status.HTTP_403_FORBIDDEN:
                    raise
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=self.not_found)
            if self.level != FeatureAccessLevel.READ_ONLY:
                await PermissionChecker(AUTHORITY_FEATURE_ID, self.level)(
                    request, user_details, auth_manager,
                )
            return
        if not _is_asset_row(owner):
            await PermissionChecker(_row_feature(owner), self.level)(
                request, user_details, auth_manager,
            )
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
