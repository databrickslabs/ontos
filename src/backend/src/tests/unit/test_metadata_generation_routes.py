"""Route-level tests for Metadata Generation: run visibility and error mapping.

Route functions are called directly with a mocked manager and a patched
``is_user_feature_admin`` (HTTP clients hit the audit-service 503 in fresh
worktrees). Owners see their runs, feature admins see all, everyone else gets
404 for reads and mutations; manager errors map to the documented statuses
and the audit record carries the outcome.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from src.controller.metadata_generation_manager import (
    ActiveRunLimitError,
    InvalidSelectionError,
    JobNotEnabledError,
    ObjectNotAccessibleError,
    RunFinishedError,
    RunInReviewError,
)
from src.models.metadata_generation import SelectionItem, StartRunRequest
from src.routes import metadata_generation_routes as routes

OWNER = SimpleNamespace(email="owner@x.com", username="owner", groups=[])
OTHER = SimpleNamespace(email="other@x.com", username="other", groups=[])


def _run(user_id="owner@x.com", status="completed"):
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id="run-1", user_id=user_id, status=status, progress_message=None, progress_code=None,
        error=None, error_code=None, error_params=None,
        selection=[{"type": "schema", "fqn": "main.sales"}], options={}, job_run_id="1",
        suggestion_count=0, created_at=now, updated_at=now, started_at=now, completed_at=now,
    )


def _request(manager):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(metadata_generation_manager=manager)),
                           client=SimpleNamespace(host="127.0.0.1"))


def _manager(run=None):
    manager = MagicMock()
    manager.get_run.return_value = run if run is not None else _run()
    manager.refresh_run.side_effect = lambda db, r, **kwargs: r
    manager.cancel_run.side_effect = lambda db, r: r
    manager.counts.return_value = {}
    manager.review_summary.return_value = (0, [], 0)
    manager.list_suggestions.return_value = []
    manager.count_suggestions.return_value = 0
    return manager


USER_WS = object()  # the caller's OBO client


@pytest.fixture(autouse=True)
def obo_client():
    with patch.object(routes, "get_obo_workspace_client", MagicMock(return_value=USER_WS)) as factory:
        yield factory


def _admin(is_admin: bool):
    return patch.object(routes, "is_user_feature_admin", AsyncMock(return_value=is_admin))


@pytest.mark.asyncio
async def test_owner_sees_own_run():
    manager = _manager()
    with _admin(False):
        detail = await routes.get_run("run-1", _request(manager), MagicMock(), db=MagicMock(), current_user=OWNER)
    assert detail.run_id == "run-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["get", "suggestions", "cancel", "delete"])
async def test_non_owner_non_admin_gets_404(call):
    manager = _manager(_run(status="running"))
    request, db = _request(manager), MagicMock()
    with _admin(False), pytest.raises(HTTPException) as exc:
        if call == "get":
            await routes.get_run("run-1", request, MagicMock(), db=db, current_user=OTHER)
        elif call == "suggestions":
            await routes.list_suggestions("run-1", request, db=db, current_user=OTHER, status_filter=None, limit=10, skip=0)
        elif call == "cancel":
            await routes.cancel_run("run-1", request, db=db, audit_manager=MagicMock(), current_user=OTHER)
        else:
            await routes.delete_run("run-1", request, MagicMock(), db=db, audit_manager=MagicMock(), current_user=OTHER)
    assert exc.value.status_code == 404
    manager.cancel_run.assert_not_called()
    manager.delete_run.assert_not_called()


@pytest.mark.asyncio
async def test_admin_can_see_and_cancel_others_runs():
    manager = _manager(_run(status="running"))
    with _admin(True):
        await routes.get_run("run-1", _request(manager), MagicMock(), db=MagicMock(), current_user=OTHER)
        await routes.cancel_run("run-1", _request(manager), db=MagicMock(), audit_manager=MagicMock(), current_user=OTHER)
    manager.cancel_run.assert_called_once()


@pytest.mark.asyncio
async def test_unknown_run_is_404():
    manager = _manager()
    manager.get_run.return_value = None
    with _admin(True), pytest.raises(HTTPException) as exc:
        await routes.get_run("nope", _request(manager), MagicMock(), db=MagicMock(), current_user=OWNER)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("is_admin,expected", [(True, None), (False, "owner@x.com")])
async def test_list_runs_scopes_to_caller_unless_admin(is_admin, expected):
    manager = _manager()
    manager.list_runs.return_value = []
    db = MagicMock()
    with _admin(is_admin):
        await routes.list_runs(_request(manager), db=db, current_user=OWNER, limit=50)
    manager.list_runs.assert_called_once_with(db, expected, limit=50)


@pytest.mark.parametrize("error,status", [
    (ActiveRunLimitError("busy"), 429),
    (InvalidSelectionError("bad name", fqn="main", type="table"), 400),
    (JobNotEnabledError("job not enabled"), 409),
    (ObjectNotAccessibleError("can't read", fqn="secret.hr.salaries", type="table"), 403),
    (ValueError("uncoded refusal"), 400),
    (RuntimeError("boom"), 500),
])
def test_start_run_error_mapping_and_audit(error, status):
    manager = _manager()
    manager.start_run.side_effect = error
    audit = MagicMock()
    body = StartRunRequest(selection=[SelectionItem(type="schema", fqn="main.sales")])
    with pytest.raises(HTTPException) as exc:
        routes.start_run(_request(manager), body, MagicMock(), db=MagicMock(), audit_manager=audit, current_user=OWNER)
    assert exc.value.status_code == status
    assert audit.log_action.call_args.kwargs["success"] is False
    if status == 500:
        assert "boom" not in exc.value.detail  # internals stay in the log
    else:
        # coded_http_exception_handler sends the cause's code and params to the UI
        assert exc.value.__cause__ is error


def test_start_run_success_is_audited():
    manager = _manager()
    manager.start_run.return_value = _run(status="running")
    audit = MagicMock()
    body = StartRunRequest(selection=[SelectionItem(type="schema", fqn="main.sales")])
    resp = routes.start_run(_request(manager), body, MagicMock(), db=MagicMock(), audit_manager=audit, current_user=OWNER)
    assert resp.status == "running"
    assert audit.log_action.call_args.kwargs["success"] is True
    assert audit.log_action.call_args.kwargs["details"]["run_id"] == "run-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["cancel", "delete"])
async def test_cancel_and_delete_conflicts_map_to_409(call):
    manager = _manager(_run(status="running"))
    manager.cancel_run.side_effect = RunFinishedError("already completed", status="completed")
    manager.delete_run.side_effect = RunInReviewError("open review")
    audit = MagicMock()
    with _admin(False), pytest.raises(HTTPException) as exc:
        if call == "cancel":
            await routes.cancel_run("run-1", _request(manager), db=MagicMock(), audit_manager=audit, current_user=OWNER)
        else:
            await routes.delete_run("run-1", _request(manager), MagicMock(), db=MagicMock(), audit_manager=audit, current_user=OWNER)
    assert exc.value.status_code == 409
    assert exc.value.__cause__ is not None and exc.value.__cause__.code.startswith("metadata_generation_run_")
    assert audit.log_action.call_args.kwargs["success"] is False


@pytest.mark.asyncio
async def test_get_run_defers_ingest_to_a_background_task():
    manager = _manager(_run(status="running"))

    def refresh(db, run, defer_ingest=None):
        defer_ingest(run.id)
        return run

    manager.refresh_run.side_effect = refresh
    background_tasks = MagicMock()
    with _admin(False):
        await routes.get_run("run-1", _request(manager), background_tasks, db=MagicMock(), current_user=OWNER)
    manager.make_deferrer.assert_called_once_with(background_tasks.add_task)
    manager.make_deferrer.return_value.assert_called_once_with("run-1")
    manager.ingest_results.assert_not_called()


def test_start_run_hands_ingest_of_finished_runs_to_the_executor():
    manager = _manager()

    def start(db, *, user_id, request, user_workspace_client, defer_ingest):
        defer_ingest("finished-run")
        return _run(status="running")

    manager.start_run.side_effect = start
    background_tasks = MagicMock()
    body = StartRunRequest(selection=[SelectionItem(type="schema", fqn="main.sales")])
    routes.start_run(_request(manager), body, background_tasks, db=MagicMock(), audit_manager=MagicMock(), current_user=OWNER)
    # On the manager's executor: a refused start would never run background tasks
    manager.submit_ingest.assert_called_once_with("finished-run")
    background_tasks.add_task.assert_not_called()


# ----------------------------------------------------------------------
# Review (#1186)
# ----------------------------------------------------------------------
REVIEWER = SimpleNamespace(email="steward@x.com", username="steward", groups=[])


def _suggestion(run_id="run-1"):
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id="s-1", run_id=run_id, kind="description", object_type="column", table_fqn="main.sales.orders",
        column_name="id", base_text=None, proposed_text="Order id", edited_text=None, status="pending",
        review_request_id="rev-1", reviewed_asset_id="a-1", decided_by=None, decided_at=now,
        review_comment=None, applied_by=None, applied_at=None, error=None,
    )


def _review_manager(reviewer="steward@x.com"):
    manager = _manager()
    manager.get_suggestion.return_value = _suggestion()
    manager.get_review_assignees.return_value = ("owner@x.com", reviewer)
    # The reviewers of the reviews that list the suggestion (current or sent back from)
    manager.suggestion_reviewers.return_value = [reviewer] if reviewer else []
    return manager


@pytest.mark.asyncio
async def test_submit_for_review_passes_the_caller_as_requester_and_audits():
    from src.models.metadata_generation import SubmitReviewRequest, SubmitReviewResponse

    manager = _manager()
    manager.create_review_for_run.return_value = SubmitReviewResponse(
        run_id="run-1", review_request_id="rev-1", reviewer_email="steward@x.com", suggestion_count=3,
    )
    audit = MagicMock()
    with _admin(False):
        result = await routes.submit_for_review(
            "run-1", SubmitReviewRequest(reviewer_email="steward@x.com", notes="pls"), _request(manager),
            db=MagicMock(), audit_manager=audit, current_user=OWNER,
        )
    assert result.review_request_id == "rev-1"
    kwargs = manager.create_review_for_run.call_args.kwargs
    assert kwargs == {"requester_email": "owner@x.com", "reviewer_email": "steward@x.com", "notes": "pls"}
    logged = audit.log_action.call_args.kwargs
    assert logged["action"] == "SUBMIT_METADATA_GENERATION_REVIEW" and logged["success"] is True


@pytest.mark.asyncio
async def test_submit_for_review_conflicts_map_to_409_and_others_runs_to_404():
    from src.models.metadata_generation import SubmitReviewRequest

    manager = _manager()
    manager.create_review_for_run.side_effect = ValueError("No pending suggestions left to review")
    with _admin(False), pytest.raises(HTTPException) as exc:
        await routes.submit_for_review("run-1", SubmitReviewRequest(), _request(manager), db=MagicMock(),
                                       audit_manager=MagicMock(), current_user=OWNER)
    assert exc.value.status_code == 409
    with _admin(False), pytest.raises(HTTPException) as exc:
        await routes.submit_for_review("run-1", SubmitReviewRequest(), _request(manager), db=MagicMock(),
                                       audit_manager=MagicMock(), current_user=OTHER)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("user, is_admin, visible", [
    (REVIEWER, False, True),   # the assigned reviewer
    (OWNER, False, True),      # the run's owner
    (OTHER, True, True),       # a feature admin
    (OTHER, False, False),     # anyone else
])
async def test_a_suggestion_is_visible_to_its_reviewer_owner_and_admins(user, is_admin, visible):
    manager = _review_manager()
    call = routes.get_suggestion("run-1", "s-1", _request(manager), db=MagicMock(), current_user=user)
    with _admin(is_admin):
        if visible:
            assert (await call).id == "s-1"
        else:
            with pytest.raises(HTTPException) as exc:
                await call
            assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_a_suggestion_of_another_run_is_404():
    manager = _review_manager()
    manager.get_suggestion.return_value = _suggestion(run_id="run-2")
    with _admin(True), pytest.raises(HTTPException) as exc:
        await routes.get_suggestion("run-1", "s-1", _request(manager), db=MagicMock(), current_user=REVIEWER)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_decisions_are_made_as_the_caller_and_audited():
    from src.models.metadata_generation import SuggestionDecisionBatch, SuggestionDecisionResult

    manager = _review_manager()
    manager.decide.return_value = SuggestionDecisionResult(accepted=1)
    audit = MagicMock()
    batch = SuggestionDecisionBatch(decisions=[{"id": "s-1", "decision": "accept"}])
    with _admin(False):
        result = await routes.decide_suggestions("run-1", batch, _request(manager), db=MagicMock(),
                                                 audit_manager=audit, current_user=REVIEWER)
    assert result.accepted == 1
    assert manager.decide.call_args.kwargs == {"decided_by": "steward@x.com", "is_admin": False}
    logged = audit.log_action.call_args.kwargs
    assert logged["action"] == "DECIDE_METADATA_SUGGESTIONS" and logged["details"]["accepted"] == 1


@pytest.mark.asyncio
async def test_decisions_on_an_unknown_run_are_404():
    from src.models.metadata_generation import SuggestionDecisionBatch

    manager = _review_manager()
    manager.get_run.return_value = None
    batch = SuggestionDecisionBatch(decisions=[{"id": "s-1", "decision": "reject"}])
    with _admin(False), pytest.raises(HTTPException) as exc:
        await routes.decide_suggestions("run-1", batch, _request(manager), db=MagicMock(),
                                        audit_manager=MagicMock(), current_user=REVIEWER)
    assert exc.value.status_code == 404


# ----------------------------------------------------------------------
# Apply
# ----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_owner_applies_approved_suggestions_and_it_is_audited():
    from src.models.metadata_generation import ApplyRequest, ApplyResult

    manager = _manager()
    manager.apply_suggestions.return_value = ApplyResult(applied=2, conflict=1)
    audit = MagicMock()
    with _admin(False):
        result = await routes.apply_suggestions(
            "run-1", ApplyRequest(), _request(manager), db=MagicMock(), audit_manager=audit, current_user=OWNER,
        )
    assert result.applied == 2
    kwargs = manager.apply_suggestions.call_args.kwargs
    assert (kwargs["applied_by"], kwargs["force"]) == ("owner@x.com", False)
    details = audit.log_action.call_args.kwargs["details"]
    assert (details["applied"], details["conflict"], details["source"]) == (2, 1, "manual")


@pytest.mark.asyncio
async def test_only_admins_force_apply():
    from src.models.metadata_generation import ApplyRequest

    manager = _manager()
    audit = MagicMock()
    with _admin(False), pytest.raises(HTTPException) as exc:
        await routes.apply_suggestions(
            "run-1", ApplyRequest(force=True), _request(manager), db=MagicMock(), audit_manager=audit, current_user=OWNER,
        )
    assert exc.value.status_code == 403
    manager.apply_suggestions.assert_not_called()
    assert audit.log_action.call_args.kwargs["success"] is False


@pytest.mark.asyncio
async def test_others_cannot_apply_someone_elses_run():
    from src.models.metadata_generation import ApplyRequest

    manager = _manager()
    with _admin(False), pytest.raises(HTTPException) as exc:
        await routes.apply_suggestions(
            "run-1", ApplyRequest(), _request(manager), db=MagicMock(), audit_manager=MagicMock(), current_user=OTHER,
        )
    assert exc.value.status_code == 404
    manager.apply_suggestions.assert_not_called()


def test_start_run_checks_the_selection_with_the_callers_client(obo_client):
    manager = _manager()
    manager.start_run.return_value = _run(status="running")
    request = _request(manager)
    body = StartRunRequest(selection=[SelectionItem(type="table", fqn="secret.hr.salaries")])
    routes.start_run(request, body, MagicMock(), db=MagicMock(), audit_manager=MagicMock(), current_user=OWNER)
    obo_client.assert_called_once_with(request)
    assert manager.start_run.call_args.kwargs["user_workspace_client"] is USER_WS


@pytest.mark.asyncio
async def test_delete_purges_the_results_after_the_response():
    manager = _manager()
    background_tasks = MagicMock()
    with _admin(False):
        await routes.delete_run("run-1", _request(manager), background_tasks, db=MagicMock(),
                                audit_manager=MagicMock(), current_user=OWNER)
    background_tasks.add_task.assert_called_once_with(manager.purge_results, "run-1")


def test_the_generation_job_gates_the_new_run_button():
    # Non-admins can't read the jobs list; the capabilities endpoint reports this job's install state
    from src.routes.jobs_routes import FEATURE_GATING_WORKFLOW_IDS

    assert "metagen_generate" in FEATURE_GATING_WORKFLOW_IDS


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["list", "suggestions", "delete"])
async def test_database_reads_run_off_the_event_loop(call):
    manager = _manager()
    manager.list_runs.return_value = []
    offloaded = []

    async def fake_threadpool(fn, *args, **kwargs):
        offloaded.append(getattr(fn, "_mock_name", None) or getattr(fn, "__name__", ""))
        return fn(*args, **kwargs)

    request, db = _request(manager), MagicMock()
    with _admin(False), patch.object(routes, "run_in_threadpool", fake_threadpool):
        if call == "list":
            await routes.list_runs(request, db=db, current_user=OWNER, limit=50)
            assert "list_runs" in offloaded
        elif call == "suggestions":
            await routes.list_suggestions("run-1", request, db=db, current_user=OWNER, status_filter=None, limit=10, skip=0)
            assert "list_suggestions" in offloaded
        else:
            await routes.delete_run("run-1", request, MagicMock(), db=db, audit_manager=MagicMock(), current_user=OWNER)
            assert "delete_run" in offloaded
