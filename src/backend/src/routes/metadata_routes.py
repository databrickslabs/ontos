import hashlib
from typing import Annotated, Any, Callable, List, Optional

from src.common.api_errors import CodedValueError
from fastapi import APIRouter, Depends, HTTPException, status, UploadFile, File, Body, Request, Query
from fastapi.responses import StreamingResponse
from fastapi import Response
from sqlalchemy.orm import Session
from pydantic import ValidationError

from src.common.dependencies import DBSessionDep, CurrentUserDep, AuditManagerDep, AuditCurrentUserDep
from src.common.features import FeatureAccessLevel
from src.common.authorization import (
    PermissionChecker, get_user_details_from_sdk, resolve_effective_permissions,
)
from src.common.entity_metadata_access import (
    EntityMetadataPermission, document_permission, link_permission, readable_row_filter,
    rich_text_permission,
)
from src.models.users import UserInfo
from src.common.logging import get_logger
from src.common.file_security import sanitize_filename, sanitize_filename_for_header, is_safe_path_component
from src.controller.metadata_manager import (
    ENTITY_FEATURES, MetadataManager, SHARED_ENTITY_ID, SharedScopeNotAllowedError,
)
from src.common.manager_dependencies import get_metadata_manager
from src.routes.business_lineage_routes import contracts_feature_admin
from src.models.metadata import (
    RichText, RichTextCreate, RichTextUpdate,
    Link, LinkCreate, LinkUpdate,
    Document, DocumentCreate,
    MetadataAttachment, MetadataAttachmentCreate,
    SharedAssetListResponse, MergedMetadataResponse,
    MarkdownImportRequest, MarkdownImportResult,
)
from src.controller.markdown_import_manager import MarkdownImportManager, TARGET_FEATURES
from src.common.api_errors import CodedValueError
from src.common.config import get_settings, Settings
from src.common.workspace_client import (
    get_workspace_client, get_obo_workspace_client, raise_user_token_required,
)
from databricks.sdk import WorkspaceClient

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Metadata"])

# The shared library's feature (/metadata/shared..., the Markdown import), also
# the feature audit entries are logged under. Routes on one entity's metadata
# check the feature of that entity's kind (entity_metadata_access).
FEATURE_ID = "data-domains"


def _storage_segment(entity_id: str) -> str:
    """Volume path segment for an entity id. IRIs (concepts, collections) contain '/', so they're hashed."""
    if is_safe_path_component(entity_id):
        return entity_id
    return "iri-" + hashlib.sha256(entity_id.encode("utf-8")).hexdigest()[:32]


# --- Rich Text ---
@router.post("/entities/{entity_type}/rich-texts", response_model=RichText, status_code=status.HTTP_201_CREATED)
async def create_rich_text(
    entity_type: str,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    request: Request,
    payload: RichTextCreate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(EntityMetadataPermission(FeatureAccessLevel.READ_WRITE)),
):
    try:
        if payload.entity_type != entity_type or payload.entity_id != entity_id:
            raise HTTPException(status_code=400, detail="Entity path does not match body")
        result = manager.create_rich_text(db, data=payload, user_email=current_user.email if current_user else None)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature=FEATURE_ID,
            action='CREATE_RICH_TEXT',
            success=True,
            details={'entity_type': entity_type, 'entity_id': entity_id}
        )
        
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed creating rich text for %s/%s", entity_type, entity_id)
        raise HTTPException(status_code=500, detail="Failed to create rich text")


@router.get("/entities/{entity_type}/rich-texts", response_model=List[RichText])
async def list_rich_texts(
    entity_type: str,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    db: DBSessionDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(EntityMetadataPermission(FeatureAccessLevel.READ_ONLY)),
):
    return manager.list_rich_texts(db, entity_type=entity_type, entity_id=entity_id)


