"""Tri-functional needs three different people (#1827 review), and an unknown setting keeps the gate on."""
from types import SimpleNamespace

import pytest

from src.controller import authority_settings
from src.controller.authority_resolution_manager import AuthorityResolutionManager


def _aff(principal, category):
    return SimpleNamespace(principal=principal, role_category=category)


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


@pytest.mark.parametrize("stored, required", [
    (None, True), ("true", True), ("false", False), ("FALSE", False), ("maybe", True), ("", True),
])
def test_three_functions_stays_required_unless_the_setting_says_false(monkeypatch, stored, required):
    monkeypatch.setattr(authority_settings, "_raw", lambda db, key: stored)
    assert authority_settings.require_three_functions(None) is required
