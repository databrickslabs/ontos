"""Ambiguity of a search term is decided deterministically (#2188)."""
from types import SimpleNamespace

import pytest

from src.models.clarification import Clarification
from src.tools import clarification as clar
from src.tools.clarification import Candidate, ClarificationPolicy


def _c(id_, label="Revenue", score=38.0, definition=None, **context):
    return Candidate(id=id_, label=label, score=score, definition=definition, context=context)


def _two_revenues():
    return [
        _c("urn:fin#Revenue", definition="Income from sales, net of returns", collection="finance"),
        _c("urn:mkt#Revenue", definition="Booked value of signed deals", collection="marketing"),
    ]


def test_same_name_in_two_collections_is_ambiguous():
    group = clar.find_ambiguous_group(_two_revenues())
    assert [c.id for c in group] == ["urn:fin#Revenue", "urn:mkt#Revenue"]


def test_one_match_is_not_ambiguous():
    assert clar.find_ambiguous_group(_two_revenues()[:1]) == []
    assert clar.find_ambiguous_group([]) == []


def test_other_names_are_not_readings_of_the_term():
    matches = [_c("a", collection="finance"), _c("b", label="Revenue Recognition", collection="x")]
    assert clar.find_ambiguous_group(matches) == []


def test_a_clearly_weaker_match_is_not_a_reading():
    matches = [_c("a", score=38, collection="finance"), _c("b", score=10, collection="marketing")]
    assert clar.find_ambiguous_group(matches) == []


def test_a_close_score_counts():
    matches = [_c("a", score=38, collection="finance"), _c("b", score=33, collection="marketing")]
    assert len(clar.find_ambiguous_group(matches)) == 2


def test_the_same_reading_twice_is_not_ambiguous():
    # Same context and definition (e.g. two versions of one product): one reading.
    matches = [
        _c("p1", definition="Orders", domain="Sales"),
        _c("p2", definition="orders ", domain="sales"),
    ]
    assert clar.find_ambiguous_group(matches) == []


def test_a_missing_definition_does_not_tell_readings_apart_within_a_context():
    matches = [_c("a", definition="Income", collection="finance"), _c("b", collection="finance")]
    assert clar.find_ambiguous_group(matches) == []


def test_two_definitions_in_one_collection_are_ambiguous():
    matches = [
        _c("a", definition="Gross income", collection="finance"),
        _c("b", definition="Net income", collection="finance"),
    ]
    assert len(clar.find_ambiguous_group(matches)) == 2


def test_at_most_five_options_best_first():
    matches = [_c(f"id{i}", score=38 - i * 0.1, collection=f"c{i}") for i in range(8)]
    group = clar.find_ambiguous_group(matches)
    assert [c.id for c in group] == [f"id{i}" for i in range(5)]


def test_a_zero_score_is_never_ambiguous():
    zero = [_c("a", score=0, collection="x"), _c("b", score=0, collection="y")]
    assert clar.find_ambiguous_group(zero) == []


def test_clarification_shape():
    group = clar.find_ambiguous_group(_two_revenues())
    out = clar.build_clarification("revenue", "search_glossary_terms", "term", group)
    assert isinstance(out, Clarification)
    assert out.code == "ambiguous_term" and out.params == {"term": "revenue"}
    assert 2 <= len(out.options) <= 5
    first = out.options[0]
    assert first.id == "urn:fin#Revenue" and first.label == "Revenue"
    assert first.context == {"collection": "finance"}
    assert first.definition == "Income from sales, net of returns"
    assert first.source == "finance"
    assert "finance" in first.reworded_query and "revenue" in first.reworded_query
    assert first.follow_up == {
        "tool": "search_glossary_terms",
        "arguments": {"term": "revenue", "clarification_choice": "urn:fin#Revenue"},
    }


def test_long_definitions_are_cut_to_one_line():
    group = clar.find_ambiguous_group([
        _c("a", definition="word " * 100, collection="x"),
        _c("b", definition="other " * 100, collection="y"),
    ])
    option = clar.build_clarification("t", "x", "term", group).options[0]
    assert len(option.definition) <= clar.MAX_DEFINITION_CHARS and "\n" not in option.definition


def test_reworded_queries_build_on_the_users_question():
    group = clar.find_ambiguous_group(_two_revenues())
    out = clar.build_clarification("revenue", "search_glossary_terms", "term", group)
    out = clar.reword_for_question(out, "What is our revenue?")
    assert out.options[1].reworded_query == "What is our revenue? (Revenue, marketing)"
    assert out.reply_field == "clarification_reply"


def test_text_fallback_lists_the_options():
    group = clar.find_ambiguous_group(_two_revenues())
    text = clar.render_text(clar.build_clarification("revenue", "t", "term", group))
    assert text.splitlines()[0].startswith('"revenue"')
    assert "1. Revenue (finance): Income from sales" in text
    assert "2. Revenue (marketing)" in text


