import pytest
"""ARF 1.2.0 beta, author feedback A4: the ``indeterminate`` verdict (#1294).

A top-level UNKNOWN (a request field the rule reads is absent) is not a denial. It is
``indeterminate``: not approved, and the response names the missing fields so the caller
can supply them and ask again. A missing AR parameter stays a ``conflict``. An
indeterminate prerequisite makes the outer AR indeterminate, not approved.
"""
from src.controller.authority_resolution_manager import (
    AuthorityResolutionManager,
    REASON_MISSING_OPERAND,
    REASON_MISSING_PARAMETER,
    VERDICT_APPROVED,
    VERDICT_CONFLICT,
    VERDICT_DENIED,
    VERDICT_INDETERMINATE,
)
from src.models.authority_resolution import (
    AuthorityRelationCreate,
    CriterionInput,
    PrerequisiteInput,
)
from src.repositories.authority_resolution_repository import authority_decision_repo


def _ar(mgr, db, *, slug, rule=None, params=None, criteria=None, prerequisites=None):
    return mgr.create_relation(db, AuthorityRelationCreate(
        name=f"AR {slug}", slug=slug,
        domain_context={"scope": [], "params": params or {}},
        rule=rule,
        criteria=[CriterionInput(**c) for c in (criteria or [])],
        prerequisites=[PrerequisiteInput(**p) for p in (prerequisites or [])],
    ))


def _resolve(mgr, db, slug, req, record=False):
    return mgr.resolve(db, slug, req, record=record, require_active=False)


_MARKET_CONSTRAINT = {"permission": {"constraint": [
    {"leftOperand": "arf:market", "operator": "isNoneOf", "rightOperand": ["RU"]},
]}}


def test_a_missing_request_field_is_indeterminate_and_names_it(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, slug="ind-market", rule=_MARKET_CONSTRAINT)
    out = _resolve(mgr, db_session, "ind-market", {"value": 1})
    assert out["verdict"] == VERDICT_INDETERMINATE
    assert out["reason_code"] == REASON_MISSING_OPERAND
    assert out["missing_fields"] == ["market"]
    assert "'market'" in out["reason"]
    assert "cannot be decided" in out["reason"]


def test_an_indeterminate_verdict_is_never_approved(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, slug="ind-never", rule=_MARKET_CONSTRAINT)
    out = _resolve(mgr, db_session, "ind-never", {"value": 1})
    assert out["verdict"] != VERDICT_APPROVED
    assert out["verdict"] != VERDICT_DENIED


def test_supplying_the_missing_field_resolves_the_rule(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, slug="ind-supply", rule=_MARKET_CONSTRAINT)
    assert _resolve(mgr, db_session, "ind-supply", {"market": "DE"})["verdict"] == VERDICT_APPROVED
    assert _resolve(mgr, db_session, "ind-supply", {"market": "RU"})["verdict"] == VERDICT_DENIED


def test_a_definite_refusal_stays_denied_even_when_other_fields_are_missing(db_session):
    """A failing constraint on a present field is a denial, whatever else is absent."""
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, slug="ind-refuse", rule={"permission": {"constraint": [
        {"leftOperand": "arf:market", "operator": "isNoneOf", "rightOperand": ["RU"]},
        {"leftOperand": "arf:channel", "operator": "eq", "rightOperand": "web"},
    ]}})
    out = _resolve(mgr, db_session, "ind-refuse", {"market": "RU"})
    assert out["verdict"] == VERDICT_DENIED


def test_a_missing_parameter_stays_a_conflict_with_no_missing_request_fields(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, slug="ind-param", params={"cap": 100}, rule={"prohibition": [{
        "message": "Over the cap.",
        "constraint": [{"leftOperand": "payAmount", "operator": "gteq", "rightOperandReference": "ctx.cap"}],
    }]})
    db_session.commit()
    # Saving refuses a parameter the rule reads; a stored AR that lost it anyway is the conflict case.
    rel.domain_context = {"scope": [], "params": {}}
    db_session.commit()
    out = _resolve(mgr, db_session, "ind-param", {"payAmount": 1})
    assert (out["verdict"], out["reason_code"]) == (VERDICT_CONFLICT, REASON_MISSING_PARAMETER)
    assert out.get("missing_fields", []) == []


def test_an_indeterminate_prerequisite_makes_the_outer_ar_indeterminate(db_session):
    mgr = AuthorityResolutionManager()
    _ar(mgr, db_session, slug="ind-upstream", rule=_MARKET_CONSTRAINT)
    _ar(mgr, db_session, slug="ind-downstream", prerequisites=[{"prerequisite_family_slug": "ind-upstream"}])
    db_session.commit()
    out = _resolve(mgr, db_session, "ind-downstream", {"value": 1})
    assert out["verdict"] == VERDICT_INDETERMINATE
    assert out["reason"].startswith("blocked by prerequisite ar:ind-upstream")
    assert out["prerequisite_chain"][0]["verdict"] == VERDICT_INDETERMINATE


def test_the_missing_fields_are_recorded_in_decision_provenance(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, slug="ind-record", rule=_MARKET_CONSTRAINT)
    db_session.commit()
    mgr.resolve(db_session, "ind-record", {"value": 1}, record=True, require_active=False)
    decision = [d for d in authority_decision_repo.list_for_relation(db_session, relation_id=rel.id)
                if d.verdict == VERDICT_INDETERMINATE][0]
    assert decision.provenance["missing_fields"] == ["market"]


def test_an_indeterminate_decision_does_not_count_as_a_denial(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, slug="ind-count", rule=_MARKET_CONSTRAINT)
    db_session.commit()
    mgr.resolve(db_session, "ind-count", {"value": 1}, record=True, require_active=False)
    db_session.refresh(rel)
    assert rel.denied_count == 0


@pytest.fixture(autouse=True)
def _basis_gate_off(db_session):
    """These tests check rules and the lifecycle, not the policy basis. The gate is off here; its own
    tests (test_authority_basis_gate.py) set the mode they need."""
    from src.db_models.app_settings import AppSettingDb as _AppSettingDb
    db_session.add(_AppSettingDb(key="authority_basis_enforcement", value="off"))
    db_session.commit()
