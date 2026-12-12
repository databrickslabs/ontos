"""ARF 1.2.0 beta, author feedback A1: tunable policy-basis enforcement (#1294).

The app setting ``authority_basis_enforcement`` (off | conditional | strict, default
conditional) and the Admin-only per-AR override decide what a cited policy reference that
is expired, not yet valid or superseded (or no reference at all, under strict) does to a
decision. ``conditional`` never approves outright; ``strict`` refuses with a coded reason; a
recorded exception fulfils the ``confirm_basis_exception`` duty.
"""
from datetime import datetime, timedelta, timezone

import pytest

from src.common import authority_definition as definition
from src.controller import authority_settings as asettings
from src.controller.authority_policy_manager import AuthorityPolicyManager
from src.controller.authority_resolution_manager import (
    AuthorityInvalidError,
    AuthorityPermissionError,
    AuthorityResolutionManager,
    BASIS_EXPIRED,
    BASIS_NOT_YET_VALID,
    BASIS_SUPERSEDED,
    BASIS_UNCITED,
    DUTY_CONFIRM_BASIS_EXCEPTION,
    REASON_BASIS_PREFIX,
    VERDICT_APPROVED,
    VERDICT_CONDITIONAL,
    VERDICT_NO_AUTHORITY,
)
from src.models.authority_policy import AuthorityPolicyCreate, AuthorityPolicyUpdate, PolicyClause
from src.models.authority_resolution import AuthorityRelationCreate, AuthorityRelationUpdate, CriterionInput

NOW = datetime.now(timezone.utc)
PASS_CHECK = [{"name": "Not blocked", "rule": "ASSERT obj.value > -1"}]


@pytest.fixture
def mgrs():
    return AuthorityResolutionManager(), AuthorityPolicyManager()


def _policy(pm, db, *, key="POL-BASIS", start=None, end=None):
    return pm.create_policy(db, AuthorityPolicyCreate(
        policy_key=key, title=f"{key} policy", summary="Board-approved DoA.",
        valid_from=NOW - timedelta(days=30) if start is None else start,
        valid_to=end, clauses=[PolicyClause(ref="§7.1", title="Award", text="The CPO may award.")],
    ))


def _ar(rm, db, policy, *, slug="basis-ar"):
    return rm.create_relation(db, AuthorityRelationCreate(
        name=f"AR {slug}", slug=slug,
        authority_policy_id=policy.id if policy else None,
        policy_clause_refs=["§7.1"] if policy else None,
        criteria=[CriterionInput(**c) for c in PASS_CHECK],
    ))


def _resolve(rm, db, ar, req=None, record=False):
    return rm.resolve(db, ar.slug, req or {"value": 1}, record=record, require_active=False)


def _set_mode(db, mode):
    asettings.update(db, caller_is_admin=True, basis_mode_value=mode)


# ------------------------------------------------------------- the app setting

def test_the_default_mode_is_conditional_and_the_snapshot_says_so(db_session):
    assert asettings.basis_mode(db_session) == "conditional"
    snap = asettings.snapshot(db_session)
    assert snap["authority_basis_enforcement"] == "conditional"
    assert snap["defaults"]["authority_basis_enforcement"] == "conditional"
    assert snap["defaults"]["authority_require_three_functions"] is True
    assert snap["defaults"]["authority_dna_max_age_days"] == 90


def test_only_an_admin_can_change_the_settings(db_session):
    with pytest.raises(asettings.AuthoritySettingPermissionError) as exc:
        asettings.update(db_session, caller_is_admin=False, basis_mode_value="strict")
    assert exc.value.code == "authority_settings_admin_only"
    assert asettings.basis_mode(db_session) == "conditional"


def test_an_unknown_mode_is_refused_with_a_coded_error(db_session):
    with pytest.raises(asettings.AuthoritySettingInvalidError) as exc:
        asettings.update(db_session, caller_is_admin=True, basis_mode_value="lenient")
    assert exc.value.code == "invalid_authority_setting"
    assert exc.value.params["field"] == "authority_basis_enforcement"


