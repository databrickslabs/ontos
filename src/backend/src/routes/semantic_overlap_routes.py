"""The KPI consistency worklist (#1263, phase 2): detection runs, candidates and decisions.

  POST /api/semantic-overlap/runs                     run the detection (semantic-models write)
  GET  /api/semantic-overlap/runs                     recent runs
  GET  /api/semantic-overlap/runs/{id}                one run
  GET  /api/semantic-overlap/candidates               the worklist (filters, paging)
  GET  /api/semantic-overlap/candidates/{id}          one candidate
  POST /api/semantic-overlap/candidates/{id}/decision one decision
  POST /api/semantic-overlap/candidates/decisions     the same decision on several candidates

Definitions are returned only for metric views the user can read in Unity Catalog (as the
user), as in ``metric_views_routes``. Deprecating a metric view asset also needs write
access to ``assets``.
"""
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from starlette.concurrency import run_in_threadpool

from src.common.api_errors import CodedValueError
from src.common.authorization import PermissionChecker, get_user_details_from_sdk
from src.common.dependencies import CurrentUserDep, DBSessionDep
from src.common.features import FeatureAccessLevel
from src.common.logging import get_logger
from src.common.manager_dependencies import get_auth_manager
from src.controller.metric_view_consistency_manager import MetricViewAssetNotFoundError
from src.controller.semantic_links_manager import SemanticLinksManager
from src.controller.semantic_overlap_manager import (
    CandidateNotFoundError, DecisionInvalidError, DecisionNotAllowedError, RunNotFoundError,
    SemanticOverlapManager,
)
from src.models.semantic_overlap import (
    BatchDecisionRequest, BatchDecisionResult, CandidatePage, CandidateRead, DecisionRequest,
    RunCreate, RunRead,
)
from src.routes import assets_routes
from src.routes.metric_views_routes import _readable_as_user

logger = get_logger(__name__)

router = APIRouter(prefix="/api/semantic-overlap", tags=["Semantic Overlap"])

FEATURE_ID = 'semantic-models'
_READ = PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_ONLY)
_WRITE = PermissionChecker(FEATURE_ID, FeatureAccessLevel.READ_WRITE)
_ASSETS_WRITE = PermissionChecker('assets', FeatureAccessLevel.READ_WRITE)

_STATUS = {
    CandidateNotFoundError: status.HTTP_404_NOT_FOUND,
    RunNotFoundError: status.HTTP_404_NOT_FOUND,
    MetricViewAssetNotFoundError: status.HTTP_404_NOT_FOUND,
    DecisionInvalidError: 422,
    DecisionNotAllowedError: status.HTTP_409_CONFLICT,
}


def _manager(request: Request, db: DBSessionDep) -> SemanticOverlapManager:
    links = SemanticLinksManager(
        db, semantic_models_manager=getattr(request.app.state, 'semantic_models_manager', None))
    return SemanticOverlapManager(
        db, links_manager=links, assets_manager=assets_routes.get_assets_manager(request))


def _http_error(error: CodedValueError) -> HTTPException:
    code = next((_STATUS[c] for c in type(error).__mro__ if c in _STATUS), 400)
    return HTTPException(status_code=code, detail=str(error))


def _failed(what: str, *args) -> HTTPException:
    logger.exception(what, *args)
    return HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                         detail="The request failed")


@router.post("/runs", response_model=RunRead, status_code=status.HTTP_201_CREATED)
def create_run(
    payload: RunCreate, request: Request, db: DBSessionDep, user: CurrentUserDep,
    _: bool = Depends(_WRITE),
):
    """Run the detection now, over the whole catalog or one metric view asset."""
    # Outside the try: a 503 of the assets manager stays a 503
    manager = _manager(request, db)
    try:
        return manager.run_detection(
            triggered_by=getattr(user, 'email', None) or getattr(user, 'username', None),
            asset_id=str(payload.asset_id) if payload.asset_id else None,
        )
    except CodedValueError as e:
        raise _http_error(e) from e
    except Exception:
        raise _failed("Failed to run the KPI consistency detection")


@router.get("/runs", response_model=List[RunRead])
def list_runs(
    request: Request, db: DBSessionDep, limit: int = Query(20, ge=1, le=100),
    _: bool = Depends(_READ),
):
    return _manager(request, db).list_runs(limit)


@router.get("/runs/{run_id}", response_model=RunRead)
def get_run(run_id: UUID, request: Request, db: DBSessionDep, _: bool = Depends(_READ)):
    try:
        return _manager(request, db).get_run(run_id)
    except CodedValueError as e:
        raise _http_error(e) from e


@router.get("/candidates", response_model=CandidatePage)
def list_candidates(
    request: Request, db: DBSessionDep,
    status_filter: Optional[str] = Query(
        None, alias='status', pattern='^(pending|resolved|distinct|dismissed)$'),
    verdict: Optional[str] = Query(None),
    asset_id: Optional[UUID] = Query(None, description="Metric View asset id"),
    search: Optional[str] = Query(None, max_length=200),
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    _: bool = Depends(_READ),
):
    manager = _manager(request, db)
    try:
        return manager.list_candidates(
            _readable_as_user(request), status=status_filter, verdict=verdict,
            asset_id=asset_id, search=search, limit=limit, offset=offset,
        )
    except Exception:
        raise _failed("Failed to list the KPI consistency candidates")


@router.get("/candidates/{candidate_id}", response_model=CandidateRead)
def get_candidate(
    candidate_id: UUID, request: Request, db: DBSessionDep, _: bool = Depends(_READ),
):
    try:
        return _manager(request, db).get_candidate(candidate_id, _readable_as_user(request))
    except CodedValueError as e:
        raise _http_error(e) from e


async def _check_action_permission(request: Request, action: str, user_details) -> None:
    if action == 'deprecate':
        await _ASSETS_WRITE(request, user_details, get_auth_manager(request))


@router.post("/candidates/decisions", response_model=BatchDecisionResult)
async def decide_batch(
    payload: BatchDecisionRequest, request: Request, db: DBSessionDep, user: CurrentUserDep,
    user_details=Depends(get_user_details_from_sdk), _: bool = Depends(_WRITE),
):
    """The same decision on several candidates; the ones that fail come back in ``errors``."""
    await _check_action_permission(request, payload.action, user_details)
    manager = _manager(request, db)
    try:
        # Database and Unity Catalog reads stay off the event loop
        return await run_in_threadpool(
            manager.decide_batch,
            payload, getattr(user, 'email', None) or getattr(user, 'username', None),
            _readable_as_user(request),
        )
    except Exception:
        raise _failed("Failed to apply a batch of KPI consistency decisions")


@router.post("/candidates/{candidate_id}/decision", response_model=CandidateRead)
async def decide(
    candidate_id: UUID, payload: DecisionRequest, request: Request, db: DBSessionDep,
    user: CurrentUserDep, user_details=Depends(get_user_details_from_sdk),
    _: bool = Depends(_WRITE),
):
    """Mark as distinct (reason required), dismiss, link to a canonical concept, deprecate
    the duplicate metric view asset, or reopen. 404 unknown candidate, 422 missing input,
    409 wrong state."""
    await _check_action_permission(request, payload.action, user_details)
    manager = _manager(request, db)
    try:
        return await run_in_threadpool(
            manager.decide,
            candidate_id, payload, getattr(user, 'email', None) or getattr(user, 'username', None),
            _readable_as_user(request),
        )
    except CodedValueError as e:
        raise _http_error(e) from e
    except Exception:
        raise _failed("Failed to apply the decision on candidate %s", candidate_id)


def register_routes(app):
    app.include_router(router)
