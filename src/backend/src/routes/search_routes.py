from typing import List, Dict, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from src.controller.search_manager import SearchManager
# Import the search interfaces
from src.common.search_interfaces import SearchableAsset, SearchIndexItem
# Import Permission Checker class (not the non-existent getter)
from src.common.authorization import PermissionChecker, resolve_effective_permissions
# Import correct dependencies using Annotated types from dependencies.py
from src.common.dependencies import (
    CurrentUserDep, 
    AuthorizationManagerDep,
    SettingsManagerDep,
    AuditManagerDep,
    AuditCurrentUserDep,
    DBSessionDep,
)

# Configure logging
from src.common.logging import get_logger
logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Search"])

# --- Manager Dependency ---
# Remove unused global variable
# _search_manager_instance: Optional[SearchManager] = None

async def get_search_manager(
    request: Request # Inject Request object
) -> SearchManager:
    """Dependency to retrieve the SearchManager singleton instance from app.state."""
    search_manager = getattr(request.app.state, 'search_manager', None)
    if search_manager is None:
        # This should not happen if startup was successful
        logger.critical("SearchManager instance not found in app.state!")
        raise HTTPException(status_code=500, detail="Search service is not available.")
    return search_manager

# --- Routes ---
@router.get("/search", response_model=List[SearchIndexItem])
async def search_items(
    search_term: str,
    request: Request,
    # Reorder parameters: non-defaults first
    auth_manager: AuthorizationManagerDep,
    current_user: CurrentUserDep,
    settings_manager: SettingsManagerDep,
    types: Optional[str] = None,
    manager: SearchManager = Depends(get_search_manager),
) -> List[SearchIndexItem]:
    """Search across indexed items, filtered by user permissions.

    ``types`` (optional, comma-separated index types, e.g. ``data-product``) keeps only items
    of those types; it is applied to the candidates before the candidate limit, and the
    per-item permission filter still runs on what is left.
    """
    if not search_term:
        raise HTTPException(status_code=400, detail="Query parameter (search_term) is required")
    wanted_types = None
    if types is not None:
        wanted_types = [t.strip() for t in types.split(",") if t.strip()]
        known = manager.known_types()
        unknown = sorted(t for t in wanted_types if t not in known)
        if not wanted_types or unknown:
            raise HTTPException(status_code=400, detail={
                "code": "search_unknown_type",
                "message": "Unknown search type",
                "params": {"types": unknown or [types]},
            })
    try:
        # The same permissions every check uses: applied role override, else groups,
        # email and team roles (#1245)
        effective_permissions = await resolve_effective_permissions(
            current_user.email, current_user.groups or [], request, auth_manager,
            user_username=current_user.username,
        )
        # In a worker thread: hybrid search may embed the query via a remote endpoint (#1061).
        results = await run_in_threadpool(
            manager.search, search_term, auth_manager, current_user,
            effective_permissions=effective_permissions,
            types=wanted_types,
        )
        return results
    except Exception as e:
        logger.exception(f"Error during search for query '{search_term}': {e}")
        raise HTTPException(status_code=500, detail="Search failed")

@router.post("/search/rebuild-index", status_code=202)
async def rebuild_search_index(
    request: Request,
    db: DBSessionDep,
    audit_manager: AuditManagerDep,
    current_user: AuditCurrentUserDep,
    manager: SearchManager = Depends(get_search_manager)
):
    """Triggers a rebuild of the search index."""
    try:
        # In a real app, this might be a background task
        manager.build_index()
        
        audit_manager.log_action(
            db=db,
            username=current_user.username if current_user else 'unknown',
            ip_address=request.client.host if request.client else None,
            feature='search',
            action='REBUILD_INDEX',
            success=True,
            details={}
        )
        
        return {"message": "Search index rebuild initiated."}
    except Exception as e:
        logger.exception(f"Error during index rebuild: {e}")
        raise HTTPException(status_code=500, detail="Index rebuild failed")

# --- Register Function ---
# Removed unused function argument `app` as it's not needed for `register_routes`
def register_routes(app):
    app.include_router(router)
    logger.info("Search routes registered")
