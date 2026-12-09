"""ARF 1.2.0 beta, author feedback A5: DNA maximum age and policy-reference events (#1294).

A measurement older than the AR's maximum age (its own ``dna_max_age_days``, else the app setting,
90 days) makes an otherwise approved decision conditional on ``remeasure_dna``. Changing a cited
policy reference's validity window, or superseding it with a new version, marks every ACTIVE AR
citing it ``dna_stale``: the status stays active, and a new measurement clears the flag.
"""
from datetime import datetime, timedelta, timezone

import pytest

from src.controller import authority_settings as asettings
from src.controller.authority_policy_manager import AuthorityPolicyManager
from src.controller.authority_resolution_manager import (
    AuthorityPermissionError,
    AuthorityResolutionManager,
    AuthorityStatusError,
    DUTY_REMEASURE_DNA,
    STATUS_ACTIVE,
    VERDICT_APPROVED,
    VERDICT_CONDITIONAL,
)
from src.models.authority_policy import AuthorityPolicyCreate, AuthorityPolicyUpdate, PolicyClause
from src.models.authority_resolution import AuthorityRelationCreate, AuthorityRelationUpdate, CriterionInput

NOW = datetime.now(timezone.utc)


@pytest.fixture
def mgrs():
    return AuthorityResolutionManager(), AuthorityPolicyManager()


def _policy(pm, db, key="POL-FRESH"):
    return pm.create_policy(db, AuthorityPolicyCreate(
        policy_key=key, title=f"{key} policy", summary="Board-approved DoA.",
        valid_from=NOW - timedelta(days=400),
        clauses=[PolicyClause(ref="§7.1", title="Award", text="The CPO may award.")],
    ))


def _active_ar(rm, db, policy, slug, *, max_age=None, measured_days_ago=0):
    """An active AR citing ``policy``, measured ``measured_days_ago`` days ago."""
    kwargs = {"dna_max_age_days": max_age} if max_age is not None else {}
    rel = rm.create_relation(db, AuthorityRelationCreate(
        name=f"AR {slug}", slug=slug,
        authority_policy_id=policy.id if policy else None,
        policy_clause_refs=["§7.1"] if policy else None,
        criteria=[CriterionInput(name="Not blocked", rule="ASSERT TRUE")],
        **kwargs,
    ), caller_is_admin=True)
    db.commit()
    rm.compute_dnaco(db, rel.id, rows=[{"actor_identity": "a"}])
    rel.status = STATUS_ACTIVE
    rel.dna_measured_at = datetime.now(timezone.utc) - timedelta(days=measured_days_ago)
    db.commit()
    return rel


def _resolve(rm, db, rel):
    return rm.resolve(db, rel.slug, {"value": 1}, record=False, require_active=True)


def _remeasure(rm, db, rel):
    rm.compute_dnaco(db, rel.id, rows=[{"actor_identity": "a"}])
    db.commit()


# ------------------------------------------------------------- maximum age

def test_a_fresh_measurement_approves(db_session, mgrs):
    rm, pm = mgrs
    rel = _active_ar(rm, db_session, None, "fresh-ar", measured_days_ago=5)
    out = _resolve(rm, db_session, rel)
    assert out["verdict"] == VERDICT_APPROVED
    assert out["dna_freshness"]["stale"] is False


def test_a_measurement_older_than_the_default_maximum_asks_for_a_remeasure(db_session, mgrs):
    rm, _ = mgrs
    rel = _active_ar(rm, db_session, None, "old-ar", measured_days_ago=100)
    out = _resolve(rm, db_session, rel)
    assert out["verdict"] == VERDICT_CONDITIONAL
    [duty] = out["pending_duties"]
    assert duty["duty"] == DUTY_REMEASURE_DNA
    assert "100 days old" in duty["message"] and "maximum is 90" in duty["message"]
    assert out["dna_freshness"]["stale_by_age"] is True
    assert out["dna_freshness"]["age_days"] == 100


def test_the_ar_maximum_overrides_the_app_setting(db_session, mgrs):
    rm, _ = mgrs
    rel = _active_ar(rm, db_session, None, "override-ar", max_age=200, measured_days_ago=120)
    assert _resolve(rm, db_session, rel)["verdict"] == VERDICT_APPROVED


