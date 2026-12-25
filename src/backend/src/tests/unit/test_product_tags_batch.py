"""Product-list tag reads stay bounded and preserve the single-read response."""

import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from src.controller.data_products_manager import DataProductsManager
from src.db_models.data_products import CustomPropertyDb, DataProductDb, DescriptionDb
from src.db_models.tags import EntityTagAssociationDb, TagDb, TagNamespaceDb
from src.db_models.teams import TeamDb


@contextmanager
def capture_tag_sql(db):
    connection = db.connection()
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT") and re.search(
            r"\bentity_tag_associations\b", statement, re.I
        ):
            statements.append((statement, parameters))

    event.listen(connection, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(connection, "before_cursor_execute", record)


def add_product(db, *, age=0, family=None, status="active", draft_owner=None, owner=None):
    product_id = str(uuid4())
    row = DataProductDb(
        id=product_id,
        name=f"Operational metrics {age}",
        status=status,
        version="1.0.0",
        version_family_id=family or product_id,
        draft_owner_id=draft_owner,
        owner_team_id=owner,
        created_at=datetime(2026, 1, 1) + timedelta(seconds=age),
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def tags(db_session):
    result = []
    for namespace_name, status in [
        ("governance", "active"),
        ("operations", "draft"),
        ("legacy", "deprecated"),
    ]:
        namespace = TagNamespaceDb(id=uuid4(), name=namespace_name)
        tag = TagDb(id=uuid4(), name="classification", namespace_id=namespace.id, status=status)
        db_session.add_all([namespace, tag])
        result.append(tag)
    db_session.flush()
    return result


def assign_tags(db, product_id, tags, *, entity_type="data_product"):
    for index, tag in enumerate(tags):
        db.add(
            EntityTagAssociationDb(
                entity_id=product_id,
                entity_type=entity_type,
                tag_id=tag.id,
                assigned_value=["confidential", "", None][index % 3],
                assigned_by="steward@example.com" if index != 2 else None,
                assigned_at=datetime(2026, 2, 3, 4, 5, index),
            )
        )
    db.flush()


@pytest.mark.parametrize("count", [0, 1, 12, 500, 501, 1001])
def test_list_tag_queries_are_bounded_by_chunks(db_session, tags, count):
    ids = [str(uuid4()) for _ in range(count)]
    if ids:
        db_session.execute(
            DataProductDb.__table__.insert(),
            [
                {
                    "id": pid,
                    "name": "Metrics",
                    "status": "active",
                    "version": "1.0.0",
                    "version_family_id": pid,
                }
                for pid in ids
            ],
        )
        # A shared tag, products without tags, and a tagged row in the last chunk.
        for pid in dict.fromkeys([ids[0], ids[-1]]):
            assign_tags(db_session, pid, tags)
    manager = DataProductsManager(db_session, tags_manager=Mock())
    with (
        patch.object(
            manager._entity_tag_repo,
            "get_assigned_tags_for_entity",
            wraps=manager._entity_tag_repo.get_assigned_tags_for_entity,
        ) as single,
        capture_tag_sql(db_session) as statements,
    ):
        listed = manager.list_products(is_admin=True)
    assert len(listed) == count
    assert len(statements) == (count + 499) // 500
    assert all(len(params) <= 501 for _, params in statements)  # IDs plus entity_type
    single.assert_not_called()
    by_id = {p.id: p for p in listed}
    for pid in ids:
        assert len(by_id[pid].tags) == (3 if pid in {ids[0], ids[-1]} else 0)


def test_list_preserves_full_json_and_assigned_tag_metadata(db_session, tags):
    rows = [add_product(db_session, age=i) for i in range(4)]
    assign_tags(db_session, rows[0].id, tags)
    assign_tags(db_session, rows[1].id, tags[:1])
    # The same entity ID in another polymorphic kind must not leak its tags.
    assign_tags(db_session, rows[2].id, tags, entity_type="project")
    db_session.add(DescriptionDb(product_id=rows[0].id, purpose="Operational reporting"))
    db_session.add(CustomPropertyDb(product_id=rows[0].id, property="cadence", value="daily"))
    db_session.flush()
    manager = DataProductsManager(db_session, tags_manager=Mock())
    listed = manager.list_products(is_admin=True)
    with capture_tag_sql(db_session) as single_statements:
        legacy = [manager._load_product_with_tags(row) for row in rows]
    assert len(single_statements) == len(rows)  # Positive control for the SQL counter.
    for product in legacy:
        product.version_count = 1
    assert {p.id: p.model_dump(mode="json") for p in listed} == {
        p.id: p.model_dump(mode="json") for p in legacy
    }
    # Find by ID rather than relying on product list ordering.
    wire_tags = {
        t["namespace_name"]: t
        for p in listed
        if p.id == rows[0].id
        for t in p.model_dump(mode="json")["tags"]
    }
    for index, namespace in enumerate(["governance", "operations", "legacy"]):
        assert wire_tags[namespace] == {
            "tag_id": str(tags[index].id),
            "tag_name": "classification",
            "namespace_id": str(tags[index].namespace_id),
            "namespace_name": namespace,
            "status": ["active", "draft", "deprecated"][index],
            "fully_qualified_name": f"{namespace}/classification",
            "assigned_value": ["confidential", "", None][index],
            "assigned_by": "steward@example.com" if index != 2 else None,
            "assigned_at": datetime(2026, 2, 3, 4, 5, index).isoformat(),
        }


@pytest.mark.parametrize("is_admin", [False, True])
@pytest.mark.parametrize("include_history", [False, True])
def test_tags_follow_visibility_family_collapse_and_paging(
    db_session, tags, is_admin, include_history
):
    family = str(uuid4())
    owner = str(uuid4())
    db_session.add(TeamDb(id=owner, name="Operations", created_by="test", updated_by="test"))
    db_session.flush()
    rows = [
        add_product(db_session, family=family, age=1, owner=owner),
        add_product(db_session, family=family, age=2, status="draft", owner=owner),
        add_product(db_session, age=3, status="draft", draft_owner="reader@example.com"),
        add_product(db_session, age=4, status="draft", draft_owner="other@example.com"),
        add_product(db_session, age=5, owner=owner),
    ]
    for row in rows:
        assign_tags(db_session, row.id, tags)
    manager = DataProductsManager(db_session, tags_manager=Mock())
    scope = {
        "is_admin": is_admin,
        "include_history": include_history,
        "caller_email": "reader@example.com",
        "caller_team_ids": [owner],
    }
    visible = manager.list_products(**scope)
    assert (rows[3].id in {p.id for p in visible}) == is_admin
    assert rows[1].id in {p.id for p in visible}
    assert len(visible) == (5 if include_history else 4) - (0 if is_admin else 1)
    expected = visible[1:3]
    with (
        patch.object(
            manager._entity_tag_repo,
            "get_assigned_tags_for_entities",
            wraps=manager._entity_tag_repo.get_assigned_tags_for_entities,
        ) as batch,
        capture_tag_sql(db_session) as statements,
    ):
        page = manager.list_products(skip=1, limit=2, **scope)
    assert [p.model_dump(mode="json") for p in page] == [
        p.model_dump(mode="json") for p in expected
    ]
    batch.assert_called_once()
    assert set(batch.call_args.kwargs["entity_ids"]) == {p.id for p in expected}
    assert batch.call_args.kwargs["entity_type"] == "data_product"
    assert len(statements) == 1


@pytest.mark.parametrize(
    "scope", [{}, {"is_admin": True, "limit": 0}, {"is_admin": True, "skip": 10}]
)
def test_empty_or_invisible_page_skips_tag_reads(db_session, tags, scope):
    row = add_product(db_session, status="draft", draft_owner="other@example.com")
    assign_tags(db_session, row.id, tags)
    manager = DataProductsManager(db_session, tags_manager=Mock())
    with capture_tag_sql(db_session) as statements:
        assert manager.list_products(**scope) == []
    assert statements == []


def test_disabled_tags_manager_skips_reads_even_for_tagged_products(db_session, tags):
    row = add_product(db_session)
    assign_tags(db_session, row.id, tags)
    manager = DataProductsManager(db_session)
    with capture_tag_sql(db_session) as statements:
        listed = manager.list_products(is_admin=True)
        single = manager._load_product_with_tags(row)
    assert len(listed) == 1
    assert listed[0].tags == single.tags == []
    assert statements == []


@pytest.mark.parametrize("preloaded", [None, []])
def test_helper_distinguishes_no_preload_from_empty_tags(db_session, tags, preloaded):
    row = add_product(db_session)
    assign_tags(db_session, row.id, tags)
    manager = DataProductsManager(db_session, tags_manager=Mock())
    with capture_tag_sql(db_session) as statements:
        product = manager._load_product_with_tags(row, preloaded_tags=preloaded)
    assert len(statements) == (1 if preloaded is None else 0)
    assert len(product.tags) == (3 if preloaded is None else 0)


def test_single_product_keeps_single_tag_query(db_session, tags):
    row = add_product(db_session)
    assign_tags(db_session, row.id, tags)
    manager = DataProductsManager(db_session, tags_manager=Mock())
    with (
        patch.object(manager._entity_tag_repo, "get_assigned_tags_for_entities") as batch,
        capture_tag_sql(db_session) as statements,
    ):
        product = manager.get_product(row.id)
    batch.assert_not_called()
    assert len(statements) == 1
    assert {t.tag_id for t in product.tags} == {t.id for t in tags}


def test_batch_sql_failure_recovers_before_single_read_fallback(db_session, tags):
    row = add_product(db_session)
    assign_tags(db_session, row.id, tags)
    manager = DataProductsManager(db_session, tags_manager=Mock())
    expected = manager._load_product_with_tags(row)
    expected.version_count = 1
    outer = db_session.get_transaction()

    def fail_batch(db, **kwargs):
        assert db.in_nested_transaction()
        db.execute(text("SELECT * FROM synthetic_missing_product_tag_batch_table"))

    with patch.object(
        manager._entity_tag_repo, "get_assigned_tags_for_entities", side_effect=fail_batch
    ):
        listed = manager.list_products(is_admin=True)
    assert [p.model_dump(mode="json") for p in listed] == [expected.model_dump(mode="json")]
    assert db_session.get_transaction() is outer
    assert outer.is_active
    assert not db_session.in_nested_transaction()
    assert db_session.execute(text("SELECT 1")).scalar_one() == 1


def test_malformed_tag_does_not_drop_other_products_tags(db_session, tags):
    good = add_product(db_session)
    bad = add_product(db_session, age=1)
    assign_tags(db_session, good.id, tags[:1])
    assign_tags(db_session, bad.id, tags[1:2])
    tags[1].status = "invalid-legacy-status"
    db_session.flush()
    manager = DataProductsManager(db_session, tags_manager=Mock())
    listed = {p.id: p for p in manager.list_products(is_admin=True)}
    assert [t.tag_id for t in listed[good.id].tags] == [tags[0].id]
    assert listed[bad.id].tags == []
