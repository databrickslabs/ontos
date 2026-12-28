"""Who may read a product's hierarchy, contracts, subscribers and readiness.

The routes that answer for one product apply the product's read rule
(``readable_product``): a product the caller can't read answers 404, like a missing
one, as the product page does:

- ``GET /api/data-products/{id}/hierarchy`` also applies the asset read rule
  (``asset_access.readable_asset_id_set``) to its datasets, tables, views and
  columns: everything with ``assets`` Read/Write, otherwise only the readable assets;
- ``GET /api/data-products/{id}/contracts``, ``/subscribers``, ``/subscriber-count``
  and ``/api/data-products/{id}/readiness``;
- ``GET /api/data-products/by-contract/{contract_id}`` returns only the products
  the caller may read.

The manager's answers and the asset read rule are stubbed: the routes' own logic is
what's under test.
"""

import copy
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.common.features import FeatureAccessLevel
from src.controller.assets_manager import AssetsManager
from src.controller.data_products_manager import DataProductsManager
from src.db_models.data_products import DataProductDb
from src.models.settings import AppRoleCreate
from src.models.users import UserInfo
from src.routes.data_product_routes import _readable_hierarchy

OWNER = "owner@example.com"
PERSONAS = {
    "owner": (OWNER, ["data-producers"]),  # Data Producer, the draft owner
    "other_producer": ("other-producer@example.com", ["data-producers"]),
    "consumer": ("consumer@example.com", ["data-consumers"]),
    "nobody": ("nobody@example.com", []),  # no data-products permission
}
ASSETS_RW_ROLE = "Product reader, assets Read/Write (hierarchy)"
ASSETS_RW_PERMISSIONS = {
    "data-products": FeatureAccessLevel.READ_ONLY,
    "assets": FeatureAccessLevel.READ_WRITE,
}
READABLE = str(uuid.uuid4())
HIDDEN = str(uuid.uuid4())
T_OK = str(uuid.uuid4())
T_NO = str(uuid.uuid4())
V_NO = str(uuid.uuid4())
C_OK = str(uuid.uuid4())
C_NO = str(uuid.uuid4())
CONTRACT = {"id": "contract-1", "type": "DataContract"}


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
def apply_role(client, mock_test_user):
    """Apply a role to the test user, as the role switcher does."""
    settings_manager = app.state.settings_manager

    def _apply(role_name):
        role = settings_manager.get_app_role_by_name(role_name)
        if role is None:
            role = settings_manager.create_app_role(
                AppRoleCreate(name=role_name, feature_permissions=ASSETS_RW_PERMISSIONS)
            )
        settings_manager.set_applied_role_override_for_user(
            mock_test_user.email, str(role.id), caller_is_admin=True
        )
        return client

    yield _apply
    settings_manager.set_applied_role_override_for_user(mock_test_user.email, None)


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


def _column(column_id):
    return {"id": column_id, "name": column_id, "properties": {}}


def _entry(entry_id, columns=()):
    return {
        "id": entry_id,
        "name": entry_id,
        "location": "loc",
        "status": "active",
        "properties": {},
        "columns": [_column(c) for c in columns],
    }


def _hierarchy(product_id, readable_id=READABLE):
    return {
        "product_id": product_id,
        "product_name": "p",
        "datasets": [
            {
                "dataset_id": readable_id,
                "name": "readable",
                "status": "active",
                "tables": [_entry(T_OK, [C_OK, C_NO]), _entry(T_NO, [C_OK])],
                "views": [_entry(V_NO, [C_OK])],
                "contract": CONTRACT,
            },
            {
                "dataset_id": HIDDEN,
                "name": "hidden",
                "status": "active",
                "tables": [_entry(str(uuid.uuid4()))],
                "views": [],
                "contract": None,
            },
        ],
    }


