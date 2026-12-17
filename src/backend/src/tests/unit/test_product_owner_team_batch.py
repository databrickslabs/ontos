"""Owner-name enrichment must preserve responses without loading teams per row."""

import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from src.controller.data_products_manager import DataProductsManager
from src.db_models.data_products import CustomPropertyDb, DataProductDb, DescriptionDb
from src.db_models.teams import TeamDb, TeamMemberDb
from src.repositories.teams_repository import team_repo


@contextmanager
def capture_sql(db):
    """Listen only for this test's connection, leaving concurrent runners alone."""
    connection = db.connection()
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append((statement, parameters))

    event.listen(connection, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(connection, "before_cursor_execute", record)


def team_queries(statements):
    return [
        (sql, params)
        for sql, params in statements
        if re.search(r"\b(?:FROM|JOIN)\s+teams\b", sql, re.I)
    ]


def assert_no_members(statements):
    assert not any(re.search(r"\bteam_members\b", sql, re.I) for sql, _ in statements)


def add_team(db, name="Operations"):
    team_id = str(uuid4())
    db.add(TeamDb(id=team_id, name=name, created_by="test", updated_by="test"))
    db.add(
        TeamMemberDb(
            id=str(uuid4()),
            team_id=team_id,
            member_type="user",
            member_identifier="owner@example.com",
            added_by="test",
        )
    )
    db.flush()
    return team_id


def add_product(
    db, *, owner=None, name="Metrics", family=None, status="active", draft_owner=None, age=0
):
    product_id = str(uuid4())
    row = DataProductDb(
        id=product_id,
        name=name,
        status=status,
        version="1.0.0",
        version_family_id=family or product_id,
        owner_team_id=owner,
        draft_owner_id=draft_owner,
        created_at=datetime(2026, 1, 1) + timedelta(seconds=age),
    )
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize("count", [1, 500, 501, 1001])
def test_names_projection_deduplicates_and_chunks(db_session, count):
    ids = [str(uuid4()) for _ in range(count)]
    expected = {team_id: f"Operations {i}" for i, team_id in enumerate(ids)}
    db_session.execute(
        TeamDb.__table__.insert(),
        [
            {"id": team_id, "name": name, "created_by": "test", "updated_by": "test"}
            for team_id, name in expected.items()
        ],
    )
    # A one-shot iterable with duplicates across chunk boundaries.
    with capture_sql(db_session) as statements:
        actual = team_repo.get_names_by_ids(db_session, ids=iter(ids + ids + ids[:1]))
    assert actual == expected
    queries = team_queries(statements)
    assert len(queries) == (count + 499) // 500
    assert sorted(len(params) for _, params in queries) == sorted(
        [500] * (count // 500) + ([count % 500] if count % 500 else [])
    )
    for sql, _ in queries:
        projection = sql.split("FROM", 1)[0].lower()
        assert "teams.id" in projection and "teams.name" in projection
        assert "teams.description" not in projection
        assert "teams.created_by" not in projection
    assert_no_members(statements)


def test_names_empty_input_executes_no_sql(db_session):
    with capture_sql(db_session) as statements:
        assert team_repo.get_names_by_ids(db_session, ids=iter(())) == {}
    assert statements == []


def test_names_omit_missing_ids(db_session):
    team_id = add_team(db_session)
    missing = str(uuid4())
    with capture_sql(db_session) as statements:
        assert team_repo.get_names_by_ids(db_session, ids=[missing, team_id, missing, team_id]) == {
            team_id: "Operations"
        }
    assert len(team_queries(statements)) == 1
    assert_no_members(statements)


def test_names_normalize_uuid_spellings_before_deduplication(db_session):
    team_id = add_team(db_session)
    spellings = [team_id, team_id.upper(), team_id.replace("-", ""), "{" + team_id + "}"]
    with capture_sql(db_session) as statements:
        names = team_repo.get_names_by_ids(db_session, ids=iter(spellings * 501))
    assert names == {team_id: "Operations"}
    queries = team_queries(statements)
    assert len(queries) == 1
    assert tuple(queries[0][1]) == (team_id,)
    assert_no_members(statements)


def test_names_invalid_ids_are_skipped_even_if_a_legacy_team_matches(db_session):
    invalid = "legacy-invalid-team-id"
    db_session.add(
        TeamDb(id=invalid, name="Legacy Operations", created_by="test", updated_by="test")
    )
    db_session.flush()
    with capture_sql(db_session) as statements:
        assert team_repo.get_names_by_ids(db_session, ids=[invalid, "", "invalid"]) == {}
    assert statements == []


@pytest.mark.parametrize("spelling", ["uppercase", "compact", "braced", "invalid"])
def test_list_and_single_helper_preserve_uuid_spelling_and_owner_name(db_session, spelling):
    team_id = add_team(db_session)
    owner_id = {
        "uppercase": team_id.upper(),
        "compact": team_id.replace("-", ""),
        "braced": "{" + team_id + "}",
        "invalid": "legacy-invalid-team-id",
    }[spelling]
    # Deliberately represent a legacy/noncanonical owner reference in SQLite.
    row = add_product(db_session, owner=owner_id)
    manager = DataProductsManager(db_session)
    single = manager._load_product_with_tags(row)
    single.version_count = 1
    with (
        patch.object(team_repo, "get", wraps=team_repo.get) as get,
        capture_sql(db_session) as statements,
    ):
        listed = manager.list_products(is_admin=True)
    assert len(listed) == 1
    assert listed[0].owner_team_id == owner_id
    assert listed[0].owner_team_name == (None if spelling == "invalid" else "Operations")
    assert listed[0].model_dump(mode="json", by_alias=True) == single.model_dump(
        mode="json", by_alias=True
    )
    get.assert_not_called()
    assert len(team_queries(statements)) == (0 if spelling == "invalid" else 1)
    assert_no_members(statements)


def test_batch_sql_failure_returns_rows_without_names_and_preserves_transaction(db_session):
    team_id = add_team(db_session)
    rows = [
        add_product(db_session, owner=owner, name=f"Metrics {i}")
        for i, owner in enumerate([team_id, team_id, str(uuid4()), None])
    ]
    expected_ids = {row.id for row in rows}
    manager = DataProductsManager(db_session)
    outer_transaction = db_session.get_transaction()

    def fail_batch(db, *, ids):
        assert set(ids) == {row.owner_team_id for row in rows if row.owner_team_id}
        assert db.in_nested_transaction()
        # Let the driver raise a real SQLAlchemyError inside the savepoint.
        db.execute(text("SELECT * FROM synthetic_missing_owner_team_batch_table"))
        pytest.fail("The synthetic missing table must produce a database error")

    with (
        patch.object(team_repo, "get_names_by_ids", side_effect=fail_batch) as batch,
        patch.object(team_repo, "get", wraps=team_repo.get) as get,
        patch.object(db_session, "rollback", wraps=db_session.rollback) as rollback,
        capture_sql(db_session) as statements,
    ):
        listed = manager.list_products(is_admin=True)
    batch.assert_called_once()
    get.assert_not_called()
    rollback.assert_not_called()
    assert {product.id for product in listed} == expected_ids
    assert all(product.owner_team_name is None for product in listed)
    assert {product.id: product.owner_team_id for product in listed} == {
        row.id: row.owner_team_id for row in rows
    }
    assert any("synthetic_missing_owner_team_batch_table" in sql for sql, _ in statements)
    assert team_queries(statements) == []
    assert_no_members(statements)
    assert db_session.get_transaction() is outer_transaction
    assert outer_transaction.is_active
    assert not db_session.in_nested_transaction()
    assert db_session.execute(text("SELECT 1")).scalar_one() == 1
    # Uncommitted pre-savepoint data remains readable: no outer rollback occurred.
    assert {row.id for row in db_session.query(DataProductDb).all()} == expected_ids
    assert db_session.query(TeamDb.name).filter(TeamDb.id == team_id).scalar() == "Operations"


@pytest.mark.parametrize(
    "preloaded,expected,gets",
    [
        (None, "Operations", 1),
        ({}, None, 0),
        ({"supplied": "Preloaded Operations"}, "Preloaded Operations", 0),
    ],
)
def test_helper_none_falls_back_but_empty_map_is_authoritative(
    db_session, preloaded, expected, gets
):
    team_id = add_team(db_session)
    row = add_product(db_session, owner=team_id)
    manager = DataProductsManager(db_session)
    names = {team_id: preloaded["supplied"]} if preloaded else preloaded
    with (
        patch.object(team_repo, "get", wraps=team_repo.get) as single,
        capture_sql(db_session) as statements,
    ):
        result = manager._load_product_with_tags(
            row, preloaded_domains=[], preloaded_owner_team_names=names
        )
    assert result.owner_team_name == expected
    assert result.owner_team_id == team_id
    assert single.call_count == gets
    assert len(team_queries(statements)) == gets
    if gets:
        # Positive control: the old full-team read really loads membership.
        assert any(re.search(r"\bteam_members\b", sql) for sql, _ in statements)
    else:
        assert_no_members(statements)


@pytest.mark.parametrize("distinct", [False, True])
def test_list_owner_names_no_n_plus_one_and_full_json_equivalence(db_session, distinct):
    shared = add_team(db_session)
    owners = [add_team(db_session, f"Analytics {i}") if distinct else shared for i in range(12)]
    missing = str(uuid4())
    rows = [
        add_product(db_session, owner=owner, name=f"Metrics {i}", age=i)
        for i, owner in enumerate(owners + [missing, None])
    ]
    # Include non-owner content so equality covers more than empty models.
    db_session.add(DescriptionDb(product_id=rows[0].id, purpose="Operational reporting"))
    db_session.add(
        CustomPropertyDb(product_id=rows[0].id, property="refreshCadence", value="daily")
    )
    db_session.flush()
    db_session.expire_all()
    manager = DataProductsManager(db_session)
    with capture_sql(db_session) as statements:
        listed = manager.list_products(is_admin=True)
    assert len(team_queries(statements)) == 1
    assert_no_members(statements)
    assert {p.id for p in listed} == {row.id for row in rows}
    expected_names = {shared: "Operations"}
    if distinct:
        expected_names.update({owner: f"Analytics {i}" for i, owner in enumerate(owners)})
    assert {p.id: p.owner_team_name for p in listed} == {
        row.id: expected_names.get(row.owner_team_id) for row in rows
    }
    # Compare the complete wire representation against the unchanged single-row
    # helper, including nulls, metadata and list-only version counts.
    legacy = []
    with capture_sql(db_session) as legacy_statements:
        for row in rows:
            product = manager._load_product_with_tags(row)
            product.version_count = 1
            legacy.append(product)
    assert len(team_queries(legacy_statements)) == len(owners) + 1
    assert {p.id: p.model_dump(mode="json", by_alias=True) for p in listed} == {
        p.id: p.model_dump(mode="json", by_alias=True) for p in legacy
    }


@pytest.mark.parametrize("is_admin", [False, True])
@pytest.mark.parametrize("include_history", [False, True])
def test_batch_uses_only_visible_page_after_family_collapse(db_session, is_admin, include_history):
    owned = add_team(db_session, "Owned Operations")
    other = add_team(db_session, "Other Operations")
    family = str(uuid4())
    add_product(db_session, owner=owned, family=family, status="active", age=1)
    add_product(db_session, owner=owned, family=family, status="draft", age=2)
    add_product(
        db_session,
        owner=other,
        name="Personal metrics",
        status="draft",
        draft_owner="owner@example.com",
        age=3,
    )
    hidden = add_product(
        db_session,
        owner=other,
        name="Private metrics",
        status="draft",
        draft_owner="someone@example.com",
        age=4,
    )
    add_product(db_session, owner=owned, name="Daily metrics", age=5)
    db_session.expire_all()
    manager = DataProductsManager(db_session)
    scope = {
        "is_admin": is_admin,
        "caller_email": "owner@example.com",
        "caller_team_ids": [owned],
        "include_history": include_history,
    }
    all_visible = manager.list_products(**scope)
    assert (hidden.id in {p.id for p in all_visible}) == is_admin
    assert len(all_visible) == (5 if include_history else 4) - (0 if is_admin else 1)
    expected_page = all_visible[1:3]
    with (
        patch.object(team_repo, "get_names_by_ids", wraps=team_repo.get_names_by_ids) as batch,
        capture_sql(db_session) as statements,
    ):
        page = manager.list_products(skip=1, limit=2, **scope)
    assert [p.model_dump(mode="json") for p in page] == [
        p.model_dump(mode="json") for p in expected_page
    ]
    batch.assert_called_once()
    assert set(batch.call_args.kwargs["ids"]) == {
        p.owner_team_id for p in expected_page if p.owner_team_id
    }
    assert len(team_queries(statements)) == 1
    assert_no_members(statements)


@pytest.mark.parametrize(
    "scope", [{}, {"is_admin": True, "limit": 0}, {"is_admin": True, "skip": 100}]
)
def test_empty_or_invisible_page_has_no_owner_queries(db_session, scope):
    team_id = add_team(db_session)
    add_product(db_session, owner=team_id)
    manager = DataProductsManager(db_session)
    with capture_sql(db_session) as statements:
        assert manager.list_products(**scope) == []
    assert team_queries(statements) == []
    assert_no_members(statements)
