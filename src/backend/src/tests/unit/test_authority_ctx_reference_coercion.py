"""A set or eq test by reference sees the AR's stored values the way the request's are coerced (#1491 review).

A request value "1234" is evaluated as 1234. A reference to a stored ["1234"] (or "1234")
must match it too, or a prohibition on the reference fails open.
"""
import inspect

import pytest

from src.common import authority_rule as arule
from src.common.compliance_dsl import evaluate_rule_strict


def _holds(constraint, request, params):
    # ``policy_ref`` is required from the policy stack on; the coercion is the same either way.
    extra = {"policy_ref": arule.UNCITED_POLICY_REF} if "policy_ref" in inspect.signature(
        arule.evaluation_object).parameters else {}
    obj = arule.evaluation_object(request, params, **extra)
    return evaluate_rule_strict("ASSERT " + arule.constraint_expression(constraint), obj).passed


@pytest.mark.parametrize("stored", [["1234"], [1234]])
def test_an_in_reference_matches_a_numeric_looking_request_value(stored):
    constraint = {"leftOperand": "arf:cost_center", "operator": "isAnyOf", "rightOperandReference": "ctx.blocked"}
    assert _holds(constraint, {"cost_center": "1234"}, {"blocked": stored}) is True


def test_an_eq_reference_matches_a_numeric_looking_request_value():
    constraint = {"leftOperand": "arf:code", "operator": "eq", "rightOperandReference": "ctx.code"}
    assert _holds(constraint, {"code": "1234"}, {"code": "1234"}) is True


def test_the_literal_form_still_matches_the_same_value():
    constraint = {"leftOperand": "arf:cost_center", "operator": "isAnyOf", "rightOperand": ["1234"]}
    assert _holds(constraint, {"cost_center": "1234"}, {}) is True


def test_a_text_reference_is_unchanged():
    constraint = {"leftOperand": "arf:market", "operator": "isAnyOf", "rightOperandReference": "ctx.markets"}
    assert _holds(constraint, {"market": "DE"}, {"markets": ["DE", "FR"]}) is True
    assert _holds(constraint, {"market": "RU"}, {"markets": ["DE", "FR"]}) is False


# An identity field (object_id, actor_identity, action) stays text, while the stored
# reference is coerced to a number: under strict evaluation "1234" and 1234 are the
# same value, so a deny-list by reference holds as its literal form does (#1491 re-review).

@pytest.mark.parametrize("field", ["object_id", "actor_identity", "action"])
@pytest.mark.parametrize("stored", [["1234"], [1234]])
def test_an_identity_field_matches_a_numeric_looking_reference(field, stored):
    by_ref = {"leftOperand": f"arf:{field}", "operator": "isAnyOf", "rightOperandReference": "ctx.blocked"}
    literal = {"leftOperand": f"arf:{field}", "operator": "isAnyOf", "rightOperand": ["1234"]}
    request = {field: "1234"}
    assert _holds(literal, request, {}) is True
    assert _holds(by_ref, request, {"blocked": stored}) is True
    assert _holds({**by_ref, "operator": "isNoneOf"}, request, {"blocked": stored}) is False


@pytest.mark.parametrize("stored", ["1234", 1234])
def test_eq_and_neq_by_reference_on_an_identity_field(stored):
    eq = {"leftOperand": "arf:object_id", "operator": "eq", "rightOperandReference": "ctx.blocked_one"}
    assert _holds(eq, {"object_id": "1234"}, {"blocked_one": stored}) is True
    assert _holds({**eq, "operator": "neq"}, {"object_id": "1234"}, {"blocked_one": stored}) is False
    assert _holds(eq, {"object_id": "999"}, {"blocked_one": stored}) is False


def test_a_prohibition_on_a_deny_list_reference_denies_the_listed_object():
    rule = {"permission": {"constraint": [], "duty": []}, "prohibition": [{"constraint": [
        {"leftOperand": "arf:object_id", "operator": "isAnyOf", "rightOperandReference": "ctx.blocked"}]}]}
    (crit,) = arule.compile_rule(rule)
    extra = {"policy_ref": arule.UNCITED_POLICY_REF} if "policy_ref" in inspect.signature(
        arule.evaluation_object).parameters else {}
    obj = arule.evaluation_object({"object_id": "1234"}, {"blocked": ["1234"]}, **extra)
    assert evaluate_rule_strict(crit.rule, obj).passed is False


def test_a_boolean_never_equals_a_number_under_strict_evaluation():
    obj = arule.evaluation_object({"flag": True}, {"one": 1})
    assert evaluate_rule_strict("ASSERT obj.flag = ctx.one", obj).passed is False
    assert evaluate_rule_strict("ASSERT obj.flag IN [1]", obj).passed is False


def test_strict_evaluation_refuses_input_after_the_expression():
    from src.common.authority_resolution_dna import rule_parse_error
    rule = "ASSERT obj.value <= 0.15 obj.escalated = TRUE"
    out = evaluate_rule_strict(rule, {"value": 0.1, "escalated": False})
    assert out.passed is False
    assert "trailing input" in out.message
    assert "trailing input" in rule_parse_error(rule)
