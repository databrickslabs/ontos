"""What an upload from a contracts repository creates next to a new contract.

``create_table_assets`` catalogs the Unity Catalog tables the contract's schema
names (a three-part physicalName, or the table name with the server's catalog
and schema) and links them to the contract. ``create_from_contract`` makes the
draft data product of a contract that isn't approved yet when asked to, owned
by the contract's team and project.
"""
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from sqlalchemy.orm import Session

from src.controller.assets_manager import AssetsManager
from src.controller.data_contracts_manager import DataContractsManager
from src.controller.data_products_manager import DataProductsManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.data_products import DataProductDb
from src.db_models.projects import ProjectDb
from src.db_models.teams import TeamDb


def _contracts() -> DataContractsManager:
    mgr = DataContractsManager(data_dir=Path("/tmp"))
    mgr._update_search_index = lambda *a, **k: None
    return mgr


def _assets() -> AssetsManager:
    mgr = AssetsManager()
    mgr._update_search_index = lambda *a, **k: None
    return mgr


def _table_type(db):
    found = db.query(AssetTypeDb).filter(AssetTypeDb.name == "Table").first()
    if found:
        return found
    created = AssetTypeDb(name="Table")
    db.add(created)
    db.flush()
    return created


def _import(db, **extra):
    doc = {"apiVersion": "v3.1.0", "kind": "DataContract", "id": f"urn:test:{uuid.uuid4()}",
           "name": "Sell-out", "version": "1.0.0", "status": "draft",
           "servers": [{"server": "prod", "type": "databricks", "catalog": "sales", "schema": "sellout"}],
           "schema": [{"name": "sellout_line", "physicalName": "sellout_line"},
                      {"name": "fx", "physicalName": "reference.common.fx_rate"},
                      {"name": "loose", "physicalName": "only.two"}], **extra}
    result = _contracts().create_contracts_from_files(
        db=db, files=[("c.yaml", yaml.safe_dump(doc), "application/x-yaml")], current_user="ci@example.com",
    )
    assert result.created == 1, result.items
    return result.items[0].entity_id


def test_tables_named_by_the_schema_become_linked_assets(db_session: Session):
    _table_type(db_session)
    contract_id = _import(db_session)

    out = _contracts().create_table_assets(db_session, contract_id, _assets(), "ci@example.com")

    assert sorted(a["location"] for a in out["created"]) == ["reference.common.fx_rate", "sales.sellout.sellout_line"]
    assert out["skipped"] == ["'only.two' names no catalog and schema"]
    assert out["linked"]["matched"] == 2


def test_a_table_already_catalogued_is_only_linked(db_session: Session):
    table_type = _table_type(db_session)
    db_session.add(AssetDb(name="fx_rate", asset_type_id=table_type.id, location="reference.common.fx_rate"))
    db_session.flush()
    contract_id = _import(db_session)

    out = _contracts().create_table_assets(db_session, contract_id, _assets(), "ci@example.com")

    assert [a["location"] for a in out["created"]] == ["sales.sellout.sellout_line"]
    assert db_session.query(AssetDb).filter(AssetDb.location == "reference.common.fx_rate").count() == 1


@pytest.mark.usefixtures("seeded_product_types")
def test_product_of_a_draft_contract_is_owned_like_the_contract(db_session: Session):
    team = TeamDb(id=str(uuid.uuid4()), name=f"sales-{uuid.uuid4().hex[:6]}", created_by="t@example.com", updated_by="t@example.com")
    project = ProjectDb(id=str(uuid.uuid4()), name=f"spike-{uuid.uuid4().hex[:6]}", created_by="t@example.com", updated_by="t@example.com")
    db_session.add_all([team, project])
    db_session.flush()
    contract_id = _import(db_session)
    from src.db_models.data_contracts import DataContractDb
    contract = db_session.get(DataContractDb, contract_id)
    contract.owner_team_id, contract.project_id = team.id, project.id
    db_session.flush()
    products = DataProductsManager(db=db_session, ws_client=MagicMock(),
                                   notifications_manager=MagicMock(), tags_manager=MagicMock())

    with pytest.raises(ValueError):
        products.create_from_contract(contract_id=contract_id, product_name="Sell-out", version="1.0.0")
    product = products.create_from_contract(contract_id=contract_id, product_name="Sell-out", version="1.0.0",
                                            allow_unapproved_contract=True)

    row = db_session.get(DataProductDb, product.id)
    assert (row.owner_team_id, row.project_id, row.status) == (team.id, project.id, "draft")
    assert [p.contract_id for p in row.output_ports] == [contract_id]