def test_the_app_setting_is_the_default_maximum(db_session, mgrs):
    rm, _ = mgrs
    asettings.update(db_session, caller_is_admin=True, dna_max_age=30)
    rel = _active_ar(rm, db_session, None, "setting-ar", measured_days_ago=40)
    out = _resolve(rm, db_session, rel)
    assert out["verdict"] == VERDICT_CONDITIONAL
    assert out["dna_freshness"]["max_age_days"] == 30


def test_a_new_measurement_fulfils_the_duty(db_session, mgrs):
    rm, _ = mgrs
    rel = _active_ar(rm, db_session, None, "refresh-ar", measured_days_ago=100)
    assert _resolve(rm, db_session, rel)["verdict"] == VERDICT_CONDITIONAL
    _remeasure(rm, db_session, rel)
    assert _resolve(rm, db_session, rel)["verdict"] == VERDICT_APPROVED


def test_the_maximum_age_is_admin_only(db_session, mgrs):
    rm, _ = mgrs
    rel = _active_ar(rm, db_session, None, "admin-age-ar")
    with pytest.raises(AuthorityPermissionError):
        rm.update_relation(db_session, rel.id, AuthorityRelationUpdate(dna_max_age_days=10), caller_is_admin=False)


def test_the_maximum_age_must_be_a_positive_number_of_days():
    with pytest.raises(ValueError):
        AuthorityRelationUpdate(dna_max_age_days=0)


# ------------------------------------------------------------- policy-reference events

def test_a_changed_validity_window_flags_every_active_citer(db_session, mgrs):
    rm, pm = mgrs
    policy = _policy(pm, db_session)
    rel = _active_ar(rm, db_session, policy, "window-ar")
    assert rel.dna_stale is False
    pm.update_policy(db_session, policy.id, AuthorityPolicyUpdate(valid_to=NOW + timedelta(days=365)))
    db_session.commit()
    db_session.refresh(rel)
    assert rel.dna_stale is True
    assert rel.status == STATUS_ACTIVE  # flagged, not taken out of service
    out = _resolve(rm, db_session, rel)
    assert out["verdict"] == VERDICT_CONDITIONAL
    assert [d["duty"] for d in out["pending_duties"]] == [DUTY_REMEASURE_DNA]
    assert "policy reference changed" in out["pending_duties"][0]["message"]
    assert out["dna_freshness"]["stale_by_policy_change"] is True


def test_a_draft_successor_flags_nothing(db_session, mgrs):
    """Creating a new version is not a change for its citers: the draft is not in effect yet (A5, review 4)."""
    rm, pm = mgrs
    policy = _policy(pm, db_session, key="POL-SUPER-FRESH")
    rel = _active_ar(rm, db_session, policy, "super-fresh-ar")
    pm.create_new_version(db_session, policy.id, "2", change_summary="Raised the limit.")
    db_session.commit()
    db_session.refresh(rel)
    assert rel.dna_stale is False
    assert _resolve(rm, db_session, rel)["verdict"] == VERDICT_APPROVED


def test_a_successor_coming_into_effect_makes_the_citers_re_measure(db_session, mgrs):
    rm, pm = mgrs
    policy = _policy(pm, db_session, key="POL-SUPER-EFF")
    rel = _active_ar(rm, db_session, policy, "super-eff-ar")
    v2 = pm.create_new_version(db_session, policy.id, "2", change_summary="Raised the limit.")
    pm.update_policy(db_session, v2.id, AuthorityPolicyUpdate(valid_from=NOW - timedelta(days=1)))
    db_session.commit()
    db_session.refresh(rel)
    assert rel.dna_stale is True
    assert _resolve(rm, db_session, rel)["verdict"] == VERDICT_CONDITIONAL