# ------------------------------------------------------------- the gate by mode

@pytest.mark.parametrize("mode, expected", [
    ("off", VERDICT_APPROVED),
    ("conditional", VERDICT_CONDITIONAL),
    ("strict", VERDICT_NO_AUTHORITY),
])
def test_an_expired_reference_is_gated_by_the_app_mode(db_session, mgrs, mode, expected):
    rm, pm = mgrs
    _set_mode(db_session, mode)
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW - timedelta(days=10), end=NOW - timedelta(days=1)))
    out = _resolve(rm, db_session, ar)
    assert out["verdict"] == expected
    assert out["basis"]["mode"] == mode
    assert BASIS_EXPIRED in out["basis"]["problems"]


def test_conditional_never_approves_outright_and_names_the_duty(db_session, mgrs):
    rm, pm = mgrs
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW + timedelta(days=2)))
    out = _resolve(rm, db_session, ar)
    assert out["verdict"] == VERDICT_CONDITIONAL
    [duty] = out["pending_duties"]
    assert duty["duty"] == DUTY_CONFIRM_BASIS_EXCEPTION
    assert "not valid yet" in duty["message"]
    assert duty["basis"] == [BASIS_NOT_YET_VALID]


def test_strict_refuses_with_a_coded_reason(db_session, mgrs):
    rm, pm = mgrs
    _set_mode(db_session, "strict")
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW + timedelta(days=2)))
    out = _resolve(rm, db_session, ar)
    assert out["verdict"] == VERDICT_NO_AUTHORITY
    assert out["reason_code"] == REASON_BASIS_PREFIX + BASIS_NOT_YET_VALID
    assert out["pending_duties"] == []


def test_an_uncited_ar_is_conditional_and_strict_refuses_it(db_session, mgrs):
    """Unverified basis never approves outright: conditional asks for a citation or an exception."""
    rm, _ = mgrs
    ar = _ar(rm, db_session, None)
    out = _resolve(rm, db_session, ar)
    assert out["verdict"] == VERDICT_CONDITIONAL
    assert [d["duty"] for d in out["pending_duties"]] == ["cite_or_confirm_basis"]
    _set_mode(db_session, "strict")
    out = _resolve(rm, db_session, ar)
    assert (out["verdict"], out["reason_code"]) == (VERDICT_NO_AUTHORITY, REASON_BASIS_PREFIX + BASIS_UNCITED)


def test_a_valid_reference_is_clear_in_every_mode(db_session, mgrs):
    rm, pm = mgrs
    ar = _ar(rm, db_session, _policy(pm, db_session))
    for mode in ("off", "conditional", "strict"):
        _set_mode(db_session, mode)
        out = _resolve(rm, db_session, ar)
        assert out["verdict"] == VERDICT_APPROVED
        assert out["basis"]["problems"] == [] and out["basis"]["outcome"] == "clear"


def test_a_refusal_from_the_rule_is_not_replaced_by_the_basis_gate(db_session, mgrs):
    rm, pm = mgrs
    _set_mode(db_session, "strict")
    ar = rm.create_relation(db_session, AuthorityRelationCreate(
        name="AR refused", slug="basis-refused", authority_policy_id=_policy(pm, db_session, start=NOW + timedelta(days=2)).id,
        policy_clause_refs=["§7.1"],
        criteria=[CriterionInput(name="Never", rule="ASSERT obj.value < 0", failure_message="Never passes.")],
    ))
    out = _resolve(rm, db_session, ar)
    assert out["verdict"] == "denied"
    assert out["basis"]["outcome"] == "not_needed"


# ------------------------------------------------------------- superseded

