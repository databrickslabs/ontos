"""Concept alignment suggestions (#2189).

  GET    /api/concept-alignments/concept                 suggestions for one concept
  GET    /api/concept-alignments/collection              suggestions for a collection's concepts
  POST   /api/concept-alignments/accept                  store the typed SKOS link
  POST   /api/concept-alignments/reject                  remember the rejection
  DELETE /api/concept-alignments/accepted                take an accepted link back
  POST   /api/concept-alignments/reset-rejections        suggest rejected pairs again

Errors carry ``detail = {code, message, params}`` so the UI can translate them.

The handlers are plain ``def``: the manager is synchronous (profile build, scoring, SQLAlchemy and
the embedding call to the serving endpoint), so FastAPI runs them in its threadpool instead of
holding the event loop.
"""

from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from src.common.authorization import PermissionChecker
from src.common.dependencies import AuditCurrentUserDep, AuditManagerDep, DBSessionDep
from src.common.features import FeatureAccessLevel
from src.common.logging import get_logger
from src.controller.concept_alignment_manager import (
    COLLECTION_PAGE,
    SUGGESTIONS_PER_CONCEPT,
    AlignmentError,
    ConceptAlignmentManager,
)
from src.models.concept_alignments import (
    AcceptRequest,
    AlignmentDecisionRead,
    CollectionAlignmentResponse,
    ConceptAlignmentResponse,
    RejectRequest,
    ResetRequest,
    ResetResult,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/api/concept-alignments", tags=["Concept Alignments"])

FEATURE_ID = "semantic-models"
READ = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_ONLY))
WRITE = Depends(PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE))


def get_manager(request: Request, db: DBSessionDep) -> ConceptAlignmentManager:
    smm = getattr(request.app.state, "semantic_models_manager", None)
    if smm is None:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "semantic_models_unavailable",
                "message": "Semantic models are not available",
                "params": {},
            },
        )
    return ConceptAlignmentManager(db, smm, getattr(request.app.state, "search_manager", None))


def _http(e: AlignmentError) -> HTTPException:
    return HTTPException(
        status_code=e.status, detail={"code": e.code, "message": e.message, "params": e.params}
    )


def _failed(what: str) -> HTTPException:
    return HTTPException(
        status_code=500,
        detail={"code": "concept_alignment_failed", "message": f"Failed to {what}", "params": {}},
    )


@router.get("/concept", response_model=ConceptAlignmentResponse)
def suggestions_for_concept(
    manager: ConceptAlignmentManager = Depends(get_manager),
    iri: str = Query(..., min_length=1, description="Concept IRI"),
    limit: int = Query(SUGGESTIONS_PER_CONCEPT, ge=1, le=50),
    include_same_collection: bool = Query(False),
    _: bool = READ,
):
    try:
        return manager.suggest_for_concept(
            iri, limit=limit, include_same_collection=include_same_collection
        )
    except AlignmentError as e:
        raise _http(e)
    except Exception:
        logger.error("Failed computing alignment suggestions for %s", iri, exc_info=True)
        raise _failed("compute alignment suggestions")


@router.get("/collection", response_model=CollectionAlignmentResponse)
def suggestions_for_collection(
    manager: ConceptAlignmentManager = Depends(get_manager),
    iri: str = Query(..., min_length=1, description="Collection IRI"),
    offset: int = Query(0, ge=0),
    # One page is scored on one worker thread, with up to one embedding call per concept.
    limit: int = Query(COLLECTION_PAGE, ge=1, le=COLLECTION_PAGE),
    per_concept: int = Query(3, ge=1, le=10),
    include_same_collection: bool = Query(False),
    _: bool = READ,
):
    try:
        return manager.suggest_for_collection(
            iri,
            offset=offset,
            limit=limit,
            per_concept=per_concept,
            include_same_collection=include_same_collection,
        )
    except AlignmentError as e:
        raise _http(e)
    except Exception:
        logger.error("Failed computing alignment suggestions for collection %s", iri, exc_info=True)
        raise _failed("compute alignment suggestions")


def _audited(
    action: str,
    request: Request,
    audit_manager,
    db,
    user,
    details: Dict[str, Any],
    run: Callable[[], Any],
):
    success = False
    try:
        result = run()
        success = True
        return result
    except AlignmentError as e:
        details["error_code"] = e.code
        raise _http(e)
    except HTTPException:
        raise
    except Exception:
        logger.error("Concept alignment %s failed", action, exc_info=True)
        raise _failed(action)
    finally:
        audit_manager.log_action(
            db=db,
            username=user.username if user else "anonymous",
            ip_address=request.client.host if request.client else None,
            feature="concept-alignments",
            action=action.upper(),
            success=success,
            details=details,
        )


@router.post("/accept", response_model=AlignmentDecisionRead)
def accept_alignment(
    payload: AcceptRequest,
    request: Request,
    db: DBSessionDep,
    user: AuditCurrentUserDep,
    audit_manager: AuditManagerDep,
    manager: ConceptAlignmentManager = Depends(get_manager),
    _: bool = WRITE,
):
    return _audited(
        "accept",
        request,
        audit_manager,
        db,
        user,
        {"params": payload.model_dump()},
        lambda: manager.accept(
            payload.source_iri,
            payload.target_iri,
            payload.link_type,
            user.username if user else None,
        ),
    )


@router.post("/reject", response_model=AlignmentDecisionRead)
def reject_alignment(
    payload: RejectRequest,
    request: Request,
    db: DBSessionDep,
    user: AuditCurrentUserDep,
    audit_manager: AuditManagerDep,
    manager: ConceptAlignmentManager = Depends(get_manager),
    _: bool = WRITE,
):
    return _audited(
        "reject",
        request,
        audit_manager,
        db,
        user,
        {"params": payload.model_dump()},
        lambda: manager.reject(
            payload.source_iri, payload.target_iri, payload.note, user.username if user else None
        ),
    )


@router.delete("/accepted", status_code=204)
def remove_accepted_alignment(
    request: Request,
    db: DBSessionDep,
    user: AuditCurrentUserDep,
    audit_manager: AuditManagerDep,
    source_iri: str = Query(..., min_length=1),
    target_iri: str = Query(..., min_length=1),
    manager: ConceptAlignmentManager = Depends(get_manager),
    _: bool = WRITE,
):
    def run() -> None:
        # Raised inside the audited call, so a missing link is not logged as a successful REMOVE.
        if not manager.remove_accepted(source_iri, target_iri):
            raise AlignmentError(
                "alignment_not_found", "No accepted alignment for this pair", {}, 404
            )

    _audited(
        "remove",
        request,
        audit_manager,
        db,
        user,
        {"params": {"source_iri": source_iri, "target_iri": target_iri}},
        run,
    )


@router.post("/reset-rejections", response_model=ResetResult)
def reset_rejections(
    payload: ResetRequest,
    request: Request,
    db: DBSessionDep,
    user: AuditCurrentUserDep,
    audit_manager: AuditManagerDep,
    manager: ConceptAlignmentManager = Depends(get_manager),
    _: bool = WRITE,
):
    n = _audited(
        "reset",
        request,
        audit_manager,
        db,
        user,
        {"params": payload.model_dump()},
        lambda: manager.reset_rejections(payload.concept_iri),
    )
    return ResetResult(removed=n)


def register_routes(app):
    app.include_router(router)
    logger.info("Concept alignment routes registered")
