"""Tri-functional needs three different people (#1827 review), and an unknown setting keeps the gate on."""
from types import SimpleNamespace

import pytest

from src.controller import authority_settings
from src.controller.authority_resolution_manager import AuthorityResolutionManager


def _aff(principal, category, affirmed_by=None):
    return SimpleNamespace(principal=principal, role_category=category, affirmed_by=affirmed_by)


def test_one_person_listed_as_three_functions_covers_one():
    affirmed = [_aff("ana@x.com", "business"), _aff("ana@x.com", "technical"), _aff("ana@x.com", "governance")]
    assert AuthorityResolutionManager._distinct_functions(affirmed) == ["business"]


def test_three_different_people_cover_three_functions():
    affirmed = [_aff("ana@x.com", "business"), _aff("ben@x.com", "technical"), _aff("cy@x.com", "governance")]
    assert AuthorityResolutionManager._distinct_functions(affirmed) == ["business", "technical", "governance"]


def test_two_people_cover_two_of_three_functions():
    affirmed = [_aff("ana@x.com", "business"), _aff("ana@x.com", "technical"), _aff("ben@x.com", "governance")]
    covered = AuthorityResolutionManager._distinct_functions(affirmed)
    assert len(covered) == 2 and "governance" in covered


def test_a_person_can_be_matched_to_another_function_when_needed():
    # Ana can be technical only; Ben can be both: the matching gives Ana technical, Ben business.
    affirmed = [_aff("ana@x.com", "technical"), _aff("ben@x.com", "technical"), _aff("ben@x.com", "business")]
    assert AuthorityResolutionManager._distinct_functions(affirmed) == ["business", "technical"]


def test_people_are_told_apart_by_who_affirmed_not_by_the_row_principal():
    # Bob matches rows named by his email, his username and his group: one person.
    affirmed = [_aff("bob@x.com", "business", "bob@x.com"), _aff("bob", "technical", "bob@x.com"),
                _aff("g-gov", "governance", "bob@x.com")]
    assert len(AuthorityResolutionManager._distinct_functions(affirmed)) == 1


def test_one_user_cannot_affirm_rows_named_by_email_username_and_group(db_session):
    from src.controller.authority_resolution_manager import AuthorityDuplicateAffirmerError
    from src.models.authority_resolution import AffirmationInput, AuthorityRelationCreate, CriterionInput
    from src.models.users import UserInfo

    mgr = AuthorityResolutionManager()
    rel = mgr.create_relation(db_session, AuthorityRelationCreate(
        name="One person", slug="one-person", criteria=[CriterionInput(name="t", rule="ASSERT TRUE")],
        affirmations=[
            AffirmationInput(role="Business", principal="bob@x.com", role_category="business"),
            AffirmationInput(role="Technical", principal="bob", role_category="technical"),
            AffirmationInput(role="Governance", principal="g-gov", principal_type="group",
                             role_category="governance"),
        ],
    ), current_user="author@x.com", caller_is_admin=True)
    db_session.commit()
    bob = UserInfo(email="bob@x.com", username="bob", user="bob", ip=None, groups=["g-gov"])
    rows = {a.role_category: a for a in rel.affirmations}

    first = mgr.affirm(db_session, rows["business"].id, affirmed_by="bob", user=bob)
    assert first.affirmed_by == "bob@x.com"
    for function in ("technical", "governance"):
        with pytest.raises(AuthorityDuplicateAffirmerError) as exc:
            mgr.affirm(db_session, rows[function].id, affirmed_by="bob", user=bob)
        assert exc.value.code == "authority_duplicate_affirmer"
    db_session.commit()
    assert mgr.affirmed_functions(db_session, rel.id) == ["business"]
    assert mgr.tri_functional(db_session, rel.id) is False
    # Re-affirming the same row is fine.
    mgr.affirm(db_session, rows["business"].id, affirmed_by="bob", user=bob)


@pytest.mark.parametrize("stored, required", [
    (None, True), ("true", True), ("false", False), ("FALSE", False), ("maybe", True), ("", True),
])
def test_three_functions_stays_required_unless_the_setting_says_false(monkeypatch, stored, required):
    monkeypatch.setattr(authority_settings, "_raw", lambda db, key: stored)
    assert authority_settings.require_three_functions(None) is required
