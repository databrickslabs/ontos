"""REST search applies the caller's read rules in SQL, before the candidate LIMIT.

Before this, ``/api/search`` took the top 200 DB candidates and then dropped the
ones the caller couldn't read, so a narrow user with more than 200 better-ranked
matches they could not see got an empty page. Runs against ``SEARCH_TEST_PG_URL``
(auto-skips without it), like the other ``*_pg`` tests.
"""
from types import SimpleNamespace

import pytest

from src.common.features import ACCESS_LEVEL_ORDER, FeatureAccessLevel
from src.common.search_interfaces import SearchIndexItem
from src.models.users import UserInfo
from src.repositories import search_repository as repo
from src.tests.integration.test_search_reconcile_pg import pg, pg_manager_factory  # noqa: F401

HIDDEN_FEATURE = "restricted-feature"
VISIBLE_FEATURE = "glossary"


def _item(id_, type_, feature_id, title, tags=None):
    return SearchIndexItem(
        id=id_, type=type_, feature_id=feature_id, title=title, description="",
        link=f"/{type_}/{id_}", tags=tags or [], extra_data={},
    )


def _seed(factory, hidden=250, visible=5):
    """``hidden`` better-ranked matches the caller can't read, then ``visible`` ones."""
    rows = [_item(f"term::h{i}", "glossary-term", HIDDEN_FEATURE, "customer customer", ["x"])
            for i in range(hidden)]
    rows += [_item(f"term::v{i}", "glossary-term", VISIBLE_FEATURE, "customer", ["x"])
             for i in range(visible)]
    with factory() as db:
        repo.upsert_documents(db, rows)
    return {f"term::v{i}" for i in range(visible)}


def test_feature_allow_list_applies_before_limit(pg):  # noqa: F811
    visible = _seed(pg)
    with pg() as db:
        got = repo.search_index_items(db, "customer", limit=200, allowed_features=[VISIBLE_FEATURE])
        assert {i.id for i in got} == visible
        tagged = repo.search_index_items(db, "tag:x", limit=200, allowed_features=[VISIBLE_FEATURE])
        assert {i.id for i in tagged} == visible


def test_ids_allow_list_applies_before_limit(pg):  # noqa: F811
    visible = _seed(pg)
    with pg() as db:
        allowed = {"glossary-term": {f"term::v{i}" for i in range(5)}}
        got = repo.search_index_items(db, "customer", limit=200, allowed_ids_by_type=allowed)
        assert {i.id for i in got} == visible
        tagged = repo.search_index_items(db, "tag:x", limit=200, allowed_ids_by_type=allowed)
        assert {i.id for i in tagged} == visible


class _Auth:
    """The level check of AuthorizationManager.has_permission, without the manager."""

    def has_permission(self, effective_permissions, feature_id, required_level):
        level = effective_permissions.get(feature_id, FeatureAccessLevel.NONE)
        return ACCESS_LEVEL_ORDER[level] >= ACCESS_LEVEL_ORDER[required_level]


def test_rest_search_returns_the_visible_matches_past_the_candidate_limit(
    pg, pg_manager_factory, monkeypatch,  # noqa: F811
):
    """The reviewer's case: a narrow user, >200 matches, only the last ones visible."""
    from src.common import database
    from src.common import product_read_rule

    visible = _seed(pg)
    monkeypatch.setattr(database, "get_session_factory", lambda: pg)
    # Products and contracts are not read here: the caller is an admin of both,
    # which skips their lookups. Teams and projects are empty (no project rows).
    monkeypatch.setattr(product_read_rule, "lookup_team_ids", lambda *a, **k: set())
    monkeypatch.setattr(product_read_rule, "lookup_member_project_ids", lambda *a, **k: set())
    manager = pg_manager_factory("postgres", [])

    user = UserInfo(email="narrow@example.com", username="narrow", user=None, ip=None,
                    groups=["consumers"])
    effective = {
        VISIBLE_FEATURE: FeatureAccessLevel.READ_ONLY,
        "data-products": FeatureAccessLevel.ADMIN,
        "data-contracts": FeatureAccessLevel.ADMIN,
    }
    results = manager.search("customer", _Auth(), user, effective_permissions=effective)
    assert {r.id for r in results} == visible