def test_a_superseded_reference_is_detected_by_family_and_version(db_session, mgrs):
    rm, pm = mgrs
    v1 = _policy(pm, db_session, key="POL-SUPER")
    ar = _ar(rm, db_session, v1, slug="super-ar")
    v2 = pm.create_new_version(db_session, v1.id, "2", change_summary="Raised the limit.")
    # A draft successor supersedes nothing: its window has not started.
    assert rm.basis_problems(db_session, ar) == []
    pm.update_policy(db_session, v2.id, AuthorityPolicyUpdate(valid_from=NOW - timedelta(days=1)))
    db_session.commit()
    assert BASIS_SUPERSEDED in rm.basis_problems(db_session, ar)
    out = _resolve(rm, db_session, ar)
    assert out["verdict"] == VERDICT_CONDITIONAL
    assert "superseded" in out["pending_duties"][0]["message"]


def test_the_newest_reference_is_not_superseded(db_session, mgrs):
    rm, pm = mgrs
    v1 = _policy(pm, db_session, key="POL-LATEST")
    v2 = pm.create_new_version(db_session, v1.id, "2")
    ar = _ar(rm, db_session, v2, slug="latest-ar")
    assert rm.basis_problems(db_session, ar) == []


# ------------------------------------------------------------- recorded exceptions

def test_a_recorded_exception_fulfils_the_duty(db_session, mgrs):
    rm, pm = mgrs
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW + timedelta(days=2)))
    assert _resolve(rm, db_session, ar)["verdict"] == VERDICT_CONDITIONAL
    rm.record_basis_exception(db_session, ar.id, caller_is_admin=True, recorded_by="admin@x", notes="Interim DoA.")
    out = _resolve(rm, db_session, ar)
    assert out["verdict"] == VERDICT_APPROVED
    assert out["basis"]["outcome"] == "excepted"
    assert out["basis"]["exception"]["recorded_by"] == "admin@x"


def test_withdrawing_the_exception_makes_it_conditional_again(db_session, mgrs):
    rm, pm = mgrs
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW + timedelta(days=2)))
    rm.record_basis_exception(db_session, ar.id, caller_is_admin=True, recorded_by="admin@x", notes="Interim DoA.")
    rm.clear_basis_exception(db_session, ar.id, caller_is_admin=True)
    assert _resolve(rm, db_session, ar)["verdict"] == VERDICT_CONDITIONAL


def test_an_exception_does_not_lift_a_strict_refusal(db_session, mgrs):
    rm, pm = mgrs
    _set_mode(db_session, "strict")
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW + timedelta(days=2)))
    rm.record_basis_exception(db_session, ar.id, caller_is_admin=True, recorded_by="admin@x", notes="Interim DoA.")
    assert _resolve(rm, db_session, ar)["verdict"] == VERDICT_NO_AUTHORITY


def test_an_exception_binds_to_the_problems_it_was_recorded_for(db_session, mgrs):
    rm, pm = mgrs
    v1 = _policy(pm, db_session, key="POL-BIND", start=NOW - timedelta(days=10), end=NOW - timedelta(days=1))
    ar = _ar(rm, db_session, v1, slug="bind-ar")
    rm.record_basis_exception(db_session, ar.id, caller_is_admin=True, recorded_by="admin@x", notes="Interim DoA.")
    assert _resolve(rm, db_session, ar)["verdict"] == VERDICT_APPROVED
    # A newer version of the reference comes into effect: superseded is a new problem the exception doesn't cover.
    v2 = pm.create_new_version(db_session, v1.id, "2")
    pm.update_policy(db_session, v2.id, AuthorityPolicyUpdate(valid_from=NOW - timedelta(days=1)))
    db_session.commit()
    assert _resolve(rm, db_session, ar)["verdict"] == VERDICT_CONDITIONAL


def test_only_an_admin_records_or_withdraws_an_exception(db_session, mgrs):
    rm, pm = mgrs
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW + timedelta(days=2)))
    with pytest.raises(AuthorityPermissionError):
        rm.record_basis_exception(db_session, ar.id, caller_is_admin=False, recorded_by="rw@x", notes="Interim DoA.")
    with pytest.raises(AuthorityPermissionError):
        rm.clear_basis_exception(db_session, ar.id, caller_is_admin=False)


