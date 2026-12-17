from __future__ import annotations
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from src.common.dependencies import DBSessionDep, CurrentUserDep, AuditManagerDep, AuditCurrentUserDep
from src.common.features import FeatureAccessLevel
from src.common.authorization import PermissionChecker
from src.common.manager_dependencies import get_auth_manager
from src.controller.authorization_manager import AuthorizationManager
from src.common.logging import get_logger
from src.controller.quality_manager import QualityManager
from src.models.data_products import DataProduct
from src.models.quality import QualityItem, QualityItemCreate, QualityItemUpdate, QualitySummary
from src.routes.data_product_routes import readable_product

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Quality"])

FEATURE_ID = "data-domains"


def get_quality_manager() -> QualityManager:
    return QualityManager()


_PRODUCTS_READ = PermissionChecker("data-products", FeatureAccessLevel.READ_ONLY)
_CONTRACTS_READ = PermissionChecker("data-contracts", FeatureAccessLevel.READ_ONLY)


async def readable_quality_entity(
    entity_type: str,
    entity_id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
) -> None:
    """The read gate of the entity whose quality items are read (#2011) or
    created (#2017). ``readable_quality_item`` runs it for an item's update
    and delete.

    A data product gets the gates of ``GET /api/data-products/{id}``, a data
    contract those of ``GET /api/data-contracts/{id}``: read access to the
    feature (403), then the row's read rule, where a missing entity and one the
    caller can't read answer the same 404. Other entity types are not checked
    here.
    """
    if entity_type == "data_product":
        from src.routes.data_product_routes import get_data_products_manager, readable_product

        await _PRODUCTS_READ(request, current_user, auth_manager)
        readable_product(entity_id, request, db, current_user, get_data_products_manager(request))
    elif entity_type == "data_contract":
        from src.routes.data_contracts_routes import (
            contract_read_scope, get_data_contracts_manager, readable_contract,
        )

        await _CONTRACTS_READ(request, current_user, auth_manager)
        scope = await contract_read_scope(request, db, current_user)
        await readable_contract(entity_id, db, scope, get_data_contracts_manager(request))


_ITEM_NOT_FOUND = "Quality item not found"


async def readable_quality_item(
    id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    auth_manager: AuthorizationManager = Depends(get_auth_manager),
    manager: QualityManager = Depends(get_quality_manager),
) -> str:
    """The read gate of the entity a stored quality item belongs to, for the
    item's update and delete. Returns the item's id in canonical form.

    Loads the item and runs ``readable_quality_entity`` on its stored
    ``entity_type``/``entity_id``. A missing item (or an id that isn't a UUID)
    and an item whose product or contract is missing or can't be read, also for
    lack of read access to its feature, answer the same 404. A refusal doesn't
    tell whether the item exists, and changes nothing. Other entity types are
    not checked here.
    """
    try:
        item_id = str(UUID(id))
    except ValueError:
        raise HTTPException(status_code=404, detail=_ITEM_NOT_FOUND) from None
    item = manager.get(db, id=item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=_ITEM_NOT_FOUND)
    try:
        await readable_quality_entity(
            item.entity_type, item.entity_id, request, db, current_user, auth_manager)
    except HTTPException as e:
        if e.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND):
            raise HTTPException(status_code=404, detail=_ITEM_NOT_FOUND) from None
        raise
    return item_id


# ── CRUD ─────────────────────────────────────────────────────────────────


