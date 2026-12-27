"""``isAnyOf`` / ``isNoneOf`` compile to the Compliance DSL's membership test, literal or by reference
(ARF 1.2.0 slice 1, #1294: the demo's Market Compliance Clearance rule crashed with a KeyError).

Under strict evaluation (ARF) a missing operand or parameter is UNKNOWN, so the test fails closed.
An operator with no Compliance form is a coded RuleInvalidError, never a KeyError.
"""
import inspect

import pytest

from src.common import authority_rule as arule
from src.common.compliance_dsl import evaluate_rule_strict

# The evaluation object's signature differs across the ARF stack (the policy reference came later);
# the helper passes what the branch's builder takes.
_EVAL_KWARGS = {"policy_ref": {}} if "policy_ref" in inspect.signature(arule.evaluation_object).parameters else {}


def _rule(constraint):
    return {"permission": {"constraint": [constraint], "duty": []}, "prohibition": []}


def _passed(constraint, row, params):
    """The verdict of one compiled constraint against a request row and the AR's parameters."""
    criteria = arule.compile_rule(_rule(constraint))
    assert len(criteria) == 1
    obj = arule.evaluation_object(row, params, **_EVAL_KWARGS)
    return evaluate_rule_strict(criteria[0].rule, obj).passed


CLEARED_BY_REFERENCE = {"leftOperand": "arf:market", "operator": "isAnyOf",
                        "rightOperandReference": "ctx.cleared_markets"}
NOT_CLEARED_BY_REFERENCE = {"leftOperand": "arf:market", "operator": "isNoneOf",
                            "rightOperandReference": "ctx.cleared_markets"}
PARAMS = {"cleared_markets": ["DE", "AT", "CH"]}


def test_is_any_of_by_reference_matches_a_cleared_market():
    assert _passed(CLEARED_BY_REFERENCE, {"market": "DE"}, PARAMS) is True


def test_is_any_of_by_reference_refuses_an_uncleared_market():
    assert _passed(CLEARED_BY_REFERENCE, {"market": "US"}, PARAMS) is False


def test_is_any_of_with_a_missing_operand_is_unknown_so_it_fails_closed():
    assert _passed(CLEARED_BY_REFERENCE, {}, PARAMS) is None


def test_is_any_of_with_a_missing_parameter_is_unknown_so_it_fails_closed():
    assert _passed(CLEARED_BY_REFERENCE, {"market": "DE"}, {}) is None


def test_is_none_of_by_reference_is_the_negation():
    assert _passed(NOT_CLEARED_BY_REFERENCE, {"market": "US"}, PARAMS) is True
    assert _passed(NOT_CLEARED_BY_REFERENCE, {"market": "DE"}, PARAMS) is False
    assert _passed(NOT_CLEARED_BY_REFERENCE, {}, PARAMS) is None


def test_is_any_of_and_is_none_of_by_literal_list():
    any_of = {"leftOperand": "arf:market", "operator": "isAnyOf", "rightOperand": ["DE", "AT"]}
    none_of = {"leftOperand": "arf:market", "operator": "isNoneOf", "rightOperand": ["DE", "AT"]}
    assert _passed(any_of, {"market": "AT"}, {}) is True
    assert _passed(any_of, {"market": "US"}, {}) is False
    assert _passed(none_of, {"market": "US"}, {}) is True
    assert _passed(none_of, {"market": "AT"}, {}) is False


def test_set_operators_keep_strings_as_strings():
    # 1491-4: a text membership never coerces, so "1234" is not 1234 inside a text list.
    constraint = {"leftOperand": "arf:code", "operator": "isAnyOf", "rightOperand": ["1234"]}
    assert _passed(constraint, {"code": "1234"}, {}) is True


def test_an_unknown_operator_is_a_coded_refusal_not_a_key_error():
    with pytest.raises(arule.RuleInvalidError) as exc:
        arule.constraint_expression({"leftOperand": "arf:market", "operator": "matches", "rightOperand": "x"})
    assert exc.value.code == "authority_invalid"


def test_the_demo_market_rule_compiles_on_the_authority_path(db_session):
    """The path that crashed: a rule is compiled for every gate, dry run and measurement."""
    from src.controller.authority_resolution_manager import AuthorityResolutionManager
    from src.models.authority_resolution import AuthorityRelationCreate
    mgr = AuthorityResolutionManager()
    rel = mgr.create_relation(db_session, AuthorityRelationCreate(
        name="Market clearance", slug="market-clearance-set-ops",
        domain_context={"scope": [], "params": PARAMS},
        rule=_rule(CLEARED_BY_REFERENCE),
    ), caller_is_admin=True)
    db_session.commit()
    texts = [c.rule for c in mgr._rule_criteria(rel)]
    assert any("IN ctx.cleared_markets" in t for t in texts)
    dry = mgr.resolve(db_session, rel.id, {"market": "US"}, record=False, require_active=False)
    assert dry["verdict"] == "denied"
    ok = mgr.resolve(db_session, rel.id, {"market": "DE"}, record=False, require_active=False)
    assert ok["verdict"] == "approved"


@pytest.fixture(autouse=True)
def _basis_gate_off(db_session):
    """These tests check rules and the lifecycle, not the policy basis. The gate is off here; its own
    tests (test_authority_basis_gate.py) set the mode they need."""
    from src.db_models.app_settings import AppSettingDb as _AppSettingDb
    db_session.add(_AppSettingDb(key="authority_basis_enforcement", value="off"))
    db_session.commit()
