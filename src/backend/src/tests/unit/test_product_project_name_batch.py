"""Project-name enrichment preserves list responses with bounded projection queries."""

import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from src.controller.data_products_manager import DataProductsManager
from src.db_models.data_products import CustomPropertyDb, DataProductDb, DescriptionDb
from src.db_models.projects import ProjectDb
from src.repositories.projects_repository import project_repo


@contextmanager
def capture_sql(db):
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


def project_queries(statements):
    return [
        (sql, params)
        for sql, params in statements
        if re.search(r"\b(?:FROM|JOIN)\s+projects\b", sql, re.I)
    ]


def assert_no_project_teams(statements):
    assert not any(re.search(r"\bproject_teams\b", sql, re.I) for sql, _ in statements)


def add_project(db, *, project_id=None, name="Operations"):
    project_id = project_id or str(uuid4())
    db.add(
        ProjectDb(
            id=project_id,
            name=name,
            title="A different display title",
            created_by="test",
            updated_by="test",
        )
    )
    db.flush()
    return project_id


def add_product(db, *, project=None, family=None, status="active", draft_owner=None, age=0):
    product_id = str(uuid4())
    row = DataProductDb(
        id=product_id,
        name=f"Metrics {age}",
        status=status,
        version="1.0.0",
        version_family_id=family or product_id,
        project_id=project,
        draft_owner_id=draft_owner,
        created_at=datetime(2026, 1, 1) + timedelta(seconds=age),
    )
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize("count", [1, 500, 501, 1001])
def test_names_projection_deduplicates_and_chunks(db_session, count):
    expected = {str(uuid4()): f"Operations {i}" for i in range(count)}
    db_session.execute(
        ProjectDb.__table__.insert(),
        [
            {"id": project_id, "name": name, "created_by": "test", "updated_by": "test"}
            for project_id, name in expected.items()
        ],
    )
    ids = list(expected)
    with capture_sql(db_session) as statements:
        actual = project_repo.get_names_by_ids(db_session, ids=iter(ids + ids + ids[:1]))
    assert actual == expected
    queries = project_queries(statements)
    assert len(queries) == (count + 499) // 500
    assert sorted(len(params) for _, params in queries) == sorted(
        [500] * (count // 500) + ([count % 500] if count % 500 else [])
    )
    for sql, _ in queries:
        projection = sql.split("FROM", 1)[0].lower()
        assert "projects.id" in projection and "projects.name" in projection
        assert "projects.title" not in projection
        assert "projects.description" not in projection
    assert_no_project_teams(statements)


def test_names_empty_input_executes_no_sql(db_session):
    with capture_sql(db_session) as statements:
        assert project_repo.get_names_by_ids(db_session, ids=iter(())) == {}
    assert statements == []


@pytest.mark.parametrize("count", [1, 12, 501, 1001])
@pytest.mark.parametrize("distinct", [False, True])
def test_list_project_query_count_grows_by_chunks(db_session, count, distinct):
    projects = [
        add_project(db_session, name=f"Operations {i}") for i in range(count if distinct else 1)
    ]
    ids = [str(uuid4()) for _ in range(count)]
    db_session.execute(
        DataProductDb.__table__.insert(),
        [
            {
                "id": product_id,
                "name": f"Metrics {i}",
                "status": "active",
                "version": "1.0.0",
                "version_family_id": product_id,
                "project_id": projects[i if distinct else 0],
            }
            for i, product_id in enumerate(ids)
        ],
    )
    with (
        patch.object(project_repo, "get", wraps=project_repo.get) as get,
        capture_sql(db_session) as statements,
    ):
        listed = DataProductsManager(db_session).list_products(is_admin=True)
    assert {p.id for p in listed} == set(ids)
    assert {p.project_id: p.project_name for p in listed} == {
        project_id: f"Operations {i}" for i, project_id in enumerate(projects)
    }
    assert len(project_queries(statements)) == (len(projects) + 499) // 500
    get.assert_not_called()
    assert_no_project_teams(statements)


def test_list_full_json_matches_single_reads_for_missing_and_string_ids(db_session):
    canonical = add_project(db_session, name="  Opérations / 分析  ")
    # Project IDs are String keys: preserve exact spellings and legacy non-UUID IDs.
    uppercase = add_project(db_session, project_id=canonical.upper(), name="Uppercase")
    legacy = add_project(db_session, project_id="legacy-project", name="Legacy")
    rows = [
        add_product(db_session, project=project, age=i)
        for i, project in enumerate(
            [
                canonical,
                canonical,
                uppercase,
                legacy,
                canonical.replace("-", ""),
                str(uuid4()),
                None,
                "",
            ]
        )
    ]
    db_session.add(DescriptionDb(product_id=rows[0].id, purpose="Operational reporting"))
    db_session.add(
        CustomPropertyDb(product_id=rows[0].id, property="refreshCadence", value="daily")
    )
    db_session.flush()
    db_session.expire_all()
    manager = DataProductsManager(db_session)
    with capture_sql(db_session) as statements:
        listed = manager.list_products(is_admin=True)
    assert len(project_queries(statements)) == 1
    assert_no_project_teams(statements)
    assert {p.id: p.project_name for p in listed} == dict(
        zip(
            [row.id for row in rows],
            [
                "  Opérations / 分析  ",
                "  Opérations / 分析  ",
                "Uppercase",
                "Legacy",
                None,
                None,
                None,
                None,
            ],
            strict=True,
        )
    )
    legacy_json = {}
    with capture_sql(db_session) as single_statements:
        for row in rows:
            product = manager._load_product_with_tags(row)
            product.version_count = 1
            legacy_json[product.id] = product.model_dump(mode="json")
    assert len(project_queries(single_statements)) == 6
    # Positive control: single-project reads still load the project-team relation.
    assert any(re.search(r"\bproject_teams\b", sql, re.I) for sql, _ in single_statements)
    assert {p.id: p.model_dump(mode="json") for p in listed} == legacy_json


@pytest.mark.parametrize("is_admin", [False, True])
@pytest.mark.parametrize("include_history", [False, True])
def test_batch_only_resolves_visible_selected_page(db_session, is_admin, include_history):
    projects = [add_project(db_session, name=f"Operations {i}") for i in range(5)]
    family = str(uuid4())
    old = add_product(db_session, project=projects[0], family=family, age=1)
    latest = add_product(db_session, project=projects[1], family=family, status="draft", age=2)
    personal = add_product(
        db_session, project=projects[2], status="draft", draft_owner="owner@example.com", age=3
    )
    hidden = add_product(
        db_session, project=projects[3], status="draft", draft_owner="someone@example.com", age=4
    )
    last = add_product(db_session, project=projects[4], age=5)
    manager = DataProductsManager(db_session)
    scope = {
        "is_admin": is_admin,
        "caller_email": "owner@example.com",
        "caller_project_ids": projects[:2] + projects[4:],
        "include_history": include_history,
    }
    all_visible = manager.list_products(**scope)
    expected_ids = {latest.id, personal.id, last.id}
    if is_admin:
        expected_ids.add(hidden.id)
    if include_history:
        expected_ids.add(old.id)
    assert {p.id for p in all_visible} == expected_ids
    expected_page = all_visible[1:3]
    with (
        patch.object(
            project_repo, "get_names_by_ids", wraps=project_repo.get_names_by_ids
        ) as batch,
        capture_sql(db_session) as statements,
    ):
        page = manager.list_products(skip=1, limit=2, **scope)
    assert [p.model_dump(mode="json") for p in page] == [
        p.model_dump(mode="json") for p in expected_page
    ]
    batch.assert_called_once()
    assert set(batch.call_args.kwargs["ids"]) == {p.project_id for p in expected_page}
    assert len(project_queries(statements)) == 1
    assert_no_project_teams(statements)


@pytest.mark.parametrize(
    "scope", [{}, {"is_admin": True, "limit": 0}, {"is_admin": True, "skip": 100}]
)
def test_empty_or_invisible_page_executes_no_project_queries(db_session, scope):
    project_id = add_project(db_session)
    add_product(db_session, project=project_id)
    with capture_sql(db_session) as statements:
        assert DataProductsManager(db_session).list_products(**scope) == []
    assert project_queries(statements) == []
    assert_no_project_teams(statements)


def test_unassigned_products_execute_no_project_queries(db_session):
    rows = [add_product(db_session, project=project, age=i) for i, project in enumerate([None, ""])]
    with capture_sql(db_session) as statements:
        listed = DataProductsManager(db_session).list_products(is_admin=True)
    assert {p.id for p in listed} == {row.id for row in rows}
    assert all(p.project_name is None for p in listed)
    assert project_queries(statements) == []


@pytest.mark.parametrize(
    "preloaded,expected,gets",
    [(None, "Operations", 1), ({}, None, 0), ({"supplied": "Preloaded"}, "Preloaded", 0)],
)
def test_helper_keeps_single_reads_and_treats_empty_map_as_authoritative(
    db_session, preloaded, expected, gets
):
    project_id = add_project(db_session)
    row = add_product(db_session, project=project_id)
    names = {project_id: preloaded["supplied"]} if preloaded else preloaded
    with patch.object(project_repo, "get", wraps=project_repo.get) as get:
        product = DataProductsManager(db_session)._load_product_with_tags(
            row, preloaded_domains=[], preloaded_project_names=names
        )
    assert product.project_id == project_id
    assert product.project_name == expected
    assert get.call_count == gets


@pytest.mark.parametrize("kind", ["sql", "unexpected"])
def test_batch_sql_failure_preserves_products_and_outer_transaction(db_session, kind):
    project_id = add_project(db_session)
    rows = [
        add_product(db_session, project=project, age=i)
        for i, project in enumerate([project_id, project_id, str(uuid4()), None])
    ]
    outer_transaction = db_session.get_transaction()

    def fail_batch(db, *, ids):
        assert set(ids) == {row.project_id for row in rows if row.project_id}
        assert db.in_nested_transaction()
        if kind == "unexpected":
            raise RuntimeError("controlled project batch failure")
        db.execute(text("SELECT * FROM synthetic_missing_project_name_batch_table"))
        pytest.fail("The missing table must raise a database error")

    with (
        patch.object(project_repo, "get_names_by_ids", side_effect=fail_batch) as batch,
        patch.object(project_repo, "get", wraps=project_repo.get) as get,
        patch.object(db_session, "rollback", wraps=db_session.rollback) as rollback,
    ):
        listed = DataProductsManager(db_session).list_products(is_admin=True)
    batch.assert_called_once()
    assert get.call_count == 3
    rollback.assert_not_called()
    assert {p.id: p.project_id for p in listed} == {row.id: row.project_id for row in rows}
    assert {p.id: p.project_name for p in listed} == {
        row.id: ("Operations" if row.project_id == project_id else None) for row in rows
    }
    assert db_session.get_transaction() is outer_transaction
    assert outer_transaction.is_active
    assert not db_session.in_nested_transaction()
    assert db_session.execute(text("SELECT 1")).scalar_one() == 1
    assert {row.id for row in db_session.query(DataProductDb).all()} == {row.id for row in rows}