@router.post(
    "/entities/{entity_type}/{entity_id}/quality-items",
    response_model=QualityItem,
    status_code=status.HTTP_201_CREATED,
)
async def create_quality_item(
    entity_type: str,
    entity_id: str,
    payload: QualityItemCreate,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    audit_manager: AuditManagerDep,
    audit_user: AuditCurrentUserDep,
    manager: QualityManager = Depends(get_quality_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
    __: None = Depends(readable_quality_entity),
):
    success = False
    details = {
        "params": {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "dimension": payload.dimension,
            "source": payload.source,
            "score_percent": payload.score_percent,
        }
    }
    try:
        if payload.entity_type != entity_type or payload.entity_id != entity_id:
            raise HTTPException(status_code=400, detail="Entity path does not match body")
        result = manager.create(db, data=payload, user_email=current_user.email)
        success = True
        details["quality_item_id"] = str(result.id)
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed creating quality item for %s/%s", entity_type, entity_id)
        details["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=500, detail="Failed to create quality item")
    finally:
        audit_manager.log_action(
            db=db,
            username=audit_user.username,
            ip_address=request.client.host if request.client else None,
            feature="quality",
            action="CREATE",
            success=success,
            details=details,
        )


@router.get(
    "/entities/{entity_type}/{entity_id}/quality-items",
    response_model=List[QualityItem],
)
async def list_quality_items(
    entity_type: str,
    entity_id: str,
    limit: Optional[int] = Query(None, ge=1, le=500, description="Max items to return"),
    db: DBSessionDep = None,
    manager: QualityManager = Depends(get_quality_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    __: None = Depends(readable_quality_entity),
):
    return manager.list(db, entity_type=entity_type, entity_id=entity_id, limit=limit)


@router.get(
    "/entities/{entity_type}/{entity_id}/quality-items/summary",
    response_model=QualitySummary,
)
async def summarize_quality_items(
    entity_type: str,
    entity_id: str,
    db: DBSessionDep = None,
    manager: QualityManager = Depends(get_quality_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
    __: None = Depends(readable_quality_entity),
):
    return manager.summarize(db, entity_type=entity_type, entity_id=entity_id)


@router.put("/quality-items/{id}", response_model=QualityItem)
async def update_quality_item(
    id: str,
    payload: QualityItemUpdate,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    audit_manager: AuditManagerDep,
    audit_user: AuditCurrentUserDep,
    manager: QualityManager = Depends(get_quality_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
    item_id: str = Depends(readable_quality_item),
):
    success = False
    details = {"params": {"quality_item_id": id}}
    try:
        updated = manager.update(db, id=item_id, data=payload, user_email=current_user.email)
        if not updated:
            raise HTTPException(status_code=404, detail="Quality item not found")
        success = True
        return updated
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed updating quality item %s", id)
        details["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=500, detail="Failed to update quality item")
    finally:
        audit_manager.log_action(
            db=db,
            username=audit_user.username,
            ip_address=request.client.host if request.client else None,
            feature="quality",
            action="UPDATE",
            success=success,
            details=details,
        )


@router.delete("/quality-items/{id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_quality_item(
    id: str,
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    audit_manager: AuditManagerDep,
    audit_user: AuditCurrentUserDep,
    manager: QualityManager = Depends(get_quality_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
    item_id: str = Depends(readable_quality_item),
):
    success = False
    details = {"params": {"quality_item_id": id}}
    try:
        ok = manager.delete(db, id=item_id, user_email=current_user.email)
        if not ok:
            raise HTTPException(status_code=404, detail="Quality item not found")
        success = True
        return
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed deleting quality item %s", id)
        details["exception"] = {"type": type(e).__name__, "message": str(e)}
        raise HTTPException(status_code=500, detail="Failed to delete quality item")
    finally:
        audit_manager.log_action(
            db=db,
            username=audit_user.username,
            ip_address=request.client.host if request.client else None,
            feature="quality",
            action="DELETE",
            success=success,
            details=details,
        )


# ── Product-level aggregation ────────────────────────────────────────────


@router.get(
    "/data-products/{product_id}/quality-summary",
    response_model=QualitySummary,
    dependencies=[Depends(PermissionChecker("data-products", FeatureAccessLevel.READ_ONLY))],
)
async def product_quality_summary(
    product_id: str,
    db: DBSessionDep,
    # The same read rule, and 404, as the product page. The roll-up uses this
    # product, so the check and the aggregation see the same snapshot.
    product: DataProduct = Depends(readable_product),
    manager: QualityManager = Depends(get_quality_manager),
):
    """Aggregate quality scores from the product itself and its child contracts."""
    try:
        return manager.aggregate_for_product(db, product=product)
    except Exception as e:
        logger.exception("Failed aggregating quality for product %s", product_id)
        raise HTTPException(status_code=500, detail="Failed to aggregate quality summary")


# ── Registration ─────────────────────────────────────────────────────────


def register_routes(app):
    app.include_router(router)
    logger.info("Quality routes registered with prefix /api")