def test_the_staleness_is_computed_not_only_the_cached_flag(db_session, mgrs):
    """A change recorded on the reference alone (no flag written) still makes the AR re-measure and refuses activation."""
    rm, pm = mgrs
    policy = _policy(pm, db_session, key="POL-COMPUTED")
    rel = _active_ar(rm, db_session, policy, "computed-ar", measured_days_ago=2)
    policy.definition_changed_at = NOW - timedelta(days=1)
    db_session.commit()
    db_session.refresh(rel)
    assert rel.dna_stale is False
    out = _resolve(rm, db_session, rel)
    assert out["verdict"] == VERDICT_CONDITIONAL
    assert [d["duty"] for d in out["pending_duties"]] == [DUTY_REMEASURE_DNA]
    rel.status = "draft"
    db_session.commit()
    with pytest.raises(AuthorityStatusError) as exc:
        rm._check_activation(db_session, rm.get_relation(db_session, rel.id))
    assert exc.value.params["reason"] == "policy_changed"


def test_a_draft_citing_the_reference_is_not_flagged(db_session, mgrs):
    rm, pm = mgrs
    policy = _policy(pm, db_session, key="POL-DRAFT-FRESH")
    draft = rm.create_relation(db_session, AuthorityRelationCreate(
        name="AR draft", slug="draft-fresh-ar", authority_policy_id=policy.id,
        policy_clause_refs=["§7.1"], criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")],
    ), caller_is_admin=True)
    db_session.commit()
    pm.update_policy(db_session, policy.id, AuthorityPolicyUpdate(valid_to=NOW + timedelta(days=30)))
    db_session.commit()
    db_session.refresh(draft)
    assert draft.dna_stale is False


def test_an_edit_that_keeps_the_window_does_not_flag(db_session, mgrs):
    rm, pm = mgrs
    policy = _policy(pm, db_session, key="POL-TITLE-FRESH")
    rel = _active_ar(rm, db_session, policy, "title-fresh-ar")
    pm.update_policy(db_session, policy.id, AuthorityPolicyUpdate(title="Renamed"))
    db_session.commit()
    db_session.refresh(rel)
    assert rel.dna_stale is False


def test_the_flag_is_on_the_timeline(db_session, mgrs):
    from src.db_models.comments import CommentDb
    rm, pm = mgrs
    policy = _policy(pm, db_session, key="POL-TL-FRESH")
    rel = _active_ar(rm, db_session, policy, "tl-fresh-ar")
    pm.update_policy(db_session, policy.id, AuthorityPolicyUpdate(valid_to=NOW + timedelta(days=60)))
    db_session.commit()
    notes = db_session.query(CommentDb).filter(CommentDb.entity_id == rel.id).all()
    assert any("re-measure the DNA-Coefficient" in (n.comment or "") for n in notes)


def test_a_measurement_clears_the_flag(db_session, mgrs):
    rm, pm = mgrs
    policy = _policy(pm, db_session, key="POL-CLEAR-FRESH")
    rel = _active_ar(rm, db_session, policy, "clear-fresh-ar")
    pm.update_policy(db_session, policy.id, AuthorityPolicyUpdate(valid_to=NOW + timedelta(days=60)))
    db_session.commit()
    _remeasure(rm, db_session, rel)
    db_session.refresh(rel)
    assert rel.dna_stale is False
    assert _resolve(rm, db_session, rel)["verdict"] == VERDICT_APPROVED


@pytest.fixture(autouse=True)
def _basis_gate_off(db_session):
    """These tests check rules and the lifecycle, not the policy basis. The gate is off here; its own
    tests (test_authority_basis_gate.py) set the mode they need."""
    from src.db_models.app_settings import AppSettingDb as _AppSettingDb
    db_session.add(_AppSettingDb(key="authority_basis_enforcement", value="off"))
    db_session.commit()


def test_a_non_admin_may_resend_the_unchanged_maximum_but_not_change_it(db_session, mgrs):
    """The dialog sends every field back: an unchanged Admin-only maximum is not a refusal (A5, G3)."""
    rm, _ = mgrs
    rel = _active_ar(rm, db_session, None, "resend-age-ar", max_age=45)
    rm.update_relation(db_session, rel.id, AuthorityRelationUpdate(dna_max_age_days=45), caller_is_admin=False)
    db_session.commit()
    with pytest.raises(AuthorityPermissionError):
        rm.update_relation(db_session, rel.id, AuthorityRelationUpdate(dna_max_age_days=10), caller_is_admin=False)
