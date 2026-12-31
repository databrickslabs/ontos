"""API routes of the Signed Data Product Manifest (alpha, PRD #997).

Permissions reuse the ``data-products`` feature: read-only to read and verify (and the
product page's read rule), read/write plus ownership of the product to seal; revoking a
key is an admin action on ``settings``. Every route
answers ``409 signing_disabled`` while ``MANIFEST_SIGNING_ENABLED`` is off.

The handlers are plain ``def``: the key provider (Databricks Secrets) and Unity Catalog
are read synchronously, so FastAPI runs them in its threadpool, off the event loop.
"""
from typing import Any, List

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from src.common.api_errors import CodedValueError
from src.common.authorization import PermissionChecker
from src.common.config import Settings, get_settings
from src.common.dependencies import (
    AuditCurrentUserDep,
    AuditManagerDep,
    CurrentUserDep,
    DBSessionDep,
)
from src.common.features import FeatureAccessLevel
from src.common.logging import get_logger
from src.common.manager_dependencies import (
    get_data_contracts_manager,
    get_data_products_manager,
)
from src.common.manifest_canonicalization import CanonicalizationError
from src.common.manifest_signing import KeyProviderError
from src.common.workspace_client import get_workspace_client
from src.controller.manifests_manager import ManifestError, ManifestsManager
from src.models.manifests import (
    AttestationRecord,
    KeyList,
    ManifestChain,
    ManifestChainEntry,
    ManifestRecord,
    RevokeKeyRequest,
    SealResult,
    VerifyResult,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Data Product Manifests"])
DATA_PRODUCTS = "data-products"
_READ = Depends(PermissionChecker(DATA_PRODUCTS, FeatureAccessLevel.READ_ONLY))
_WRITE = Depends(PermissionChecker(DATA_PRODUCTS, FeatureAccessLevel.READ_WRITE))
_ADMIN = Depends(PermissionChecker("settings", FeatureAccessLevel.ADMIN))

_STATUS = {
    "signing_disabled": 409,
    "product_not_found": 404,
    "manifest_not_found": 404,
    "key_not_found": 404,
    "key_already_revoked": 409,
    "chain_conflict": 409,
    "contract_not_found": 422,
    "invalid_seal_reason": 422,
}


def get_manifests_manager(request: Request, db: DBSessionDep) -> ManifestsManager:
    """A manager on the request's session, with the app's product and contract managers."""
    settings: Settings = get_settings()
    products = get_data_products_manager(request)
    contracts = get_data_contracts_manager(request)
    # Only the Databricks Secrets key provider needs the workspace client
    return ManifestsManager(
        db, settings, products, contracts,
        workspace_client_factory=lambda: get_workspace_client(settings))


def _fail(e: Exception) -> HTTPException:
    """The coded HTTP error for a manifest failure; the text sent is the code's message."""
    if isinstance(e, ManifestError):
        return HTTPException(status_code=_STATUS.get(e.code, 400), detail=str(e))
    if isinstance(e, CanonicalizationError):
        # Names the offending value's path (for example a float in a custom property)
        return HTTPException(status_code=422, detail=str(e))
    if isinstance(e, KeyProviderError):
        return HTTPException(status_code=503, detail=str(e))
    raise e


def _guard(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except (ManifestError, CanonicalizationError, KeyProviderError) as e:
        raise _fail(e) from e


def _can_read_manifest(request: Request, db: Any, user: Any, product_id: str) -> bool:
    """The caller may read the manifest's product (the product page rule); evidence of a
    deleted product is for data-products admins."""
    from src.common import product_read_rule as rule
    from src.routes.data_product_routes import _caller_can_read_product

    manager = get_data_products_manager(request)
    product = manager.get_product(product_id)
    if product is None:
        return rule.is_product_read_admin(request, user)
    return _caller_can_read_product(request, db, user, manager, product)


def _require_product_owner(request: Request, db: Any, user: Any, product_id: str) -> None:
    """The product write routes' rule: its owners or a data-products admin may seal it.
    A caller who can't read the product gets the 404 of reading it, one who reads it but
    doesn't own it a 403 (as ``request-review``)."""
    from src.routes.data_product_routes import (
        _caller_can_read_product,
        _caller_owns_product_or_denies,
    )

    manager = get_data_products_manager(request)
    product = manager.get_product(product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Data product not found")
    if _caller_owns_product_or_denies(request, db, user, product):
        return
    if not _caller_can_read_product(request, db, user, manager, product):
        raise HTTPException(status_code=404, detail="Data product not found")
    raise HTTPException(status_code=403, detail={
        "code": "not_product_owner",
        "message": "Only the product's owners or an admin can seal it.",
    })


def _readable_manifest(
    manifest_hash: str, request: Request, db: DBSessionDep, current_user: CurrentUserDep,
    manager: ManifestsManager = Depends(get_manifests_manager),
):
    row = _guard(manager.get_manifest, manifest_hash)
    if not _can_read_manifest(request, db, current_user, row.product_id):
        raise HTTPException(status_code=404, detail="Manifest not found")
    return row


@router.post("/data-products/{product_id}/manifests", response_model=SealResult,
             dependencies=[_WRITE])
def seal_product(
    product_id: str, request: Request, response: Response, db: DBSessionDep,
    audit_manager: AuditManagerDep, current_user: AuditCurrentUserDep,
    manager: ManifestsManager = Depends(get_manifests_manager),
):
    """Seal the product's current definition (manual, fail-closed): 200 with the existing
    manifest when its content is unchanged, 201 with the new one otherwise."""
    success, details = False, {"product_id": product_id}
    try:
        _guard(manager.require_enabled)
        _require_product_owner(request, db, current_user, product_id)
        result = _guard(manager.seal, product_id, current_user.username, "manual")
        success = True
        details["manifest_hash"] = result["manifest"].manifest_hash
        details["created"] = result["created"]
        response.status_code = 201 if result["created"] else 200
        return {"manifest": result["manifest"], "created": result["created"]}
    except HTTPException as e:
        details["error"] = e.detail if isinstance(e.detail, str) else "error"
        raise
    finally:
        audit_manager.log_action(
            db=db, username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature=DATA_PRODUCTS, action="SEAL_MANIFEST", success=success, details=details)


@router.get("/data-products/{product_id}/manifests", response_model=ManifestChain,
            dependencies=[_READ])
def get_product_manifests(
    product_id: str, request: Request, db: DBSessionDep, current_user: CurrentUserDep,
    manager: ManifestsManager = Depends(get_manifests_manager),
):
    """The version family's manifest chain, the product's attestations and the signed head
    checkpoint. Versions the caller can't read keep their place in the chain without their
    envelope."""
    _guard(manager.require_enabled)
    if not _can_read_manifest(request, db, current_user, product_id):
        raise HTTPException(status_code=404, detail="Data product not found")
    chain = _guard(manager.get_chain, product_id)
    readable = {product_id: True}
    entries = []
    for row in chain["manifests"]:
        if row.product_id not in readable:
            readable[row.product_id] = _can_read_manifest(
                request, db, current_user, row.product_id)
        entries.append(_chain_entry(row, readable[row.product_id]))
    return {**chain, "manifests": entries}


def _chain_entry(row: Any, readable: bool) -> ManifestChainEntry:
    """The manifest, or only its chain columns for a version the caller can't read (an
    unpublished draft of the family): its envelope carries that version's definition."""
    if readable:
        return ManifestChainEntry.model_validate(row)
    return ManifestChainEntry(
        manifest_hash=row.manifest_hash, product_id=row.product_id, version=row.version,
        sequence=row.sequence, previous_manifest_hash=row.previous_manifest_hash,
        redacted=True)


# Unset members stay out, so a signed list is exactly what was signed
@router.get("/manifests/keys", response_model=KeyList, response_model_exclude_unset=True,
            dependencies=[_READ])
def get_manifest_keys(manager: ManifestsManager = Depends(get_manifests_manager)):
    """The signed public key list (status active, retired or revoked)."""
    return _guard(manager.get_key_list)


@router.post("/manifests/keys/{key_id}/revoke", dependencies=[_ADMIN])
def revoke_manifest_key(
    key_id: str, body: RevokeKeyRequest, request: Request, db: DBSessionDep,
    audit_manager: AuditManagerDep, current_user: AuditCurrentUserDep,
    manager: ManifestsManager = Depends(get_manifests_manager),
):
    """Revoke a signing key (append-only). Revoking the active key stops sealing until a
    new key is provisioned."""
    success = False
    try:
        state = _guard(manager.revoke_key, key_id, body.reason, current_user.username)
        success = True
        return state
    finally:
        audit_manager.log_action(
            db=db, username=current_user.username,
            ip_address=request.client.host if request.client else None,
            feature="settings", action="REVOKE_MANIFEST_KEY", success=success,
            details={"key_id": key_id})


@router.get("/manifests/{manifest_hash}", response_model=ManifestRecord, dependencies=[_READ])
def get_manifest(row: Any = Depends(_readable_manifest)):
    return row


@router.get("/manifests/{manifest_hash}/attestations", response_model=List[AttestationRecord],
            dependencies=[_READ])
def get_manifest_attestations(
    manifest_hash: str, row: Any = Depends(_readable_manifest),
    manager: ManifestsManager = Depends(get_manifests_manager),
):
    return _guard(manager.list_attestations, manifest_hash)


@router.get("/manifests/{manifest_hash}/verify", response_model=VerifyResult,
            dependencies=[_READ])
def verify_manifest(
    manifest_hash: str, live: bool = False, row: Any = Depends(_readable_manifest),
    manager: ManifestsManager = Depends(get_manifests_manager),
):
    """Verify a stored manifest: signature, hashes, chain and key status. With ``live`` it
    also re-reads the product and reports which sections of its definition changed."""
    return _guard(manager.verify, manifest_hash, live)


def register_routes(app):
    app.include_router(router)
    logger.info("Manifest routes registered")
