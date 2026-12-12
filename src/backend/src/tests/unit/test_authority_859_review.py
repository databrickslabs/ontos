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