@router.put("/rich-texts/{id}", response_model=RichText)
async def update_rich_text(
    id: str,
    request: Request,
    payload: RichTextUpdate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(rich_text_permission(FeatureAccessLevel.READ_WRITE)),
):
    updated = manager.update_rich_text(db, id=id, data=payload, user_email=current_user.email if current_user else None)
    if not updated:
        raise HTTPException(status_code=404, detail="Rich text not found")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature=FEATURE_ID,
        action='UPDATE_RICH_TEXT',
        success=True,
        details={'rich_text_id': id}
    )
    
    return updated


@router.delete("/rich-texts/{id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rich_text(
    id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(rich_text_permission(FeatureAccessLevel.READ_WRITE)),
):
    ok = manager.delete_rich_text(db, id=id, user_email=current_user.email if current_user else None)
    if not ok:
        raise HTTPException(status_code=404, detail="Rich text not found")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature=FEATURE_ID,
        action='DELETE_RICH_TEXT',
        success=True,
        details={'rich_text_id': id}
    )
    
    return


# --- Links ---
@router.post("/entities/{entity_type}/links", response_model=Link, status_code=status.HTTP_201_CREATED)
async def create_link(
    entity_type: str,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    request: Request,
    payload: LinkCreate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(EntityMetadataPermission(FeatureAccessLevel.READ_WRITE)),
):
    try:
        if payload.entity_type != entity_type or payload.entity_id != entity_id:
            raise HTTPException(status_code=400, detail="Entity path does not match body")
        result = manager.create_link(db, data=payload, user_email=current_user.email if current_user else None)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature=FEATURE_ID,
            action='CREATE_LINK',
            success=True,
            details={'entity_type': entity_type, 'entity_id': entity_id}
        )
        
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed creating link for %s/%s", entity_type, entity_id)
        raise HTTPException(status_code=500, detail="Failed to create link")


@router.get("/entities/{entity_type}/links", response_model=List[Link])
async def list_links(
    entity_type: str,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    db: DBSessionDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(EntityMetadataPermission(FeatureAccessLevel.READ_ONLY)),
):
    return manager.list_links(db, entity_type=entity_type, entity_id=entity_id)


@router.put("/links/{id}", response_model=Link)
async def update_link(
    id: str,
    request: Request,
    payload: LinkUpdate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(link_permission(FeatureAccessLevel.READ_WRITE)),
):
    updated = manager.update_link(db, id=id, data=payload, user_email=current_user.email if current_user else None)
    if not updated:
        raise HTTPException(status_code=404, detail="Link not found")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature=FEATURE_ID,
        action='UPDATE_LINK',
        success=True,
        details={'link_id': id}
    )
    
    return updated


@router.delete("/links/{id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_link(
    id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(link_permission(FeatureAccessLevel.READ_WRITE)),
):
    ok = manager.delete_link(db, id=id, user_email=current_user.email if current_user else None)
    if not ok:
        raise HTTPException(status_code=404, detail="Link not found")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature=FEATURE_ID,
        action='DELETE_LINK',
        success=True,
        details={'link_id': id}
    )
    
    return


