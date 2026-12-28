"""Who ends the transaction of a product create, through the routes (#1386).

An ODPS import owns its transaction: each product is written in a savepoint
and committed once complete, so one that fails after all its writes leaves no
product, tags, change log entries, domains or domain links, and the others
persist. A single create commits once.
"""
import json
import uuid

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from src.app import app
from src.db_models.change_log import ChangeLogDb
from src.db_models.data_domains import DataDomain
from src.db_models.data_products import DataProductDb
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.db_models.tags import EntityTagAssociationDb

pytestmark = pytest.mark.usefixtures("seeded_product_types")


def _product(name: str, **extra) -> dict:
    return {
        "apiVersion": "v1.0.0", "kind": "DataProduct", "name": name, "version": "1.0.0",
        "status": "draft", "productType": "sourceAligned", "owner": "test@example.com",
        **extra,
    }


def _entity_ids(db_session, model) -> set:
    return {
        entity_id for (entity_id,) in
        db_session.query(model.entity_id).filter(model.entity_type == "data_product")
    }


@pytest.fixture
def commits_in_create(monkeypatch):
    """The commits (of a whole transaction, not a savepoint) made while
    ``create_product`` runs."""
    manager = app.state.data_products_manager
    real = manager.create_product
    state = {"inside": False, "commits": 0}

    def count(session):
        if state["inside"] and not session.in_nested_transaction():
            state["commits"] += 1

    def create_product(*args, **kwargs):
        state["inside"] = True
        try:
            return real(*args, **kwargs)
        finally:
            state["inside"] = False

    monkeypatch.setattr(manager, "create_product", create_product)
    event.listen(Session, "after_commit", count)
    try:
        yield state
    finally:
        event.remove(Session, "after_commit", count)


def test_an_import_keeps_the_others_when_one_fails_after_its_writes(
    client, db_session, monkeypatch,
):
    manager = app.state.data_products_manager
    real_index = manager._update_search_index

    def failing_for_b(product):
        # After the product, its tags, domain link and change log are written
        if product.name == "Import B":
            raise RuntimeError("index unavailable")
        return real_index(product)

    monkeypatch.setattr(manager, "_update_search_index", failing_for_b)
    products = [
        _product(name, tags=[f"tag-{suffix}"], domain=f"Domain {suffix}")
        for name, suffix in (("Import A", "a"), ("Import B", "b"), ("Import C", "c"))
    ]
    files = {"files": ("products.json", json.dumps(products).encode(), "application/json")}

    response = client.post(
        "/api/data-products/upload", files=files, data={"create_missing_domains": "true"},
    )

    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["status"] for item in items] == ["created", "failed", "created"]
    kept = {items[0]["entity_id"], items[2]["entity_id"]}
    names = {name for (name,) in db_session.query(DataProductDb.name)}
    assert names == {"Import A", "Import C"}
    assert _entity_ids(db_session, EntityTagAssociationDb) == kept
    assert _entity_ids(db_session, EntityDomainAssociationDb) == kept
    assert _entity_ids(db_session, ChangeLogDb) == kept
    domains = {name for (name,) in db_session.query(DataDomain.name)}
    assert {"Domain a", "Domain c"} <= domains
    assert "Domain b" not in domains


def test_an_imported_product_is_not_committed_inside_its_create(client, commits_in_create):
    files = {"files": (
        "products.json",
        json.dumps([_product("Import A", tags=["t-a"]), _product("Import B")]).encode(),
        "application/json",
    )}

    response = client.post("/api/data-products/upload", files=files)

    assert response.status_code == 200, response.text
    assert response.json()["created"] == 2
    assert commits_in_create["commits"] == 0


def test_a_single_create_commits_once(client, db_session, commits_in_create):
    payload = _product("Single", id=str(uuid.uuid4()), tags=["single-tag"])

    response = client.post("/api/data-products", json=payload)

    assert response.status_code in (200, 201), response.text
    body = response.json()
    assert [tag["tag_name"] for tag in body["tags"]] == ["single-tag"]
    assert commits_in_create["commits"] == 1
    product_id = body["id"]
    assert db_session.get(DataProductDb, product_id) is not None
    assert _entity_ids(db_session, EntityTagAssociationDb) == {product_id}
    actions = {
        action for (action,) in
        db_session.query(ChangeLogDb.action).filter(ChangeLogDb.entity_id == product_id)
    }
    assert actions == {"CREATE", "TAGS_SET"}
