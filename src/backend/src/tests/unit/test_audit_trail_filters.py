"""
Audit trail filters: read events hidden by default, action-type buckets,
feature normalisation (data_products == data-products) and the feature list.
"""
import uuid

import pytest
from sqlalchemy.orm import Session

from src.db_models.audit_log import AuditLogDb
from src.repositories.audit_log_repository import AuditLogRepository


ENTRIES = [
    # feature, action, username
    ("filters-test-products", "CREATE", "alice"),
    ("filters-test-products", "UPDATE", "alice"),
    ("filters-test-products", "HANDLE_REQUEST", "bob"),
    ("filters-test-products", "MERGE_APPROVED", "bob"),
    ("filters-test-contracts", "DELETE_ASSET", "alice"),
    ("filters-test-contracts", "REMOVE_OWNER", "alice"),
    ("filters-test-contracts", "deleted", "alice"),
    ("filters-test-contracts", "GET_ALL_ENTITY_RELATIONSHIPS", "carol"),
    ("filters-test-contracts", "LIST", "carol"),
    ("filters-test-contracts", "view", "carol"),
    ("filters-test-contracts", "SPARQL_QUERY", "carol"),
    ("filters_test_mixed", "create", "dave"),
    ("filters-test-contracts", "CONNECTION_UPDATE", "alice"),
    ("filters-test-contracts", "SEMANTIC_LINK_ADD", "alice"),
    ("filters-test-contracts", "REPLACE_MEMBERS", "alice"),
]


@pytest.fixture
def repo() -> AuditLogRepository:
    return AuditLogRepository(AuditLogDb)


@pytest.fixture
def entries(db_session: Session):
    rows = [
        AuditLogDb(id=uuid.uuid4(), feature=f, action=a, username=u, success=True)
        for f, a, u in ENTRIES
    ]
    db_session.add_all(rows)
    db_session.flush()
    return rows


def _actions(db_session: Session, repo: AuditLogRepository, **kwargs) -> set:
    rows = repo.get_multi(db_session, limit=1000, **kwargs)
    return {r.action for r in rows if r.feature.startswith("filters")}


def test_reads_are_included_by_default(db_session, repo, entries):
    actions = _actions(db_session, repo)
    assert "GET_ALL_ENTITY_RELATIONSHIPS" in actions
    assert "LIST" in actions
    assert "view" in actions
    assert "SPARQL_QUERY" in actions


def test_include_reads_false_hides_read_events(db_session, repo, entries):
    actions = _actions(db_session, repo, include_reads=False)
    assert actions.isdisjoint({"GET_ALL_ENTITY_RELATIONSHIPS", "LIST", "view", "SPARQL_QUERY"})
    assert {"CREATE", "UPDATE", "DELETE_ASSET", "deleted"} <= actions


def test_count_matches_list_when_reads_hidden(db_session, repo, entries):
    visible = _actions(db_session, repo, include_reads=False)
    count = repo.get_multi_count(db_session, include_reads=False, feature="filters-test-contracts")
    assert count == len([r for r in entries if r.feature == "filters-test-contracts"
                         and r.action not in {"GET_ALL_ENTITY_RELATIONSHIPS", "LIST", "view", "SPARQL_QUERY"}])
    assert visible  # sanity


@pytest.mark.parametrize("action_type, expected", [
    ("create", {"CREATE", "create", "SEMANTIC_LINK_ADD"}),
    ("update", {"UPDATE", "CONNECTION_UPDATE", "REPLACE_MEMBERS"}),
    ("approve", {"HANDLE_REQUEST", "MERGE_APPROVED"}),
    ("delete", {"DELETE_ASSET", "REMOVE_OWNER", "deleted"}),
])
def test_action_type_buckets(db_session, repo, entries, action_type, expected):
    assert _actions(db_session, repo, action_type=action_type) == expected


def test_action_type_combines_with_reads_filter(db_session, repo, entries):
    # GET-style names never fall into a write bucket, so reads stay hidden either way
    assert _actions(db_session, repo, action_type="delete", include_reads=False) == {
        "DELETE_ASSET", "REMOVE_OWNER", "deleted"}


def test_feature_filter_treats_underscore_and_dash_alike(db_session, repo, entries):
    dash = repo.get_multi_count(db_session, feature="filters-test-products")
    underscore = repo.get_multi_count(db_session, feature="filters_test_products")
    assert dash == underscore == 4


def test_feature_filter_matches_underscore_rows(db_session, repo, entries):
    rows = repo.get_multi(db_session, feature="filters-test-mixed", limit=1000)
    assert [r.action for r in rows] == ["create"]


def test_distinct_features_are_normalised(db_session, repo, entries):
    features = repo.get_distinct_features(db_session)
    assert "filters-test-mixed" in features
    assert "filters_test_mixed" not in features
    assert features == sorted(set(features))
