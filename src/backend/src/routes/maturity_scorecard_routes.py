"""API routes of the maturity scorecard of table and view assets (read-only).

Registered by ``maturity_routes.register_routes``. No new permission feature: a user
counts the assets they may read (``common/asset_access.readable_asset_ids``).
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response

from src.common.asset_access import readable_asset_ids
from src.common.dependencies import CurrentUserDep, DBSessionDep
from src.common.run_identity import RunIdentity
from src.controller import maturity_scorecard as scorecard
from src.models.maturity_scorecard import MaturityScorecard
from src.routes.assets_routes import get_assets_manager

router = APIRouter(prefix="/api/maturity-scorecard", tags=["Maturity Levels"])

SCHEMA_QUERY = Query(None, alias="schema", description="Schema (needs catalog)")


def _filter_or_400(**kwargs) -> scorecard.ScorecardFilter:
    try:
        return scorecard.normalize_filter(**kwargs)
    except scorecard.ScorecardParamError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


def _group_by_or_400(group_by: Optional[str]) -> Optional[str]:
    try:
        return scorecard.validate_group_by(group_by)
    except scorecard.ScorecardParamError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


def _user_key(request: Request, current_user) -> str:
    """Who asks, and as whom: the answers of the app's client (no user token, the
    service principal fallback) are kept apart from the user's own UC answers."""
    who = str(getattr(current_user, "email", None) or getattr(current_user, "username", ""))
    as_user = bool(request.headers.get("x-forwarded-access-token"))
    return f"{'user' if as_user else 'app'}:{who}"


@router.get("/assets", response_model=MaturityScorecard)
def get_asset_scorecard(
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager=Depends(get_assets_manager),
    group_by: Optional[str] = Query(None, description="domain, catalog or schema"),
    domain: Optional[str] = Query(None, description="Domain id"),
    catalog: Optional[str] = Query(None),
    schema_: Optional[str] = SCHEMA_QUERY,
    owner: Optional[str] = Query(None, description="Owner email (active business owner)"),
    asset_type: Optional[str] = Query(None, description="table, view or metric_view"),
    skip: int = Query(0, ge=0),
    limit: int = Query(scorecard.DEFAULT_GROUP_LIMIT, ge=1, le=scorecard.MAX_GROUP_LIMIT),
):
    """Coverage of the latest maturity snapshots, per level, with the top failing gates.

    With ``group_by`` it also returns the same numbers per domain, catalog or schema
    (``skip``/``limit`` page the groups). Counts only the assets the caller may read;
    an asset whose stored snapshot they can't read in Unity Catalog counts as never
    evaluated and adds no gate (the rule of the per-asset history).
    Reads stored snapshots; evaluates nothing.
    """
    flt = _filter_or_400(domain=domain, catalog=catalog, schema_name=schema_, owner=owner,
                         asset_type=asset_type)
    grouping = _group_by_or_400(group_by)
    restrict = readable_asset_ids(request, db, current_user, manager)
    return scorecard.build_scorecard(
        db, flt, get_workspace_client=RunIdentity.for_request(request).workspace_client,
        user_key=_user_key(request, current_user),
        restrict_ids=restrict, group_by=grouping, skip=skip, limit=limit,
    )


@router.get("/assets/export")
def export_asset_scorecard(
    request: Request,
    db: DBSessionDep,
    current_user: CurrentUserDep,
    manager=Depends(get_assets_manager),
    kind: str = Query("breakdown", description="breakdown or work-list"),
    group_by: Optional[str] = Query(None, description="domain, catalog or schema"),
    domain: Optional[str] = Query(None),
    catalog: Optional[str] = Query(None),
    schema_: Optional[str] = SCHEMA_QUERY,
    owner: Optional[str] = Query(None),
    asset_type: Optional[str] = Query(None),
):
    """The breakdown as CSV, with the same filters and read rule as the page."""
    if kind not in scorecard.EXPORT_KINDS:
        error = scorecard.ScorecardParamError("kind is breakdown or work-list.", param="kind")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error
    if kind == "work-list":
        error = scorecard.ScorecardExportKindUnsupportedError(
            "The work list export is not available yet.", kind=kind,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error
    flt = _filter_or_400(domain=domain, catalog=catalog, schema_name=schema_, owner=owner,
                         asset_type=asset_type)
    grouping = _group_by_or_400(group_by)
    restrict = readable_asset_ids(request, db, current_user, manager)
    card = scorecard.build_scorecard(
        db, flt, get_workspace_client=RunIdentity.for_request(request).workspace_client,
        user_key=_user_key(request, current_user),
        restrict_ids=restrict, group_by=grouping, skip=0, limit=10**9, with_gates=False,
    )
    return Response(
        content=scorecard.breakdown_csv(card),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="maturity-scorecard.csv"'},
    )