# --- Documents ---
@router.post("/entities/{entity_type}/documents", response_model=Document, status_code=status.HTTP_201_CREATED)
async def upload_document(
    entity_type: str,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    title: str = Body(...),
    short_description: Optional[str] = Body(None),
    file: UploadFile = File(...),
    manager: MetadataManager = Depends(get_metadata_manager),
    settings: Settings = Depends(get_settings),
    ws: WorkspaceClient = Depends(get_workspace_client),
    _: None = Depends(EntityMetadataPermission(FeatureAccessLevel.READ_WRITE)),
):
    try:
        # Validate path components to prevent directory traversal. The entity id
        # isn't a path component as such: _storage_segment hashes ids that can't be.
        if not is_safe_path_component(entity_type):
            raise HTTPException(status_code=400, detail="Invalid entity_type or entity_id")

        # Validate the request before touching the volume, so a rejected
        # request never leaves an orphaned file behind.
        try:
            payload = DocumentCreate(
                entity_type=entity_type,
                entity_id=entity_id,
                title=title,
                short_description=short_description,
            )
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=e.errors(include_url=False, include_context=False))
        
        # Ensure volume/path
        base_dir = f"uploads/{entity_type}/{_storage_segment(entity_id)}"
        volume_fs_base = manager.ensure_volume_path(ws, settings, base_dir)

        # Read file content
        content = await file.read()
        
        # SECURITY: Sanitize filename to prevent path traversal and other exploits
        raw_filename = file.filename or "document.bin"
        filename = sanitize_filename(raw_filename, default="document.bin")
        
        content_type = file.content_type
        size_bytes = len(content) if content else 0

        # Upload file bytes to a directory of its own in the UC Volume (filename is now sanitized)
        dest_path = manager.store_document_file(
            ws, volume_fs_base=volume_fs_base, base_dir=base_dir, filename=filename, content=content,
        )

        try:
            result = manager.create_document_record(
                db,
                data=payload,
                filename=filename,
                content_type=content_type,
                size_bytes=size_bytes,
                storage_path=dest_path,
                user_email=current_user.email if current_user else None,
            )
        except Exception:
            # Don't leave the file in the volume, unless its row was stored before the failure
            manager.delete_unreferenced_upload(db, ws, dest_path)
            raise

        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature=FEATURE_ID,
            action='UPLOAD_DOCUMENT',
            success=True,
            details={'entity_type': entity_type, 'entity_id': entity_id, 'filename': filename}
        )
        
        return result
    except HTTPException:
        raise
    except CodedValueError as e:
        # e.g. volume_invalid: the UI shows it translated from the code and params
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception("Failed uploading document for %s/%s", entity_type, entity_id)
        raise HTTPException(status_code=500, detail="Failed to upload document")


@router.get("/entities/{entity_type}/documents", response_model=List[Document])
async def list_documents(
    entity_type: str,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    db: DBSessionDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(EntityMetadataPermission(FeatureAccessLevel.READ_ONLY)),
):
    return manager.list_documents(db, entity_type=entity_type, entity_id=entity_id)


@router.get("/documents/{id}", response_model=Document)
async def get_document(
    id: str,
    db: DBSessionDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(document_permission(FeatureAccessLevel.READ_ONLY)),
):
    doc = manager.get_document(db, id=id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@router.delete("/documents/{id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    id: str,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(document_permission(FeatureAccessLevel.READ_WRITE)),
):
    ok = manager.delete_document(db, id=id, user_email=current_user.email if current_user else None)
    if not ok:
        raise HTTPException(status_code=404, detail="Document not found")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature=FEATURE_ID,
        action='DELETE_DOCUMENT',
        success=True,
        details={'document_id': id}
    )
    
    return


# =========================================================================
# Shared Assets Endpoints
# =========================================================================

@router.get("/metadata/shared", response_model=SharedAssetListResponse)
async def list_shared_assets(
    entity_type: Optional[str] = Query(None, description="Filter by entity type"),
    db: DBSessionDep = None,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_ONLY)),
):
    """List all shared metadata assets."""
    return manager.list_shared_assets(db, entity_type=entity_type)


@router.post("/metadata/shared/rich-texts", response_model=RichText, status_code=status.HTTP_201_CREATED)
async def create_shared_rich_text(
    request: Request,
    payload: RichTextCreate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Create a new shared rich text asset."""
    try:
        result = manager.create_shared_rich_text(db, data=payload, user_email=current_user.email if current_user else None)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature=FEATURE_ID,
            action='CREATE_SHARED_RICH_TEXT',
            success=True,
            details={}
        )
        
        return result
    except Exception as e:
        logger.exception("Failed creating shared rich text")
        raise HTTPException(status_code=500, detail="Failed to create shared rich text")


@router.post("/metadata/shared/links", response_model=Link, status_code=status.HTTP_201_CREATED)
async def create_shared_link(
    request: Request,
    payload: LinkCreate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Create a new shared link asset."""
    try:
        result = manager.create_shared_link(db, data=payload, user_email=current_user.email if current_user else None)
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature=FEATURE_ID,
            action='CREATE_SHARED_LINK',
            success=True,
            details={}
        )
        
        return result
    except Exception as e:
        logger.exception("Failed creating shared link")
        raise HTTPException(status_code=500, detail="Failed to create shared link")


