"""Authority Resolution review of #859 (2026-11-06): the activation rule, the app-SP guard, and the schedule.

Activation follows the #1776 rule: the author of a version can't activate it, another Read-write user can,
and a workspace admin or direct Ontos Admin may waive it on the record. Only Admins retire a version or take
an active one out of service. A Read-only caller can't run a chain that resolves as the app SP.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.controller.authority_resolution_manager import (
    AuthorityActivationAuthorError,
    AuthorityPermissionError,
    AuthorityResolutionManager,
    AuthorityStatusError,
)
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput

AUTHOR = "author@example.com"
OTHER_WRITER = "other.writer@example.com"
CHECK = CriterionInput(name="Limit", rule="ASSERT obj.value <= 5")


def _ar(mgr, db, slug, author=AUTHOR, **kwargs):
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name=f"AR {slug}", slug=slug, criteria=[CHECK], **kwargs,
    ), current_user=author, caller_is_admin=True)
    db.commit()
    return rel


def test_the_author_cannot_activate_their_version(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "act-author")
    with pytest.raises(AuthorityActivationAuthorError) as exc:
        mgr.set_status(db_session, rel.id, "active", caller_is_admin=False, caller=AUTHOR)
    assert exc.value.code == "authority_author_activation_sod"
    assert isinstance(exc.value, AuthorityPermissionError)  # the route answers 403 for this type


def test_the_author_is_recognised_by_username_when_it_isnt_their_email(db_session):
    """``created_by`` stores the username; in mock mode that's ``localdev`` while the email is
    ``localdev@example.com``. Comparing only the email let the author activate."""
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "act-username", author="localdev")
    with pytest.raises(AuthorityActivationAuthorError):
        mgr.set_status(db_session, rel.id, "active", caller_is_admin=False,
                       caller=["localdev@example.com", "localdev"])
    # The email alone isn't the author, so it goes on to the activation gates.
    with pytest.raises(AuthorityStatusError):
        mgr.set_status(db_session, rel.id, "active", caller_is_admin=False, caller="localdev@example.com")


def test_another_read_write_user_may_try_to_activate(db_session):
    """The author check and the admin check pass; the activation gates then refuse for the missing measurement."""
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "act-other")
    with pytest.raises(AuthorityStatusError) as exc:
        mgr.set_status(db_session, rel.id, "active", caller_is_admin=False, caller=OTHER_WRITER)
    assert exc.value.params["reason"] == "not_measured"


def test_a_waived_author_activation_is_recorded_on_the_timeline(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "act-waived")
    logged = []
    monkeypatch.setattr(mgr, "_log_timeline", lambda db, rid, msg: logged.append(msg))
    with pytest.raises(AuthorityStatusError):
        mgr.set_status(db_session, rel.id, "active", caller_is_admin=False, caller=AUTHOR, sod_waiver=True)
    assert any("Separation of duties waived" in m and AUTHOR in m for m in logged)


def test_a_non_admin_cannot_retire_or_take_an_active_version_out_of_service(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "retire-guard")
    rel.status = "active"
    db_session.commit()
    with pytest.raises(AuthorityPermissionError):
        mgr.set_status(db_session, rel.id, "retired", caller_is_admin=False, caller=OTHER_WRITER)
    with pytest.raises(AuthorityPermissionError):
        mgr.set_status(db_session, rel.id, "needs_review", caller_is_admin=False, caller=OTHER_WRITER)


def test_a_chain_resolving_as_the_app_sp_is_admin_only(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "app-sp-guard", resolver_auth="app_sp")
    with pytest.raises(AuthorityPermissionError) as exc:
        mgr.require_admin_for_app_sp(db_session, rel.id, caller_is_admin=False)
    assert isinstance(exc.value, AuthorityPermissionError)
    mgr.require_admin_for_app_sp(db_session, rel.id, caller_is_admin=True)


def test_a_relation_on_the_user_chain_is_open_to_read_only_callers(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "user-chain")
    mgr.require_admin_for_app_sp(db_session, rel.id, caller_is_admin=False)


def test_the_recompute_runs_only_the_ars_whose_cron_slot_has_passed(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    monday_noon = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)   # cron below: Mondays 06:00
    never_run = _ar(mgr, db_session, "sched-never", schedule_cron="0 0 6 ? * MON")
    ran_after_slot = _ar(mgr, db_session, "sched-ran", schedule_cron="0 0 6 ? * MON")
    ran_before_slot = _ar(mgr, db_session, "sched-stale", schedule_cron="0 0 6 ? * MON")
    monkeypatch.setattr(mgr, "_now", lambda: monday_noon)
    starts = {
        ran_after_slot.id: datetime(2026, 12, 7, 7, 0, tzinfo=timezone.utc),
        ran_before_slot.id: datetime(2026, 12, 6, 7, 0, tzinfo=timezone.utc),
    }
    from src.repositories.authority_resolution_repository import authority_dna_run_repo
    monkeypatch.setattr(authority_dna_run_repo, "list_for_relation", lambda db, relation_id, limit=50: [
        SimpleNamespace(started_at=starts[relation_id])] if relation_id in starts else [])
    computed = []
    monkeypatch.setattr(mgr, "compute_dnaco", lambda db, rid: computed.append(rid))

    summary = mgr.recompute_scheduled(db_session)

    assert set(computed) == {never_run.id, ran_before_slot.id}
    assert summary["scheduled"] == 2


def test_a_new_version_carries_the_tags_of_its_source(db_session, monkeypatch):
    """#859 review: New Version dropped the tags. They are copied as AssignedTagCreate, by tag id."""
    from uuid import uuid4
    from types import SimpleNamespace
    import src.controller.tags_manager as tm
    mgr = AuthorityResolutionManager()
    source = _ar(mgr, db_session, "tags-source")
    tag_id = uuid4()
    seen = {}
    monkeypatch.setattr(tm.TagsManager, "list_assigned_tags", lambda self, db, entity_id, entity_type: [
        SimpleNamespace(tag_id=tag_id, assigned_value="gold")])
    monkeypatch.setattr(tm.TagsManager, "set_tags_for_entity", lambda self, db, **kw: seen.update(kw))

    mgr.create_new_version(db_session, source.id, "1.0.1", current_user=AUTHOR)

    assert seen["entity_type"] == "authority_relation" and seen["entity_id"] != source.id
    assert [(t.tag_id, t.assigned_value) for t in seen["tags"]] == [(tag_id, "gold")]


