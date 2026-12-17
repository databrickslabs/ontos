"""API routes for maturity levels management and evaluation."""
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.dependencies import CurrentUserDep, DBSessionDep
from src.common.authorization import PermissionChecker
from src.common.features import FeatureAccessLevel
from src.routes.data_contracts_routes import readable_contract
from src.routes.data_product_routes import readable_product
from src.models.maturity import (
    AssetDefaultsLoadResult,
    MaturityLevelCreate,
    MaturityLevelRead,
    MaturityLevelUpdate,
    MaturityLevelReorder,
    MaturityGateCreate,
    MaturityGateRead,
    MaturityReport,
    MaturitySnapshotRead,
)
from src.repositories.maturity_repository import maturity_repo
from src.common.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Maturity Levels"])
SETTINGS_FEATURE_ID = "settings"
DP_FEATURE_ID = "data-products"
DC_FEATURE_ID = "data-contracts"
AR_FEATURE_ID = "authority-resolution"


class MaturityGateLlmCheckError(CodedValueError):
    """A maturity gate on a policy whose rule uses LLM_CHECK."""

    code = 'maturity_gate_policy_uses_llm_check'


# ---------------------------------------------------------------------------
# Helper: map DB gate to read model with policy name
# ---------------------------------------------------------------------------

def _gate_to_read(gate) -> MaturityGateRead:
    policy_name = None
    policy_rule = None
    if gate.compliance_policy:
        policy_name = gate.compliance_policy.name
        policy_rule = gate.compliance_policy.rule
    return MaturityGateRead(
        id=gate.id,
        maturity_level_id=gate.maturity_level_id,
        compliance_policy_id=gate.compliance_policy_id,
        compliance_policy_name=policy_name,
        compliance_policy_rule=policy_rule,
        required=gate.required,
        display_order=gate.display_order,
        created_at=gate.created_at,
    )


def _level_to_read(level) -> MaturityLevelRead:
    return MaturityLevelRead(
        id=level.id,
        level_order=level.level_order,
        name=level.name,
        description=level.description,
        icon=level.icon,
        color=level.color,
        entity_type=level.entity_type,
        gates=[_gate_to_read(g) for g in (level.gates or [])],
        created_at=level.created_at,
        updated_at=level.updated_at,
    )


# ===================================================================
# Admin CRUD for Maturity Levels
# ===================================================================

@router.get("/maturity-levels", response_model=List[MaturityLevelRead])
async def list_maturity_levels(
    db: DBSessionDep,
    entity_type: Optional[str] = None,
):
    """List all maturity levels, optionally filtered by entity_type."""
    levels = maturity_repo.get_all_ordered(db, entity_type=entity_type)
    return [_level_to_read(l) for l in levels]


