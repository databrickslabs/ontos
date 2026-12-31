"""Who may read a product's hierarchy, contracts, subscribers and readiness.

The routes that answer for one product apply the product's read rule
(``readable_product``): a product the caller can't read answers 404, like a missing
one, as the product page does:

- ``GET /api/data-products/{id}/hierarchy``: the product read rule only, as
  ``/assets`` (#347); the tree is the real one, read through the real asset rule
  lookups, so the owner of a draft without ``assets`` gets the whole tree of it;
- ``GET /api/data-products/{id}/contracts``, ``/subscribers``, ``/subscriber-count``
  and ``/api/data-products/{id}/readiness``;
- ``GET /api/data-products/by-contract/{contract_id}`` returns only the products
  the caller may read.

Outside the hierarchy, the manager's answers are stubbed: the routes' own logic is
what's under test.
"""

import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.controller.data_products_manager import DataProductsManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.data_products import DataProductDb
from src.db_models.entity_relationships import EntityRelationshipDb
from src.models.users import UserInfo

OWNER = "owner@example.com"
PERSONAS = {
    "owner": (OWNER, ["data-producers"]),  # Data Producer, the draft owner
    "other_producer": ("other-producer@example.com", ["data-producers"]),
    "consumer": ("consumer@example.com", ["data-consumers"]),
    "nobody": ("nobody@example.com", []),  # no data-products permission
}


