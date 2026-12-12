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