@router.post(
    "/maturity-levels",
    response_model=MaturityLevelRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_maturity_level(
    body: MaturityLevelCreate,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(SETTINGS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Create a new maturity level. Admin only."""
    existing = maturity_repo.get_by_order(db, body.level_order, body.entity_type)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A maturity level with order {body.level_order} already exists for entity_type '{body.entity_type}'.",
        )
    try:
        level = maturity_repo.create(
            db,
            name=body.name,
            level_order=body.level_order,
            entity_type=body.entity_type,
            description=body.description,
            icon=body.icon,
            color=body.color,
        )
        db.commit()
        db.refresh(level)
        return _level_to_read(level)
    except Exception as e:
        db.rollback()
        logger.error(f"Error creating maturity level: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create maturity level")


@router.post("/maturity-levels/asset-defaults", response_model=AssetDefaultsLoadResult)
async def load_asset_default_levels(
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(SETTINGS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Load the default maturity ladder for table and view assets. Admin only.

    Optional: nothing is loaded at startup. ``created`` is 0 and nothing changes
    when a level with entity type ``Asset`` exists already.
    """
    try:
        created = maturity_repo.seed_asset_defaults(db)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error("Error loading the default asset maturity levels: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load the default asset levels")
    levels = maturity_repo.get_all_ordered(db, entity_type="Asset")
    return AssetDefaultsLoadResult(
        created=len(created), levels=[_level_to_read(l) for l in levels],
    )


@router.put("/maturity-levels/reorder", response_model=List[MaturityLevelRead])
async def reorder_maturity_levels(
    body: MaturityLevelReorder,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(SETTINGS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Bulk reorder maturity levels. Admin only."""
    order_map = {item["id"]: item["level_order"] for item in body.levels}
    try:
        result = maturity_repo.reorder(db, order_map=order_map)
        db.commit()
        return [_level_to_read(l) for l in result]
    except Exception as e:
        db.rollback()
        logger.error(f"Error reordering maturity levels: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to reorder maturity levels")


@router.put("/maturity-levels/{level_id}", response_model=MaturityLevelRead)
async def update_maturity_level(
    level_id: UUID,
    body: MaturityLevelUpdate,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(SETTINGS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Update a maturity level. Admin only."""
    db_obj = maturity_repo.get_by_id(db, level_id)
    if not db_obj:
        raise HTTPException(status_code=404, detail="Maturity level not found")

    update_data = body.model_dump(exclude_unset=True)
    if not update_data:
        return _level_to_read(db_obj)

    if "level_order" in update_data or "entity_type" in update_data:
        # Moving a level to another entity type can collide with that type's order too
        et = update_data.get("entity_type", db_obj.entity_type)
        order = update_data.get("level_order", db_obj.level_order)
        existing = maturity_repo.get_by_order(db, order, et)
        if existing and existing.id != level_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Order {order} is already taken for entity_type '{et}'.",
            )

    try:
        updated = maturity_repo.update(db, db_obj=db_obj, update_data=update_data)
        db.commit()
        db.refresh(updated)
        return _level_to_read(updated)
    except Exception as e:
        db.rollback()
        logger.error(f"Error updating maturity level: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update maturity level")


@router.delete("/maturity-levels/{level_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_maturity_level(
    level_id: UUID,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(SETTINGS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Delete a maturity level. Blocked if snapshots reference it."""
    db_obj = maturity_repo.get_by_id(db, level_id)
    if not db_obj:
        raise HTTPException(status_code=404, detail="Maturity level not found")

    ref_count = maturity_repo.count_snapshots_for_level(
        db, db_obj.level_order, db_obj.entity_type,
    )
    if ref_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot delete: {ref_count} snapshot(s) reference level order {db_obj.level_order}.",
        )

    try:
        maturity_repo.delete(db, db_obj=db_obj)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Error deleting maturity level: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete maturity level")


# ===================================================================
# Gate Management
# ===================================================================

@router.post(
    "/maturity-levels/{level_id}/gates",
    response_model=MaturityGateRead,
    status_code=status.HTTP_201_CREATED,
)
async def add_gate(
    level_id: UUID,
    body: MaturityGateCreate,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(SETTINGS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Add a compliance policy gate to a maturity level. Admin only."""
    level = maturity_repo.get_by_id(db, level_id)
    if not level:
        raise HTTPException(status_code=404, detail="Maturity level not found")

    from src.db_models.compliance import CompliancePolicyDb
    policy = db.get(CompliancePolicyDb, body.compliance_policy_id)
    if not policy:
        raise HTTPException(status_code=404, detail="Compliance policy not found")
    from src.controller.compliance_manager import rule_uses_llm_check
    if rule_uses_llm_check(policy.rule):
        # Gates evaluate the rule without a model: LLM_CHECK would fail every entity
        error = MaturityGateLlmCheckError(
            "This policy uses LLM_CHECK, which is only evaluated in compliance runs; "
            "a maturity gate would fail every entity",
        )
        raise HTTPException(status_code=422, detail=str(error)) from error

    try:
        gate = maturity_repo.add_gate(
            db,
            maturity_level_id=level_id,
            compliance_policy_id=body.compliance_policy_id,
            required=body.required,
            display_order=body.display_order,
        )
        db.commit()
        db.refresh(gate)
        return _gate_to_read(gate)
    except Exception as e:
        db.rollback()
        logger.error(f"Error adding gate: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to add gate")


@router.delete(
    "/maturity-levels/{level_id}/gates/{gate_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_gate(
    level_id: UUID,
    gate_id: UUID,
    db: DBSessionDep,
    _: bool = Depends(PermissionChecker(SETTINGS_FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Remove a gate from a maturity level. Admin only."""
    gate = maturity_repo.get_gate_by_id(db, gate_id)
    if not gate or gate.maturity_level_id != level_id:
        raise HTTPException(status_code=404, detail="Gate not found on this level")

    try:
        maturity_repo.remove_gate(db, db_obj=gate)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Error removing gate: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to remove gate")


# ===================================================================
# Evaluation Endpoints
# ===================================================================

def _get_evaluator(request: Request):
    from src.common.run_identity import RunIdentity
    from src.controller.maturity_evaluator import MaturityEvaluator
    evaluator = getattr(request.app.state, "maturity_evaluator", None)
    if not evaluator:
        # The requesting user's token reads the UC table behind an asset, so an
        # evaluation shows (and stores) only what they can read. Built lazily.
        evaluator = MaturityEvaluator(run_identity=RunIdentity.for_request(request))
    return evaluator


@router.get(
    "/data-products/{product_id}/maturity",
    response_model=MaturityReport,
    dependencies=[
        Depends(PermissionChecker(DP_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
        Depends(readable_product),  # the same read rule as the product page
    ],
)
def get_product_maturity(product_id: str, db: DBSessionDep, request: Request):
    """Get current maturity assessment for a data product."""
    evaluator = _get_evaluator(request)
    report = evaluator.evaluate(db, entity_type="DataProduct", entity_id=product_id)
    if not report:
        raise HTTPException(status_code=404, detail=f"Data product {product_id} not found")
    return report


@router.post(
    "/data-products/{product_id}/maturity/evaluate",
    response_model=MaturityReport,
    dependencies=[
        Depends(PermissionChecker(DP_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
        Depends(readable_product),  # the same read rule as the product page
    ],
)
def evaluate_product_maturity(product_id: str, db: DBSessionDep, request: Request):
    """Force re-evaluate maturity for a data product."""
    evaluator = _get_evaluator(request)
    report = evaluator.evaluate(db, entity_type="DataProduct", entity_id=product_id, persist=True)
    if not report:
        raise HTTPException(status_code=404, detail=f"Data product {product_id} not found")
    return report


@router.get(
    "/data-products/{product_id}/maturity/history",
    response_model=List[MaturitySnapshotRead],
    dependencies=[
        Depends(PermissionChecker(DP_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
        Depends(readable_product),  # the same read rule as the product page
    ],
)
def get_product_maturity_history(product_id: str, db: DBSessionDep, limit: int = 50):
    """Get maturity evaluation history for a data product."""
    return maturity_repo.list_snapshots(db, entity_type="DataProduct", entity_id=product_id, limit=limit)


@router.get(
    "/data-contracts/{contract_id}/maturity",
    response_model=MaturityReport,
    dependencies=[
        Depends(PermissionChecker(DC_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
        Depends(readable_contract),  # the same read rule as the contract list
    ],
)
def get_contract_maturity(contract_id: str, db: DBSessionDep, request: Request):
    """Get current maturity assessment for a data contract."""
    evaluator = _get_evaluator(request)
    report = evaluator.evaluate(db, entity_type="DataContract", entity_id=contract_id)
    if not report:
        raise HTTPException(status_code=404, detail=f"Data contract {contract_id} not found")
    return report


@router.post(
    "/data-contracts/{contract_id}/maturity/evaluate",
    response_model=MaturityReport,
    dependencies=[
        Depends(PermissionChecker(DC_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
        Depends(readable_contract),  # the same read rule as the contract list
    ],
)
def evaluate_contract_maturity(contract_id: str, db: DBSessionDep, request: Request):
    """Force re-evaluate maturity for a data contract."""
    evaluator = _get_evaluator(request)
    report = evaluator.evaluate(db, entity_type="DataContract", entity_id=contract_id, persist=True)
    if not report:
        raise HTTPException(status_code=404, detail=f"Data contract {contract_id} not found")
    return report


@router.get(
    "/data-contracts/{contract_id}/maturity/history",
    response_model=List[MaturitySnapshotRead],
    dependencies=[
        Depends(PermissionChecker(DC_FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
        Depends(readable_contract),  # the same read rule as the contract list
    ],
)
def get_contract_maturity_history(contract_id: str, db: DBSessionDep, limit: int = 50):
    """Get maturity evaluation history for a data contract."""
    return maturity_repo.list_snapshots(db, entity_type="DataContract", entity_id=contract_id, limit=limit)


# --- Authority Relations (ARF) ---

@router.get(
    "/authority/relations/{relation_id}/maturity",
    response_model=MaturityReport,
    dependencies=[Depends(PermissionChecker(AR_FEATURE_ID, FeatureAccessLevel.READ_ONLY))],
)
def get_authority_maturity(relation_id: str, db: DBSessionDep, request: Request):
    """Get current maturity assessment for an Authority Relation."""
    maturity_repo.seed_authority_defaults(db)  # idempotent; self-heals if startup seed didn't run
    evaluator = _get_evaluator(request)
    report = evaluator.evaluate(db, entity_type="AuthorityRelation", entity_id=relation_id)
    if not report:
        raise HTTPException(status_code=404, detail=f"Authority Relation {relation_id} not found")
    return report


@router.post(
    "/authority/relations/{relation_id}/maturity/evaluate",
    response_model=MaturityReport,
    dependencies=[Depends(PermissionChecker(AR_FEATURE_ID, FeatureAccessLevel.READ_WRITE))],
)
def evaluate_authority_maturity(relation_id: str, db: DBSessionDep, request: Request):
    """Force re-evaluate maturity for an Authority Relation."""
    maturity_repo.seed_authority_defaults(db)  # idempotent; self-heals if startup seed didn't run
    evaluator = _get_evaluator(request)
    report = evaluator.evaluate(db, entity_type="AuthorityRelation", entity_id=relation_id, persist=True)
    if not report:
        raise HTTPException(status_code=404, detail=f"Authority Relation {relation_id} not found")
    return report


@router.get(
    "/authority/relations/{relation_id}/maturity/history",
    response_model=List[MaturitySnapshotRead],
    dependencies=[Depends(PermissionChecker(AR_FEATURE_ID, FeatureAccessLevel.READ_ONLY))],
)
def get_authority_maturity_history(relation_id: str, db: DBSessionDep, limit: int = 50):
    """Get maturity evaluation history for an Authority Relation."""
    return maturity_repo.list_snapshots(db, entity_type="AuthorityRelation", entity_id=relation_id, limit=limit)


def _evaluate_asset(request: Request, db: Session, asset_id: UUID, *,
                    persist: bool, user_email=None):
    from src.controller.entity_dict_builder import UnsupportedMaturityAssetTypeError

    evaluator = _get_evaluator(request)
    try:
        report = evaluator.evaluate(
            db, entity_type="Asset", entity_id=str(asset_id), persist=persist,
            evaluated_by=user_email,
        )
    except UnsupportedMaturityAssetTypeError as e:
        # The coded handler sends {code, message, params}
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    if not report:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
    return report


@router.get("/assets/{asset_id}/maturity", response_model=MaturityReport)
def get_asset_maturity(
    asset_id: UUID, db: DBSessionDep, request: Request, current_user: CurrentUserDep,
):
    """Get the current maturity assessment for a table or view asset.

    Computed on the spot and not stored: a GET writes nothing and fires no trigger.
    Readable by the users who may read the asset. 400
    ``maturity_asset_type_unsupported`` for other asset types.
    """
    from src.routes.assets_routes import _ensure_asset_readable, assets_manager
    _ensure_asset_readable(request, db, current_user, assets_manager, asset_id)
    return _evaluate_asset(request, db, asset_id, persist=False, user_email=current_user.email)


@router.post("/assets/{asset_id}/maturity/evaluate", response_model=MaturityReport)
def evaluate_asset_maturity(
    asset_id: UUID, db: DBSessionDep, request: Request, current_user: CurrentUserDep,
):
    """Force re-evaluate maturity for a table or view asset and store a snapshot."""
    from src.routes.assets_routes import _ensure_asset_readable, assets_manager
    _ensure_asset_readable(request, db, current_user, assets_manager, asset_id)
    return _evaluate_asset(request, db, asset_id, persist=True, user_email=current_user.email)


@router.get("/assets/{asset_id}/maturity/history", response_model=List[MaturitySnapshotRead])
def get_asset_maturity_history(
    asset_id: UUID, db: DBSessionDep, request: Request, current_user: CurrentUserDep,
    limit: int = 50,
):
    """Get maturity evaluation history for an asset.

    A snapshot's level and gate results come from the Unity Catalog read of
    whoever ran that evaluation. So a snapshot evaluated against a UC table is
    returned only to a reader whose own UC read of that table succeeds now (their
    token, as an evaluation reads it), also after the asset stops pointing to it or
    points to another table. Snapshots that don't record their table are gated by
    the table the asset points to now. Any failure hides the snapshot.
    """
    from src.common.run_identity import RunIdentity
    from src.controller.entity_dict_builder import (
        SNAPSHOT_UC_TABLE_UNKNOWN, snapshot_uc_table, uc_table_name, uc_table_name_readable,
    )
    from src.db_models.assets import AssetDb
    from src.routes.assets_routes import _ensure_asset_readable, assets_manager
    _ensure_asset_readable(request, db, current_user, assets_manager, asset_id)
    asset = db.get(AssetDb, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail=f"Asset {asset_id} not found")
    current = uc_table_name(asset.platform, asset.location)
    get_client = RunIdentity.for_request(request).workspace_client
    readable: dict = {}

    def visible(snapshot) -> bool:
        table = snapshot_uc_table(snapshot.gate_results_json, current)
        if table is SNAPSHOT_UC_TABLE_UNKNOWN:
            return False
        if table not in readable:
            # One UC read per table, with the viewer's token
            readable[table] = uc_table_name_readable(
                table, get_client, asset_id=str(asset_id),
            )
        return readable[table]

    snapshots = maturity_repo.list_snapshots(
        db, entity_type="Asset", entity_id=str(asset_id), limit=limit,
    )
    return [s for s in snapshots if visible(s)]


# ===================================================================
# Registration
# ===================================================================

def register_routes(app):
    from src.routes.maturity_bulk_routes import router as bulk_router
    from src.routes.maturity_scorecard_routes import router as scorecard_router

    app.include_router(router)
    app.include_router(bulk_router)
    app.include_router(scorecard_router)
    logger.info("Maturity routes registered")
