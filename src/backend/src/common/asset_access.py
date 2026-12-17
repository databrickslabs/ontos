"""Who may read an asset (issue #347), shared by the routes that serve asset data.

Moved out of ``routes/assets_routes.py`` so the metadata and costs routes can
use the same rule without importing the assets routes.
"""
from typing import Optional, Set
from uuid import UUID

from fastapi import HTTPException, Request, status

from src.common.api_errors import CodedValueError
from src.common.authorization import effective_permissions_for_request
from src.common.features import FeatureAccessLevel
from src.common.logging import get_logger

logger = get_logger(__name__)

ASSETS_FEATURE_ID = "assets"


class AssetReadDeniedError(CodedValueError):
    """The user may not read the asset (no ``assets`` READ_WRITE, no linked product)."""

    code = 'asset_read_denied'


class AssetWriteDeniedError(CodedValueError):
    """The user may not change the asset's data (no ``assets`` READ_WRITE)."""

    code = 'asset_write_denied'


class AssetNotFoundError(CodedValueError):
    """No asset has the given id."""

    code = 'asset_not_found'


def get_data_products_manager(request: Request):
    """Pull the DataProductsManager singleton from app.state.

    Returns None when not configured (e.g. early in tests); callers must
    handle that defensively rather than raising — scoping should fail closed
    (i.e. return empty for non-admins) rather than 500.
    """
    return getattr(request.app.state, "data_products_manager", None)


def user_has_feature(
    request: Request, current_user, feature_id: str, level: FeatureAccessLevel
) -> bool:
    """Check whether the current user has ``feature_id`` at ``level``.

    Resolved as ``PermissionChecker`` does (role switcher, groups, roles
    assigned by email, team role overrides), so reads and writes agree.
    Fails closed: any error counts as no.
    """
    try:
        auth_manager = getattr(request.app.state, "authorization_manager", None)
        if not auth_manager or not current_user:
            return False
        effective = effective_permissions_for_request(
            request, current_user.email, current_user.groups or [], auth_manager,
            user_username=current_user.username,
        )
        return auth_manager.has_permission(effective, feature_id, level)
    except Exception:
        logger.exception("Failed to check feature %s for user", feature_id)
        return False


def user_has_assets_feature(request: Request, current_user, level: FeatureAccessLevel) -> bool:
    """Check whether the current user has the ``assets`` feature at ``level``.

    Used for branching: when a Data Consumer lacks the feature, we still
    allow DP-scoped reads of linked assets (issue #347), but block writes.
    """
    return user_has_feature(request, current_user, ASSETS_FEATURE_ID, level)


def ensure_asset_readable(request: Request, db, current_user, manager, asset_id: UUID) -> None:
    """Raise 403 unless the user may read the asset (issue #347).

    Users with ``assets:READ_WRITE`` or higher read every asset; others only
    assets linked (directly or via an OutputPort) to a Data Product they can
    access.
    """
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Authentication required.",
        )

    is_unscoped = user_has_assets_feature(request, current_user, FeatureAccessLevel.READ_WRITE)

    if not is_unscoped:
        dpm = get_data_products_manager(request)
        if dpm is None or not manager.is_asset_accessible(
            db, asset_id=asset_id, data_products_manager=dpm, is_admin=False,
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Asset is not linked to a Data Product accessible to this user.",
            )


def canonical_asset_id(asset_id) -> str:
    """An asset id as the readable sets hold it (``str(UUID)``), whatever case or form
    it was stored or sent in; an id that is no UUID as given."""
    try:
        return str(UUID(str(asset_id)))
    except (TypeError, ValueError):
        return str(asset_id)


def _linked_asset_ids(request: Request, db, manager):
    """Raw ids of the assets linked to a Data Product the user can access (no
    ``assets`` READ_WRITE path); empty when the products manager is missing."""
    dpm = get_data_products_manager(request)
    if dpm is None:
        return []
    return manager.resolve_accessible_asset_ids(db, data_products_manager=dpm, is_admin=False)


def readable_asset_id_set(request: Request, db, current_user, manager) -> Optional[Set[str]]:
    """Ids of the assets the user may read, for filtering a list; ``None`` = every asset.

    The rule of ``ensure_asset_readable``, resolved once for a whole list instead
    of once per asset. Fails closed: no user, no Data Products manager, or a
    failing lookup reads no asset.
    """
    if current_user is None:
        return set()
    if user_has_assets_feature(request, current_user, FeatureAccessLevel.READ_WRITE):
        return None
    if manager is None:
        return set()
    try:
        ids = _linked_asset_ids(request, db, manager)
    except Exception:
        logger.exception("Readable asset lookup failed; leaving the assets out")
        return set()
    return None if ids is None else {str(i) for i in ids}


def readable_asset_ids(request: Request, db, current_user, manager):
    """The ids (as text) of the assets the user may read; ``None`` = every asset.

    The list rule of issue #347 as one set: ``assets:READ_WRITE`` or higher reads all;
    others only the assets linked to a Data Product they can access (none when the
    products manager is missing: fails closed).
    """
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Authentication required.",
        )
    if user_has_assets_feature(request, current_user, FeatureAccessLevel.READ_WRITE):
        return None
    ids = _linked_asset_ids(request, db, manager)
    return {str(i) for i in (ids or [])}