# --- policy ------------------------------------------------------------------

def test_flag_off_changes_nothing():
    out = clar.evaluate(ClarificationPolicy(allowed=False), "revenue", "t", "term", _two_revenues())
    assert out.kind == "none"


def test_ambiguous_with_the_flag_on_asks():
    out = clar.evaluate(ClarificationPolicy(allowed=True), "revenue", "t", "term", _two_revenues())
    assert out.kind == "ask" and len(out.clarification.options) == 2


def test_unambiguous_term_behaves_as_before():
    policy = ClarificationPolicy(allowed=True)
    out = clar.evaluate(policy, "revenue", "t", "term", _two_revenues()[:1])
    assert out.kind == "none"


def test_a_choice_narrows_to_it():
    policy = ClarificationPolicy(allowed=True, used=True, choice="urn:mkt#Revenue")
    out = clar.evaluate(policy, "revenue", "t", "term", _two_revenues())
    assert out.kind == "narrow" and out.drop_ids == ["urn:fin#Revenue"]


def test_a_choice_drops_every_same_name_reading_beyond_the_cap_and_the_cut():
    readings = [_c(f"urn:c{i}#Revenue", collection=f"c{i}") for i in range(7)]
    weak = _c("urn:weak#Revenue", score=5.0, collection="weak")
    other_type = _c("urn:prop#Revenue", collection="x", type="property")
    other_name = _c("urn:fin#Cost", label="Cost", collection="finance")
    policy = ClarificationPolicy(allowed=True, used=True, choice="urn:c0#Revenue")
    out = clar.evaluate(
        policy, "revenue", "t", "term", readings + [weak, other_type, other_name]
    )
    assert out.kind == "narrow"
    assert set(out.drop_ids) == {f"urn:c{i}#Revenue" for i in range(1, 7)} | {"urn:weak#Revenue"}


def test_a_choice_still_applies_when_the_reworded_search_is_not_ambiguous():
    # The reply turn searched "revenue marketing": the chosen reading now scores
    # far above the other one, so no group is rebuilt, but the choice holds.
    matches = [_c("urn:mkt#Revenue", score=40, collection="marketing"),
               _c("urn:fin#Revenue", score=10, collection="finance")]
    policy = ClarificationPolicy(allowed=True, used=True, choice="urn:mkt#Revenue")
    out = clar.evaluate(policy, "revenue marketing", "t", "term", matches)
    assert out.kind == "narrow" and out.drop_ids == ["urn:fin#Revenue"]


def test_a_second_ambiguity_falls_back_to_alternatives_never_asks_again():
    policy = ClarificationPolicy(allowed=True, used=True)
    out = clar.evaluate(policy, "revenue", "t", "term", _two_revenues())
    assert out.kind == "alternatives"
    data = {}
    clar.annotate(data, out)
    assert "needs_clarification" not in data and len(data["alternatives"]) == 2


def test_annotate_ask_is_additive():
    out = clar.evaluate(ClarificationPolicy(allowed=True), "revenue", "t", "term", _two_revenues())
    data = {"terms": []}
    clar.annotate(data, out)
    assert data["terms"] == [] and data["needs_clarification"] is True
    assert data["clarification"]["options"][0]["id"] == "urn:fin#Revenue"


@pytest.mark.parametrize("allow, choice, expected", [
    (None, None, ClarificationPolicy(False, False, None)),
    (False, None, ClarificationPolicy(False, False, None)),
    (True, None, ClarificationPolicy(True, False, None)),
    (None, "x", ClarificationPolicy(True, True, "x")),
    (False, " x ", ClarificationPolicy(True, True, "x")),
    ("true", None, ClarificationPolicy(True, False, None)),
    ("false", None, ClarificationPolicy(False, False, None)),
    (1, None, ClarificationPolicy(False, False, None)),
])
def test_mcp_policy_comes_from_the_arguments_and_is_off_by_default(allow, choice, expected):
    assert clar.resolve_policy(SimpleNamespace(clarification=None), allow, choice) == expected


def test_ask_ontos_policy_ignores_what_the_model_passes():
    fixed = ClarificationPolicy(allowed=False)
    assert clar.resolve_policy(SimpleNamespace(clarification=fixed), True, "x") is fixed


def test_model_definitions_hide_the_clarification_arguments():
    defs = [{"type": "function", "function": {"name": "t", "description": "d", "parameters": {
        "type": "object", "required": ["term"],
        "properties": {"term": {"type": "string"}, **clar.CLARIFICATION_PARAMS}}}}]
    cleaned = clar.without_clarification_params(defs)
    assert list(cleaned[0]["function"]["parameters"]["properties"]) == ["term"]
    assert "allow_clarification" in defs[0]["function"]["parameters"]["properties"]  # not mutated
