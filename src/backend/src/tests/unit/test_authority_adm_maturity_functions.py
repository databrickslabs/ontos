"""Level 4 needs an affirmer of each function (ARF 1.2.0 slice 4, user decision B).

Activation is unchanged: it needs the required approvers only. Without a business, a technical
and a governance affirmer the AR caps at L3. The function is the affirmation's role_category.
"""
from src.common.authority_resolution_dna import AFFIRMATION_FUNCTIONS, maturity_level
from src.controller.authority_resolution_manager import AuthorityResolutionManager
from src.models.authority_resolution import AffirmationInput, AuthorityRelationCreate, CriterionInput


def test_level_four_needs_the_functions_and_caps_at_three_without_them():
    assert AFFIRMATION_FUNCTIONS == ("business", "technical", "governance")
    assert maturity_level(has_object=True, dna_measured=True, fully_affirmed=True, functions_covered=True) == "L4"
    assert maturity_level(has_object=True, dna_measured=True, fully_affirmed=True, functions_covered=False) == "L3"
    assert maturity_level(has_object=True, dna_measured=False, fully_affirmed=True, functions_covered=True) == "L2"


def _ar_with_approvers(db, functions):
    affirmations = [
        AffirmationInput(role=f"{f.title()} owner", principal=f"{f}@x.com", role_category=f, is_approver=True)
        for f in functions
    ]
    mgr = AuthorityResolutionManager()
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name="Functions", object_id="dp-1",
        criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")],
        affirmations=affirmations,
    ), caller_is_admin=True)
    db.commit()
    return mgr, rel


def test_only_affirmers_of_the_current_definition_count_toward_a_function(db_session):
    mgr, rel = _ar_with_approvers(db_session, ["business", "governance"])
    for a in rel.affirmations:
        a.affirmed = True
        a.definition_hash = mgr.definition_hash(db_session, rel)
    db_session.commit()
    assert mgr.affirmed_functions(db_session, rel.id) == ["business", "governance"]
    read = mgr.to_read_dict(db_session, rel)
    assert read["missing_affirmation_functions"] == ["technical"]


def test_an_affirmation_of_an_earlier_definition_does_not_count(db_session):
    mgr, rel = _ar_with_approvers(db_session, ["business", "technical", "governance"])
    for a in rel.affirmations:
        a.affirmed = True
        a.definition_hash = "stale-hash"
    db_session.commit()
    assert mgr.affirmed_functions(db_session, rel.id) == []


def test_the_entity_input_is_true_only_when_every_function_is_affirmed(db_session):
    from src.controller.entity_dict_builder import build_authority_relation_dict
    mgr, rel = _ar_with_approvers(db_session, ["business", "technical", "governance"])
    current = mgr.definition_hash(db_session, rel)
    for a in rel.affirmations:
        a.affirmed = a.role_category != "governance"    # governance not affirmed yet
        a.definition_hash = current
    db_session.commit()
    partial = build_authority_relation_dict(db_session, rel.id)
    assert partial["functions_covered"] is False and partial["fully_affirmed"] is False

    for a in rel.affirmations:
        a.affirmed = True
    db_session.commit()
    full = build_authority_relation_dict(db_session, rel.id)
    assert full["functions_covered"] is True and full["fully_affirmed"] is True
    assert full["affirmation_functions"] == ["business", "technical", "governance"]
