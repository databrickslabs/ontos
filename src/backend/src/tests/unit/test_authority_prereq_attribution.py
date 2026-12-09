"""ARF 1.2.0 beta, review of #1294: a blocked parent says why, and counts honestly.

An indeterminate prerequisite hands its missing fields, reason code and fact gaps to the parent
(``blocked_by`` names the upstream AR). A basis refusal upstream (strict) keeps the parent at
``no_authority`` with the basis reason code, and is not a denial. The reason of a conditional
decision lists every pending duty, the inherited ones too.
"""
from datetime import datetime, timedelta, timezone

from src.controller.authority_policy_manager import AuthorityPolicyManager
from src.controller import authority_settings as asettings
from src.controller.authority_resolution_manager import (
    AuthorityResolutionManager,
    REASON_MISSING_OPERAND,
    VERDICT_CONDITIONAL,
    VERDICT_INDETERMINATE,
    VERDICT_NO_AUTHORITY,
)
from src.models.authority_policy import AuthorityPolicyCreate, PolicyClause
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput, PrerequisiteInput

NOW = datetime.now(timezone.utc)
MARKET_CONSTRAINT = {"permission": {"constraint": [
    {"leftOperand": "arf:market", "operator": "isNoneOf", "rightOperand": ["RU"]},
]}}


def _ar(mgr, db, slug, *, rule=None, policy_id=None, prerequisites=None):
    kwargs = {}
    if policy_id:
        kwargs = {"authority_policy_id": policy_id, "policy_clause_refs": ["§7.1"]}
    return mgr.create_relation(db, AuthorityRelationCreate(
        name=f"AR {slug}", slug=slug, rule=rule,
        criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")],
        prerequisites=[PrerequisiteInput(**p) for p in (prerequisites or [])],
        **kwargs,
    ), caller_is_admin=True)


def _policy(pm, db, key, *, start, end=None):
    return pm.create_policy(db, AuthorityPolicyCreate(
        policy_key=key, title=f"{key} policy", summary="Board-approved DoA.",
        valid_from=start, valid_to=end,
        clauses=[PolicyClause(ref="§7.1", title="Award", text="The CPO may award.")],
    ))


def test_an_indeterminate_prerequisite_hands_its_missing_fields_to_the_parent(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "attr-upstream", rule=MARKET_CONSTRAINT)
    _ar(mgr, db_session, "attr-downstream", prerequisites=[{"prerequisite_family_slug": "attr-upstream"}])
    db_session.commit()
    out = mgr.resolve(db_session, "attr-downstream", {"value": 1}, record=False, require_active=False)
    assert out["verdict"] == VERDICT_INDETERMINATE
    assert out["blocked_by"]["slug"] == "attr-upstream"
    assert out["blocked_by"]["verdict"] == VERDICT_INDETERMINATE
    assert out["missing_fields"] == ["market"]
    assert out["reason_code"] == REASON_MISSING_OPERAND
    assert out["prerequisite_chain"][0]["missing_fields"] == ["market"]


def test_a_strict_basis_refusal_upstream_stays_no_authority_and_is_not_a_denial(db_session):
    mgr = AuthorityResolutionManager()
    pm = AuthorityPolicyManager()
    asettings.update(db_session, caller_is_admin=True, basis_mode_value="strict")
    policy = _policy(pm, db_session, "ATTR-NOT-YET", start=NOW + timedelta(days=5))
    _ar(mgr, db_session, "attr-basis-up", policy_id=policy.id)
    down = _ar(mgr, db_session, "attr-basis-down", prerequisites=[{"prerequisite_family_slug": "attr-basis-up"}])
    db_session.commit()
    out = mgr.resolve(db_session, "attr-basis-down", {"value": 1}, record=True, require_active=False)
    assert out["verdict"] == VERDICT_NO_AUTHORITY
    assert out["reason_code"].startswith("basis_")
    assert out["blocked_by"]["slug"] == "attr-basis-up"
    db_session.refresh(down)
    assert down.denied_count == 0
    assert down.usage_count == 1


def test_a_conditional_reason_lists_the_inherited_duties(db_session):
    mgr = AuthorityResolutionManager()
    pm = AuthorityPolicyManager()
    policy = _policy(pm, db_session, "ATTR-EXPIRED", start=NOW - timedelta(days=10), end=NOW - timedelta(days=1))
    _ar(mgr, db_session, "attr-cond-up", policy_id=policy.id)
    _ar(mgr, db_session, "attr-cond-down", prerequisites=[{"prerequisite_family_slug": "attr-cond-up"}])
    db_session.commit()
    out = mgr.resolve(db_session, "attr-cond-down", {"value": 1}, record=False, require_active=False)
    assert out["verdict"] == VERDICT_CONDITIONAL
    assert out["pending_duties"] and out["pending_duties"][0]["duty"] == "confirm_basis_exception"
    assert "Confirm an exception to the policy basis" in out["reason"]


def test_the_tri_functional_flag_is_reported_for_the_top_level_only(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, "attr-tri-up")
    _ar(mgr, db_session, "attr-tri-down", prerequisites=[{"prerequisite_family_slug": "attr-tri-up"}])
    db_session.commit()
    out = mgr.resolve(db_session, "attr-tri-down", {"value": 1}, record=False, require_active=False)
    assert out["tri_functional"] is False
    assert all("tri_functional" not in hop for hop in out["prerequisite_chain"])