@router.post("/metadata/shared/documents", response_model=Document, status_code=status.HTTP_201_CREATED)
async def upload_shared_document(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    title: str = Body(...),
    short_description: Optional[str] = Body(None),
    level: int = Body(50),
    inheritable: bool = Body(True),
    file: UploadFile = File(...),
    manager: MetadataManager = Depends(get_metadata_manager),
    settings: Settings = Depends(get_settings),
    ws: WorkspaceClient = Depends(get_workspace_client),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Upload a new shared document asset. Stored in shared folder."""
    try:
        # Validate the request before touching the volume, so a rejected
        # request never leaves an orphaned file behind.
        try:
            payload = DocumentCreate(
                entity_type="data_domain",  # Shared assets use a generic type
                entity_id=SHARED_ENTITY_ID,
                title=title,
                short_description=short_description,
                is_shared=True,
                level=level,
                inheritable=inheritable,
            )
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=e.errors(include_url=False, include_context=False))

        # Use shared folder for shared documents
        base_dir = "uploads/__shared__"
        volume_fs_base = manager.ensure_volume_path(ws, settings, base_dir)

        content = await file.read()
        raw_filename = file.filename or "document.bin"
        filename = sanitize_filename(raw_filename, default="document.bin")
        content_type = file.content_type
        size_bytes = len(content) if content else 0

        dest_path = manager.store_document_file(
            ws, volume_fs_base=volume_fs_base, base_dir=base_dir, filename=filename, content=content,
        )

        try:
            result = manager.create_shared_document_record(
                db,
                data=payload,
                filename=filename,
                content_type=content_type,
                size_bytes=size_bytes,
                storage_path=dest_path,
                user_email=current_user.email if current_user else None,
            )
        except Exception:
            # Don't leave the file in the volume, unless its row was stored before the failure
            manager.delete_unreferenced_upload(db, ws, dest_path)
            raise
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature=FEATURE_ID,
            action='UPLOAD_SHARED_DOCUMENT',
            success=True,
            details={'filename': filename}
        )
        
        return result
    except HTTPException:
        raise
    except CodedValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception("Failed uploading shared document")
        raise HTTPException(status_code=500, detail="Failed to upload shared document")


# =========================================================================
# Metadata Attachments Endpoints
# =========================================================================

@router.post("/entities/{entity_type}/attachments", response_model=MetadataAttachment, status_code=status.HTTP_201_CREATED)
async def attach_shared_asset(
    entity_type: str,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    request: Request,
    payload: MetadataAttachmentCreate,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(EntityMetadataPermission(FeatureAccessLevel.READ_WRITE, attaching=True)),
):
    """Attach a shared metadata asset to an entity."""
    try:
        result = manager.attach_shared_asset(
            db, entity_type=entity_type, entity_id=entity_id,
            data=payload, user_email=current_user.email if current_user else None
        )
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature=FEATURE_ID,
            action='ATTACH_SHARED_ASSET',
            success=True,
            details={'entity_type': entity_type, 'entity_id': entity_id}
        )
        
        return result
    except Exception as e:
        logger.exception("Failed attaching shared asset to %s/%s", entity_type, entity_id)
        raise HTTPException(status_code=500, detail="Failed to attach shared asset")


@router.get("/entities/{entity_type}/attachments", response_model=List[MetadataAttachment])
async def list_attachments(
    entity_type: str,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    request: Request,
    db: DBSessionDep,
    user_details=Depends(get_user_details_from_sdk),
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(EntityMetadataPermission(FeatureAccessLevel.READ_ONLY)),
):
    """List all shared asset attachments for an entity."""
    return manager.list_attachments(
        db, entity_type=entity_type, entity_id=entity_id,
        can_read_row=readable_row_filter(request, db, user_details),
    )


@router.delete("/entities/{entity_type}/attachments/{asset_type}/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def detach_shared_asset(
    entity_type: str,
    asset_type: str,
    asset_id: str,
    request: Request,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(EntityMetadataPermission(FeatureAccessLevel.READ_WRITE)),
):
    """Detach a shared metadata asset from an entity."""
    ok = manager.detach_shared_asset(
        db, entity_type=entity_type, entity_id=entity_id,
        asset_type=asset_type, asset_id=asset_id, user_email=current_user.email if current_user else None
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Attachment not found")
    
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature=FEATURE_ID,
        action='DETACH_SHARED_ASSET',
        success=True,
        details={'entity_type': entity_type, 'entity_id': entity_id, 'asset_type': asset_type, 'asset_id': asset_id}
    )
    
    return


# =========================================================================
# Merged Metadata Endpoint (with inheritance)
# =========================================================================

def build_inheritance_source_access(
    request: Request, db, current_user, contracts_admin: bool,
) -> Callable[[str, Any], bool]:
    """Read check for inheritance sources, mirroring the source's own read route.

    Contracts use the lineage contract gate (PRD #442: published, or elevated
    for the version family; never another user's personal draft). Assets use
    the ``GET /api/assets/{id}`` rule: ``assets`` READ_WRITE reads every asset,
    others only assets linked to an accessible Data Product (issue #347).
    The accessible asset set is resolved once per request. Fails closed.
    """
    from src.routes.assets_routes import _get_data_products_manager, _user_has_assets_feature
    from src.routes.business_lineage_routes import build_lineage_access

    contract_access = build_lineage_access(request, db, current_user, contracts_admin)
    asset_ids: List[Optional[set]] = []  # [None] = unrestricted; resolved lazily

    def accessible_asset_ids() -> Optional[set]:
        if not asset_ids:
            ids: Optional[set] = set()
            if current_user is not None:
                if _user_has_assets_feature(request, current_user, FeatureAccessLevel.READ_WRITE):
                    ids = None
                else:
                    assets_mgr = getattr(request.app.state, "assets_manager", None)
                    dpm = _get_data_products_manager(request)
                    if assets_mgr is not None and dpm is not None:
                        found = assets_mgr.resolve_accessible_asset_ids(
                            db, data_products_manager=dpm, is_admin=False,
                        )
                        ids = None if found is None else {str(i) for i in found}
            asset_ids.append(ids)
        return asset_ids[0]

    def can_read(kind: str, row: Any) -> bool:
        if kind == "data_contract":
            return bool(contract_access.can_read_contract(row))
        if kind == "asset":
            allowed = accessible_asset_ids()
            return allowed is None or str(row.id) in allowed
        return False

    return can_read


@router.get("/entities/{entity_type}/metadata/merged", response_model=MergedMetadataResponse)
async def get_merged_metadata(
    entity_type: str,
    entity_id: Annotated[str, Query(min_length=1, description='Entity id (may be an IRI)')],
    request: Request,
    contract_ids: Optional[str] = Query(None, description="Comma-separated contract IDs for inheritance"),
    max_level: Optional[int] = Query(None, ge=0, le=999, description="Maximum inheritance level (defaults to the product's max_level_inheritance, else 99)"),
    db: DBSessionDep = None,
    user_details=Depends(get_user_details_from_sdk),
    current_user: CurrentUserDep = None,
    contracts_admin: bool = Depends(contracts_feature_admin),
    manager: MetadataManager = Depends(get_metadata_manager),
    _: None = Depends(EntityMetadataPermission(
        FeatureAccessLevel.READ_ONLY, contract_ids_need_domains=True,
    )),
):
    """
    Get merged metadata for an entity, including inherited metadata.

    Inheritance sources are resolved server-side: a contract inherits from the
    assets that implement it, a product from its output ports' contracts and
    assets. ``contract_ids`` adds further contracts.
    Only metadata with level <= max_level and inheritable=True will be inherited,
    and only from sources the caller may read (retired sources never count).
    """
    contract_id_list = [cid.strip() for cid in contract_ids.split(",") if cid.strip()] if contract_ids else None
    if SHARED_ENTITY_ID in (contract_id_list or []):
        # The library's rows are stored under this id: they aren't a contract's.
        err = SharedScopeNotAllowedError("Shared library records are served by the shared metadata routes.")
        raise HTTPException(status_code=400, detail=str(err)) from err
    return manager.get_merged_metadata(
        db, entity_type=entity_type, entity_id=entity_id,
        contract_ids=contract_id_list, max_level_inheritance=max_level,
        can_read_row=readable_row_filter(request, db, user_details),
        can_read_source=build_inheritance_source_access(request, db, current_user, contracts_admin),
    )


# =========================================================================
# Markdown import (volume folder -> documents on the entities it names)
# =========================================================================

def _user_workspace_client(request: Request) -> WorkspaceClient:
    """The caller's client: an import reads only files the user can read.

    Never the app's own client, not even where ``get_obo_workspace_client`` would fall
    back to it (ENV=LOCAL, OBO_ALLOW_SP_FALLBACK): a file the app can read but the user
    can't would be copied into the database. A request without the user's token is
    refused (403 ``user_token_required``).
    """
    if not request.headers.get('x-forwarded-access-token'):
        raise_user_token_required()
    return get_obo_workspace_client(request)


async def _writable_target_kinds(
    request: Request, user: UserInfo = Depends(get_user_details_from_sdk),
) -> set:
    """Target kinds the caller may link documents to: Read/Write on the kind's feature."""
    auth_manager = getattr(request.app.state, 'authorization_manager', None)
    if auth_manager is None:
        return set()
    permissions = await resolve_effective_permissions(
        user.email, user.groups, request, user_username=user.username,
    )
    return {
        kind for kind, feature in TARGET_FEATURES.items()
        if auth_manager.has_permission(permissions, feature, FeatureAccessLevel.READ_WRITE)
    }


def _run_markdown_import(
    payload: MarkdownImportRequest, request: Request, db, manager: MetadataManager,
    ws: WorkspaceClient, writable_kinds: set, user_email: Optional[str], *, dry_run: bool,
) -> MarkdownImportResult:
    semantic_models_manager = getattr(request.app.state, 'semantic_models_manager', None)
    importer = MarkdownImportManager(manager, semantic_models_manager=semantic_models_manager)
    try:
        return importer.import_from_volume(
            db, ws, path=payload.path, user_email=user_email,
            writable_kinds=writable_kinds, dry_run=dry_run,
        )
    except CodedValueError as e:
        status_code = {
            'markdown_import_path_not_found': 404,
            'markdown_import_access_denied': 403,
            'markdown_import_in_progress': 409,
        }.get(e.code, 400)
        raise HTTPException(status_code=status_code, detail=str(e)) from e
    except Exception:
        db.rollback()
        logger.exception("Markdown import from a volume failed")
        raise HTTPException(status_code=500, detail="Markdown import failed")


# Plain ``def``: FastAPI runs it in its threadpool, so the volume reads don't
# block the event loop.
@router.post("/metadata/markdown-import/preview", response_model=MarkdownImportResult)
def preview_markdown_import(
    payload: MarkdownImportRequest,
    request: Request,
    db: DBSessionDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    ws: WorkspaceClient = Depends(_user_workspace_client),
    writable_kinds: set = Depends(_writable_target_kinds),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """What importing ``path`` would do, file by file (``dry_run``); nothing is stored."""
    return _run_markdown_import(
        payload, request, db, manager, ws, writable_kinds,
        current_user.email if current_user else None, dry_run=True,
    )


@router.post("/metadata/markdown-import", response_model=MarkdownImportResult)
def import_markdown_from_volume(
    payload: MarkdownImportRequest,
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    ws: WorkspaceClient = Depends(_user_workspace_client),
    writable_kinds: set = Depends(_writable_target_kinds),
    _: bool = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)),
):
    """Import the ``.md`` files of a volume folder as documents on the entities their
    front matter names; a re-run updates only the files that changed."""
    result = _run_markdown_import(
        payload, request, db, manager, ws, writable_kinds,
        current_user.email if current_user else None, dry_run=False,
    )
    audit_manager.log_action(
        db=db,
        username=current_user.username if current_user else 'unknown',
        ip_address=request.client.host if request.client else None,
        feature=FEATURE_ID,
        action='IMPORT_MARKDOWN',
        success=True,
        details={
            'path': result.path, 'added': result.added, 'updated': result.updated,
            'unchanged': result.unchanged, 'unlinked': result.unlinked, 'failed': result.failed,
            'removed': result.removed,
        },
    )
    return result


def register_routes(app):
    app.include_router(router)
    logger.info("Metadata routes registered with prefix /api")


async def _may_read_feature(request: Request, user: UserInfo, feature: str) -> bool:
    auth_manager = getattr(request.app.state, 'authorization_manager', None)
    if auth_manager is None:
        return False
    permissions = await resolve_effective_permissions(
        user.email, user.groups, request, user_username=user.username,
    )
    return auth_manager.has_permission(permissions, feature, FeatureAccessLevel.READ_ONLY)


@router.get("/documents/{id}/content")
async def get_document_content(
    id: str,
    request: Request,
    db: DBSessionDep,
    manager: MetadataManager = Depends(get_metadata_manager),
    user: UserInfo = Depends(get_user_details_from_sdk),
    _: None = Depends(document_permission(FeatureAccessLevel.READ_ONLY)),
):
    doc = manager.get_document(db, id=id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if doc.source_path is not None:
        # Imported Markdown is a copy of a volume file kept in the app: it's
        # served to readers of its entity's feature (as search shows it), not
        # only of data-domains, and never re-read from the volume.
        feature = ENTITY_FEATURES.get(doc.entity_type)
        if feature is None or not await _may_read_feature(request, user, feature):
            raise HTTPException(status_code=403, detail="Document not readable")
        text = manager.get_document_text(db, id=id) or ''
        safe_filename = sanitize_filename_for_header(doc.original_filename, default="document.md")
        return Response(
            content=text.encode('utf-8'),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"inline; filename=\"{safe_filename}\""},
        )
    try:
        # Download file from UC Volumes. SDK returns a DownloadResponse with a generator method `.contents()`.
        # The client is built only here: imported documents don't need it.
        ws = get_workspace_client()
        downloaded = ws.files.download(doc.storage_path)

        # Log shape once to aid debugging if needed
        try:
            logger.debug(f"DownloadResponse type={type(downloaded)} attrs={dir(downloaded)}")
        except Exception:
            pass

        # SECURITY: Sanitize filename for header to prevent header injection
        safe_filename = sanitize_filename_for_header(doc.original_filename, default="document.bin")
        
        media_type = doc.content_type or "application/octet-stream"
        headers = {"Content-Disposition": f"inline; filename=\"{safe_filename}\""}

        # Preferred path: DownloadResponse.contents is a BinaryIO stream we can read in chunks
        try:
            stream = getattr(downloaded, "contents", None)
            if stream is not None and hasattr(stream, "read"):
                def chunk_iter():
                    while True:
                        chunk = stream.read(1024 * 1024)
                        if not chunk:
                            break
                        yield chunk
                media_type = doc.content_type or getattr(downloaded, "content_type", None) or "application/octet-stream"
                headers = {"Content-Disposition": f"inline; filename=\"{safe_filename}\""}
                return StreamingResponse(chunk_iter(), media_type=media_type, headers=headers)
        except Exception:
            pass

        # Fallbacks (safe_filename already defined above)
        media_type = doc.content_type or getattr(downloaded, "content_type", None) or "application/octet-stream"
        headers = {"Content-Disposition": f"inline; filename=\"{safe_filename}\""}

        if hasattr(downloaded, "read"):
            try:
                data = downloaded.read()
                return Response(content=data, media_type=media_type, headers=headers)
            except Exception:
                pass

        if isinstance(downloaded, (bytes, bytearray)):
            return Response(content=bytes(downloaded), media_type=media_type, headers=headers)

        # If all else fails, error with clear message
        raise HTTPException(status_code=500, detail="Unsupported Databricks download response; missing BinaryIO 'contents'")
    except Exception as e:
        logger.exception("Failed streaming document content for document %s", id)
        raise HTTPException(status_code=500, detail="Failed to stream document content")