@pytest.fixture
def as_persona(client):
    def _switch(persona):
        email, groups = PERSONAS[persona]

        async def _override():
            return UserInfo(username=email, email=email, user=email, ip="127.0.0.1", groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    yield _switch
    app.dependency_overrides.pop(get_user_details_from_sdk, None)


@pytest.fixture
def as_admin(client, mock_test_user):
    # The Admin role through the role switcher (no group maps to it in the tests)
    settings_manager = app.state.settings_manager
    admin = settings_manager.get_app_role_by_name("Admin")
    settings_manager.set_applied_role_override_for_user(
        mock_test_user.email, str(admin.id), caller_is_admin=True
    )
    yield client
    settings_manager.set_applied_role_override_for_user(mock_test_user.email, None)


@pytest.fixture
def products(db_session):
    # Savepoint: a 404 rolls the request's session back, not the test's data
    db_session.connection().begin_nested()
    rows = {
        "published": DataProductDb(
            id=str(uuid.uuid4()),
            name="pub",
            version="1.0.0",
            status="active",
            publication_scope="organization",
        ),
        "draft": DataProductDb(
            id=str(uuid.uuid4()),
            name="draft",
            version="0.1.0",
            status="draft",
            draft_owner_id=OWNER,
        ),
    }
    db_session.add_all(rows.values())
    db_session.flush()
    return {k: v.id for k, v in rows.items()}


@pytest.fixture
def trees(db_session, products):
    """Each product's real tree: a dataset with a table (two columns) and a view."""
    asset_type = AssetTypeDb(name=f"Type {uuid.uuid4().hex[:8]}", category="data")
    db_session.add(asset_type)
    db_session.flush()

    def asset(name):
        row = AssetDb(name=name, asset_type_id=asset_type.id, platform="databricks")
        db_session.add(row)
        db_session.flush()
        return str(row.id)

    def link(source_type, source_id, rel, target_type, target_id):
        db_session.add(EntityRelationshipDb(
            source_type=source_type, source_id=source_id, relationship_type=rel,
            target_type=target_type, target_id=target_id,
        ))

    out = {}
    for key, product_id in products.items():
        ids = {k: asset(f"{key} {k}") for k in ("dataset", "table", "view", "col1", "col2")}
        link("DataProduct", product_id, "hasDataset", "Dataset", ids["dataset"])
        link("Dataset", ids["dataset"], "hasTable", "Table", ids["table"])
        link("Dataset", ids["dataset"], "hasView", "View", ids["view"])
        link("Table", ids["table"], "hasColumn", "Column", ids["col1"])
        link("Table", ids["table"], "hasColumn", "Column", ids["col2"])
        out[key] = ids
    db_session.flush()
    return out


# --- GET /api/data-products/{id}/hierarchy -----------------------------------------------


def _tree(client, product_id):
    response = client.get(f"/api/data-products/{product_id}/hierarchy")
    assert response.status_code == 200, response.text
    ids = set()
    for d in response.json()["datasets"]:
        ids.add(d["dataset_id"])
        for item in (*d["tables"], *d["views"]):
            ids.add(item["id"])
            ids.update(c["id"] for c in item["columns"])
    return ids


def test_a_hierarchy_of_a_product_the_caller_cant_read_answers_404(
    as_persona, products, trees
):
    response = as_persona("consumer").get(f"/api/data-products/{products['draft']}/hierarchy")

    assert response.status_code == 404


def test_a_hierarchy_of_a_missing_product_answers_404(as_persona, products, trees):
    response = as_persona("consumer").get(f"/api/data-products/{uuid.uuid4()}/hierarchy")

    assert response.status_code == 404


def test_without_data_products_the_hierarchy_answer_is_403(as_persona, products, trees):
    response = as_persona("nobody").get(f"/api/data-products/{products['published']}/hierarchy")

    assert response.status_code == 403


def test_the_draft_owner_without_assets_gets_the_whole_tree_of_the_draft(
    as_persona, products, trees
):
    assert _tree(as_persona("owner"), products["draft"]) == set(trees["draft"].values())


def test_a_consumer_gets_the_tree_of_a_published_product(as_persona, products, trees):
    assert _tree(as_persona("consumer"), products["published"]) == set(
        trees["published"].values()
    )


def test_an_admin_gets_the_whole_tree(as_admin, products, trees):
    assert _tree(as_admin, products["draft"]) == set(trees["draft"].values())


# --- GET /api/data-products/{id}/contracts -----------------------------------------------


@pytest.fixture
def contracts(monkeypatch):
    monkeypatch.setattr(
        DataProductsManager, "get_contracts_for_product", lambda self, product_id: ["c-1"]
    )


def test_the_contracts_of_a_product_the_caller_cant_read_answer_404(
    as_persona, products, contracts
):
    response = as_persona("consumer").get(f"/api/data-products/{products['draft']}/contracts")

    assert response.status_code == 404


def test_the_contracts_of_a_missing_product_answer_404(as_persona, products, contracts):
    response = as_persona("consumer").get(f"/api/data-products/{uuid.uuid4()}/contracts")

    assert response.status_code == 404


def test_the_contracts_of_a_published_product_are_returned(as_persona, products, contracts):
    response = as_persona("consumer").get(f"/api/data-products/{products['published']}/contracts")

    assert response.status_code == 200, response.text
    assert response.json() == ["c-1"]


def test_the_draft_owner_gets_the_contracts_of_the_draft(as_persona, products, contracts):
    response = as_persona("owner").get(f"/api/data-products/{products['draft']}/contracts")

    assert response.status_code == 200, response.text
    assert response.json() == ["c-1"]


# --- GET /api/data-products/{id}/subscribers and /subscriber-count -----------------------


@pytest.fixture
def subscribers(monkeypatch):
    monkeypatch.setattr(
        DataProductsManager,
        "get_subscribers",
        lambda self, product_id, skip=0, limit=None, db=None: {
            "product_id": product_id,
            "subscriber_count": 0,
            "subscribers": [],
        },
    )
    monkeypatch.setattr(
        DataProductsManager, "get_subscriber_count", lambda self, product_id, db=None: 3
    )


def test_the_subscribers_of_a_product_the_caller_cant_read_answer_404(
    as_persona, products, subscribers
):
    # A producer who isn't the owner: data-products Read/Write, but not the draft's reader
    response = as_persona("other_producer").get(
        f"/api/data-products/{products['draft']}/subscribers"
    )

    assert response.status_code == 404


def test_the_draft_owner_gets_the_subscribers_of_the_draft(as_persona, products, subscribers):
    response = as_persona("owner").get(f"/api/data-products/{products['draft']}/subscribers")

    assert response.status_code == 200, response.text


def test_the_subscriber_count_of_a_product_the_caller_cant_read_answers_404(
    as_persona, products, subscribers
):
    response = as_persona("consumer").get(
        f"/api/data-products/{products['draft']}/subscriber-count"
    )

    assert response.status_code == 404


def test_the_subscriber_count_of_a_published_product_is_returned(
    as_persona, products, subscribers
):
    response = as_persona("consumer").get(
        f"/api/data-products/{products['published']}/subscriber-count"
    )

    assert response.status_code == 200, response.text
    assert response.json()["subscriber_count"] == 3


# --- GET /api/data-products/{id}/readiness -----------------------------------------------


def test_the_readiness_of_a_product_the_caller_cant_read_answers_404(as_persona, products):
    response = as_persona("consumer").get(f"/api/data-products/{products['draft']}/readiness")

    assert response.status_code == 404


def test_the_readiness_of_a_published_product_is_returned(as_persona, products):
    response = as_persona("consumer").get(f"/api/data-products/{products['published']}/readiness")

    assert response.status_code == 200, response.text


# --- GET /api/data-products/by-contract/{contract_id} ------------------------------------


@pytest.fixture
def by_contract(monkeypatch, products):
    """Both products use the contract."""
    monkeypatch.setattr(
        DataProductsManager,
        "get_products_by_contract",
        lambda self, contract_id: [
            self.get_product(products["published"]),
            self.get_product(products["draft"]),
        ],
    )


def _by_contract_ids(client):
    response = client.get("/api/data-products/by-contract/contract-1")
    assert response.status_code == 200, response.text
    return {p["id"] for p in response.json()}


def test_by_contract_returns_only_the_products_the_caller_may_read(
    as_persona, products, by_contract
):
    assert _by_contract_ids(as_persona("consumer")) == {products["published"]}


def test_by_contract_returns_the_draft_to_its_owner(as_persona, products, by_contract):
    assert _by_contract_ids(as_persona("owner")) == set(products.values())


def test_by_contract_returns_every_product_to_an_admin(as_admin, products, by_contract):
    assert _by_contract_ids(as_admin) == set(products.values())
