"""Who may read a product's datasets (#2252).

``GET /api/data-products/{id}/datasets`` applies two rules:

- the product's read rule, as the product page (``readable_product``): a product
  the caller can't read answers 404, like a missing one;
- the asset read rule to the datasets it returns
  (``asset_access.readable_asset_id_set``): every dataset with ``assets``
  Read/Write, otherwise only those whose assets the caller may read. That also
  holds for the owner of a draft product.

The product's datasets and the asset read rule are stubbed: the route's own
logic is what's under test.
"""

import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.controller.assets_manager import AssetsManager
from src.controller.data_products_manager import DataProductsManager
from src.db_models.data_products import DataProductDb
from src.models.users import UserInfo

OWNER = "owner@example.com"
PERSONAS = {
    "owner": (OWNER, ["data-producers"]),  # Data Producer, the draft owner
    "consumer": ("consumer@example.com", ["data-consumers"]),
    "nobody": ("nobody@example.com", []),  # no data-products permission
}
READABLE = str(uuid.uuid4())
HIDDEN = str(uuid.uuid4())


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
def datasets(monkeypatch):
    """Every product has two datasets; the asset read rule reads only ``READABLE``."""
    ids = [READABLE, HIDDEN]
    monkeypatch.setattr(
        DataProductsManager,
        "get_product_datasets",
        lambda self, product_id, db=None: [{"dataset_id": i, "name": i} for i in ids],
    )
    monkeypatch.setattr(
        AssetsManager,
        "resolve_accessible_asset_ids",
        lambda self, db, *, data_products_manager, is_admin: (
            None if is_admin else [uuid.UUID(READABLE)]
        ),
    )
    return ids


def _datasets(client, product_id):
    response = client.get(f"/api/data-products/{product_id}/datasets")
    body = response.json() if response.content else None
    if response.status_code != 200:
        return response.status_code, body
    return 200, {d["dataset_id"] for d in body}


def test_a_product_the_caller_cant_read_answers_404(as_persona, products, datasets):
    assert _datasets(as_persona("consumer"), products["draft"])[0] == 404


def test_a_missing_product_answers_404(as_persona, products, datasets):
    assert _datasets(as_persona("consumer"), str(uuid.uuid4()))[0] == 404


def test_without_data_products_the_answer_is_403(as_persona, products, datasets):
    assert _datasets(as_persona("nobody"), products["published"])[0] == 403


def test_a_readable_product_returns_only_the_readable_datasets(as_persona, products, datasets):
    assert _datasets(as_persona("consumer"), products["published"]) == (200, {READABLE})


def test_the_draft_owner_gets_only_the_readable_datasets(as_persona, products, datasets):
    assert _datasets(as_persona("owner"), products["draft"]) == (200, {READABLE})


def test_an_admin_gets_every_dataset(client, mock_test_user, products, datasets):
    # The Admin role through the role switcher (no group maps to it in the tests)
    settings_manager = app.state.settings_manager
    admin = settings_manager.get_app_role_by_name("Admin")
    settings_manager.set_applied_role_override_for_user(
        mock_test_user.email,
        str(admin.id),
        caller_is_admin=True,
    )
    try:
        assert _datasets(client, products["draft"]) == (200, {READABLE, HIDDEN})
    finally:
        settings_manager.set_applied_role_override_for_user(mock_test_user.email, None)


def test_a_readable_dataset_is_kept_whatever_the_form_of_its_id(
    monkeypatch, as_persona, products, datasets
):
    monkeypatch.setattr(
        DataProductsManager,
        "get_product_datasets",
        lambda self, product_id, db=None: [{"dataset_id": READABLE.upper(), "name": "x"}],
    )

    assert _datasets(as_persona("consumer"), products["published"]) == (200, {READABLE.upper()})
