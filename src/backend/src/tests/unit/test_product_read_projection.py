"""Loaded-value validation must match ORM reads and retain lifecycle context."""
from uuid import uuid4

from src.controller.data_products_manager import DataProductsManager
from src.controller.lifecycle_service import lifecycle_service
from src.db_models.data_products import CustomPropertyDb, DataProductDb, DescriptionDb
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
        snapshot, = data_product_repo.get_multi(db_session, is_admin=True, read_projection=True)
        lifecycle_service.invalidate()
        assert render(DataProductsManager(db_session), snapshot, True) == expected
    finally:
        lifecycle_service.invalidate()


def test_parent_snapshot_matches_complete_response(db_session):
    from src.common.read_projection import ReadProjection
    from src.controller.lifecycle_service import row_session
    row = product(db_session)
    manager = DataProductsManager(db_session)
    expected = render(manager, row, False)
    snapshot, = data_product_repo.get_multi(db_session, is_admin=True, read_projection=True)
    assert isinstance(snapshot, ReadProjection)
    assert row_session(snapshot) is db_session
    assert "_read_session" not in vars(snapshot)
    assert "__table__" not in vars(snapshot)
    assert render(manager, snapshot, True) == expected
    assert data_product_repo.get_multi(db_session, read_projection=True) == []
    assert not isinstance(data_product_repo.get_multi(
        db_session, is_admin=True, limit=1, read_projection=True)[0], ReadProjection)


def test_snapshot_preserves_nested_relationships_and_ownership(db_session):
    from src.db_models.data_products import (
        AuthoritativeDefinitionDb,
        DataProductTeamDb,
        DataProductTeamMemberDb,
        InputContractDb,
        OutputPortDb,
        SBOMDb,
        SupportDb,
    )
    row = product(db_session)
    row.draft_owner_id = "reader@example.com"
    port = OutputPortDb(name="metrics", version="1.0", contract_id="contract")
    port.sbom = [SBOMDb(type="external", url="https://example.org/sbom")]
    port.input_contracts = [InputContractDb(contract_id="input", contract_version="1.0")]
    row.output_ports = [port]
    row.team = DataProductTeamDb(name="Platform", members=[
        DataProductTeamMemberDb(username="reader@example.com", role="owner")])
    row.authoritative_definitions = [AuthoritativeDefinitionDb(
        type="business", url="https://example.org/definition")]
    row.support_channels = [SupportDb(channel="email", url="mailto:support@example.org")]
    db_session.flush()
    manager = DataProductsManager(db_session)
    expected = render(manager, row, False)
    snapshot, = data_product_repo.get_multi(
        db_session, caller_email="reader@example.com", read_projection=True)
    assert render(manager, snapshot, True) == expected
    assert data_product_repo.get_multi(
        db_session, caller_email="outsider@example.com", read_projection=True) == []
