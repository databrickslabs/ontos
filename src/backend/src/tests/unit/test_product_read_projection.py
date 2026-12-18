"""Loaded-value validation must match ORM reads and retain lifecycle context."""
from uuid import uuid4

from src.controller.data_products_manager import DataProductsManager
from src.controller.lifecycle_service import lifecycle_service
from src.db_models.data_products import DataProductDb, DescriptionDb, CustomPropertyDb
from src.repositories.data_products_repository import data_product_repo


def product(db):
    row = DataProductDb(id=str(uuid4()), name="Projected metrics", status="active", version="1.2.3")
    row.description = DescriptionDb(purpose="Operational metrics", usage="Reporting")
    row.custom_properties = [CustomPropertyDb(property="nullable", value="null"),
                             CustomPropertyDb(property="shape", value='{"nested": [1, null]}')]
    db.add(row)
    db.flush()
    return data_product_repo.get_multi(db, is_admin=True)[0]


def render(manager, row, prefer):
    return manager._load_product_with_tags(
        row, preloaded_domains=[], preloaded_contracts={},
        preloaded_owner_team_names={}, preloaded_project_names={}, preloaded_tags=[],
        prefer_loaded_values=prefer,
    ).model_dump(mode="json", by_alias=False)


def test_loaded_dictionary_matches_complete_attribute_response(db_session):
    row = product(db_session)
    manager = DataProductsManager(db_session)
    assert render(manager, row, True) == render(manager, row, False)


def test_expired_values_reload_instead_of_becoming_defaults(db_session):
    row = product(db_session)
    manager = DataProductsManager(db_session)
    expected = render(manager, row, False)
    db_session.expire(row, ["name", "custom_properties"])
    assert render(manager, row, True) == expected


def test_custom_default_group_uses_original_row_session(db_session):
    lifecycle_service.invalidate()
    try:
        lifecycle_service.save_group(db_session, {
            "name": "Projection lifecycle", "entity_type": "data_product",
            "is_default_for_type": True,
            "stages": [
                {"key": "custom_draft", "label": "Draft", "category": "draft",
                 "order": 0, "is_initial": True},
                {"key": "custom_live", "label": "Live", "category": "active",
                 "order": 1, "is_initial": False},
                {"key": "custom_retired", "label": "Retired", "category": "retired",
                 "order": 2, "is_initial": False},
            ],
            "transitions": [
                {"from_key": "custom_draft", "to_key": "custom_live"},
                {"from_key": "custom_live", "to_key": "custom_retired"},
            ],
        }, "test")
        row = product(db_session)
        row.status = "custom_live"
        db_session.flush()
        expected = render(DataProductsManager(db_session), row, False)
        assert expected["status_category"] == "active"
        lifecycle_service.invalidate()
        assert render(DataProductsManager(db_session), row, True) == expected
    finally:
        lifecycle_service.invalidate()