def test_there_is_nothing_to_except_when_the_reference_holds(db_session, mgrs):
    rm, pm = mgrs
    ar = _ar(rm, db_session, _policy(pm, db_session))
    with pytest.raises(AuthorityInvalidError) as exc:
        rm.record_basis_exception(db_session, ar.id, caller_is_admin=True, recorded_by="admin@x", notes="Interim DoA.")
    assert exc.value.params["reason"] == "basis_holds"


# ------------------------------------------------------------- per-AR override

def test_the_ar_override_beats_the_app_setting(db_session, mgrs):
    rm, pm = mgrs
    _set_mode(db_session, "strict")
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW + timedelta(days=2)))
    rm.update_relation(db_session, ar.id, AuthorityRelationUpdate(authority_basis_enforcement="conditional"),
                       caller_is_admin=True)
    out = _resolve(rm, db_session, ar)
    assert (out["verdict"], out["basis"]["mode"]) == (VERDICT_CONDITIONAL, "conditional")


def test_a_non_admin_cannot_set_or_clear_the_ar_override(db_session, mgrs):
    rm, pm = mgrs
    ar = _ar(rm, db_session, _policy(pm, db_session))
    with pytest.raises(AuthorityPermissionError) as exc:
        rm.update_relation(db_session, ar.id, AuthorityRelationUpdate(authority_basis_enforcement="off"),
                           caller_is_admin=False)
    assert exc.value.params["field"] == "authority_basis_enforcement"
    rm.update_relation(db_session, ar.id, AuthorityRelationUpdate(authority_basis_enforcement="strict"),
                       caller_is_admin=True)
    with pytest.raises(AuthorityPermissionError):
        rm.update_relation(db_session, ar.id, AuthorityRelationUpdate(authority_basis_enforcement=None),
                           caller_is_admin=False)


def test_the_override_is_part_of_the_definition_only_when_set():
    base = {"name": "A"}
    unset = definition.definition_view({**base, "authority_basis_enforcement": None})
    assert "authority_basis_enforcement" not in unset["scalars"]
    strict = definition.definition_view({**base, "authority_basis_enforcement": "strict"})
    assert strict["scalars"]["authority_basis_enforcement"] == "strict"
    assert definition.definition_hash(unset) != definition.definition_hash(strict)


def test_a_new_version_carries_the_override_and_not_the_exception(db_session, mgrs):
    rm, pm = mgrs
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW + timedelta(days=2)))
    rm.update_relation(db_session, ar.id, AuthorityRelationUpdate(authority_basis_enforcement="strict"),
                       caller_is_admin=True)
    rm.record_basis_exception(db_session, ar.id, caller_is_admin=True, recorded_by="admin@x", notes="Interim DoA.")
    v2 = rm.create_new_version(db_session, ar.id, "1.1.0", current_user="author@x")
    assert v2.authority_basis_enforcement == "strict"
    assert v2.basis_exception is None


def test_a_recorded_exception_needs_a_reason(db_session, mgrs):
    rm, pm = mgrs
    ar = _ar(rm, db_session, _policy(pm, db_session, start=NOW + timedelta(days=2)))
    with pytest.raises(AuthorityInvalidError) as exc:
        rm.record_basis_exception(db_session, ar.id, caller_is_admin=True, recorded_by="admin@x", notes="   ")
    assert exc.value.params["reason"] == "notes_required"


def test_an_uncited_ar_is_excepted_with_a_recorded_reason(db_session, mgrs):
    rm, _ = mgrs
    ar = _ar(rm, db_session, None)
    rm.record_basis_exception(db_session, ar.id, caller_is_admin=True, recorded_by="admin@x", notes="Legacy AR, citation pending.")
    out = _resolve(rm, db_session, ar)
    assert out["verdict"] == VERDICT_APPROVED
    assert out["basis"]["outcome"] == "excepted"