@pytest.fixture
def hierarchy(monkeypatch):
    """Every product has the same hierarchy; the asset read rule reads ``READABLE``,
    ``T_OK`` and ``C_OK`` only."""
    monkeypatch.setattr(
        DataProductsManager,
        "get_product_hierarchy",
        lambda self, product_id, db=None: _hierarchy(product_id),
    )
    monkeypatch.setattr(
        AssetsManager,
        "resolve_accessible_asset_ids",
        lambda self, db, *, data_products_manager, is_admin: (
            None if is_admin else [uuid.UUID(i) for i in (READABLE, T_OK, C_OK)]
        ),
    )


# --- GET /api/data-products/{id}/hierarchy -----------------------------------------------


def _hierarchy_ids(client, product_id):
    response = client.get(f"/api/data-products/{product_id}/hierarchy")
    assert response.status_code == 200, response.text
    body = response.json()
    datasets = {d["dataset_id"]: d for d in body["datasets"]}
    tables = {t["id"] for d in datasets.values() for t in d["tables"]}
    views = {v["id"] for d in datasets.values() for v in d["views"]}
    columns = {
        c["id"]
        for d in datasets.values()
        for item in (*d["tables"], *d["views"])
        for c in item["columns"]
    }
    return body, set(datasets), tables, views, columns


def test_a_hierarchy_of_a_product_the_caller_cant_read_answers_404(
    as_persona, products, hierarchy
):
    response = as_persona("consumer").get(f"/api/data-products/{products['draft']}/hierarchy")

    assert response.status_code == 404


def test_a_hierarchy_of_a_missing_product_answers_404(as_persona, products, hierarchy):
    response = as_persona("consumer").get(f"/api/data-products/{uuid.uuid4()}/hierarchy")

    assert response.status_code == 404


def test_without_data_products_the_hierarchy_answer_is_403(as_persona, products, hierarchy):
    response = as_persona("nobody").get(f"/api/data-products/{products['published']}/hierarchy")

    assert response.status_code == 403


def test_a_readable_product_returns_only_the_readable_assets(as_persona, products, hierarchy):
    body, datasets, tables, views, columns = _hierarchy_ids(
        as_persona("consumer"), products["published"]
    )

    assert datasets == {READABLE}
    assert tables == {T_OK}
    assert views == set()
    assert columns == {C_OK}
    assert body["datasets"][0]["contract"] == CONTRACT
    assert body["product_id"] == products["published"]
    assert body["product_name"] == "p"


def test_the_draft_owner_gets_only_the_readable_assets(as_persona, products, hierarchy):
    _, datasets, tables, views, columns = _hierarchy_ids(as_persona("owner"), products["draft"])

    assert (datasets, tables, views, columns) == ({READABLE}, {T_OK}, set(), {C_OK})


def test_an_admin_gets_the_whole_hierarchy(as_admin, products, hierarchy):
    _, datasets, tables, views, columns = _hierarchy_ids(as_admin, products["draft"])

    assert datasets == {READABLE, HIDDEN}
    assert {T_OK, T_NO} <= tables
    assert views == {V_NO}
    assert columns == {C_OK, C_NO}


def test_assets_read_write_gets_the_whole_hierarchy(apply_role, products, hierarchy):
    client = apply_role(ASSETS_RW_ROLE)

    _, datasets, tables, views, columns = _hierarchy_ids(client, products["published"])

    assert datasets == {READABLE, HIDDEN}
    assert {T_OK, T_NO} <= tables
    assert views == {V_NO}
    assert columns == {C_OK, C_NO}


def test_a_readable_asset_is_kept_whatever_the_form_of_its_id(
    monkeypatch, as_persona, products, hierarchy
):
    monkeypatch.setattr(
        DataProductsManager,
        "get_product_hierarchy",
        lambda self, product_id, db=None: _hierarchy(product_id, READABLE.upper()),
    )

    _, datasets, _, _, _ = _hierarchy_ids(as_persona("consumer"), products["published"])

    assert datasets == {READABLE.upper()}


def test_the_filter_doesnt_change_the_managers_hierarchy():
    full = _hierarchy("p")
    before = copy.deepcopy(full)

    cut = _readable_hierarchy(full, {READABLE, T_OK, C_OK})

    assert full == before
    assert len(cut["datasets"]) == 1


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