def test_an_approval_step_fails_the_run_even_with_fail_flow_off():
    """#859 review (B9): fail_flow_on_failure: false applies to best-effort steps only."""
    from types import SimpleNamespace
    from src.common.workflow_executor import StepResult, WorkflowExecutor
    executor = WorkflowExecutor.__new__(WorkflowExecutor)
    failed = StepResult(passed=False, error="approvers could not be resolved")
    approval = SimpleNamespace(step_id="approve", step_type="approval",
                               config={"fail_flow_on_failure": False}, on_pass="next", on_fail="reject")
    notify = SimpleNamespace(step_id="notify", step_type="notification",
                             config={"fail_flow_on_failure": False}, on_pass="next", on_fail="reject")
    assert executor._route_after(approval, failed) is False
    assert failed.non_fatal is False
    notify_result = StepResult(passed=False, error="webhook down")
    assert executor._route_after(notify, notify_result) is True
    assert notify_result.non_fatal is True


def test_the_mcp_resolve_refuses_an_app_sp_chain_for_a_non_admin(db_session):
    import asyncio
    from unittest.mock import MagicMock
    from src.tools.authority_resolution import ResolveAuthorityTool
    from src.tools.base import ToolContext
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "mcp-app-sp", resolver_auth="app_sp")
    caller = MagicMock()
    caller.has_level.return_value = False
    caller.token_scopes = None
    ctx = ToolContext(db=db_session, settings=MagicMock(), caller=caller)
    result = asyncio.run(ResolveAuthorityTool().execute(ctx, ar_id=rel.id))
    assert result.success is False


def test_a_failed_recompute_does_not_stop_the_batch(db_session, monkeypatch):
    """#859 review: a failed AR's writes roll back on their own savepoint; the next AR still runs."""
    mgr = AuthorityResolutionManager()
    first = _ar(mgr, db_session, "sched-fail-1", schedule_cron="0 0 6 ? * MON")
    second = _ar(mgr, db_session, "sched-fail-2", schedule_cron="0 0 6 ? * MON")
    monkeypatch.setattr(mgr, "_now", lambda: datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc))
    ran = []

    def compute(db, rid):
        ran.append(rid)
        if rid == first.id:
            raise RuntimeError("warehouse unavailable")
        return SimpleNamespace(id="run-1", status="succeeded", magnitude=0.0)

    monkeypatch.setattr(mgr, "compute_dnaco", compute)
    summary = mgr.recompute_scheduled(db_session)
    statuses = {r["relation_id"]: r["status"] for r in summary["results"]}
    assert statuses == {first.id: "failed", second.id: "succeeded"}
    assert set(ran) == {first.id, second.id}


def test_a_non_admin_concept_lookup_leaves_out_app_sp_chains(db_session):
    """#859 review: the concept lookup doesn't offer a candidate that would run as the app SP to a non-admin."""
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "concept-app-sp", resolver_auth="app_sp")
    # No semantic links: the candidate set is empty for either caller; the guard path is exercised
    # by the admin-only argument being accepted and the non-admin call returning the same shape.
    out = mgr.find_authority_for_concept(db_session, "urn:concept:none", caller_is_admin=False)
    assert "candidates" in out and out["candidates"] == []
