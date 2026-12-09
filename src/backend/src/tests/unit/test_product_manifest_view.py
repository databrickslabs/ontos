"""The manifest of a data product (GET /api/data-products/{id}/manifest).

It holds the product's ODPS document, the ODCS of each output port's contract and
the tables implementing them, each section with a digest. Reading an unchanged
product twice gives the same hashes; a change to a contract changes its digest
and the content hash, not the others.
"""
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from sqlalchemy.orm import Session

from src.controller.data_contracts_manager import DataContractsManager
from src.controller.data_products_manager import DataProductsManager
from src.controller.product_manifest import product_manifest
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_products import DataProductDb, OutputPortDb
from src.db_models.entity_relationships import EntityRelationshipDb


@pytest.fixture
def setup(db_session: Session):
    contracts = DataContractsManager(data_dir=Path("/tmp"))
    contracts._update_search_index = lambda *a, **k: None
    doc = {"apiVersion": "v3.1.0", "kind": "DataContract", "id": "urn:test:sell-out", "name": "Sell-out",
           "version": "1.0.0", "status": "draft",
           "schema": [{"name": "sellout_line", "physicalName": "cat.sellout.sellout_line"}]}
    result = contracts.create_contracts_from_files(
        db=db_session, files=[("c.yaml", yaml.safe_dump(doc), "application/x-yaml")], current_user="a@example.com")
    contract_id = result.items[0].entity_id
    product = DataProductDb(id=str(uuid.uuid4()), api_version="v1.0.0", kind="DataProduct", status="draft",
                            name="Sell-out Sales", version="1.0.0", version_family_id=str(uuid.uuid4()))
    db_session.add(product)
    db_session.flush()
    db_session.add(OutputPortDb(id=str(uuid.uuid4()), product_id=product.id, name="sellout", version="1.0.0",
                                contract_id=contract_id))
    table_type = db_session.query(AssetTypeDb).filter(AssetTypeDb.name == "Table").first() or AssetTypeDb(name="Table")
    db_session.add(table_type)
    db_session.flush()
    asset = AssetDb(name="sellout_line", asset_type_id=table_type.id, location="cat.sellout.sellout_line")
    db_session.add(asset)
    db_session.flush()
    db_session.add(EntityRelationshipDb(id=uuid.uuid4(), source_type="Table", source_id=str(asset.id),
                                        target_type="DataContract", target_id=contract_id,
                                        relationship_type="implementsContract", created_by="t"))
    db_session.flush()
    products = DataProductsManager(db=db_session, ws_client=MagicMock(),
                                   notifications_manager=MagicMock(), tags_manager=MagicMock())
    return products, contracts, product.id, contract_id


def test_the_manifest_lists_the_contracts_and_the_tables_behind_them(db_session: Session, setup):
    products, contracts, product_id, contract_id = setup

    manifest = product_manifest(db_session, products, contracts, product_id)

    definition = manifest["content"]["definition"]
    assert definition["name"] == "Sell-out Sales" and list(definition["odcs"]) == [contract_id]
    assert definition["odcs"][contract_id]["name"] == "Sell-out"
    assert manifest["content"]["evidence"]["assets"] == [
        {"port": "sellout", "asset_identifier": "cat.sellout.sellout_line", "asset_type": "Table",
         "contract_id": contract_id}]
    assert manifest["content_hash"].startswith("f") and set(manifest["digests"]["odcs"]) == {contract_id}


def test_an_unchanged_product_has_the_same_hashes_and_a_contract_change_shows_in_its_digest(db_session: Session, setup):
    products, contracts, product_id, contract_id = setup
    first = product_manifest(db_session, products, contracts, product_id)

    assert product_manifest(db_session, products, contracts, product_id)["content_hash"] == first["content_hash"]

    db_session.get(DataContractDb, contract_id).description_purpose = "Sell-out volumes per outlet and week"
    db_session.flush()
    changed = product_manifest(db_session, products, contracts, product_id)

    assert changed["digests"]["odcs"][contract_id] != first["digests"]["odcs"][contract_id]
    assert changed["content_hash"] != first["content_hash"]
    assert changed["digests"]["owners"] == first["digests"]["owners"]


def test_no_manifest_for_an_unknown_product(db_session: Session, setup):
    products, contracts, _, _ = setup

    assert product_manifest(db_session, products, contracts, str(uuid.uuid4())) is None


def test_tables_of_a_dataset_the_contract_governs_are_evidence(db_session: Session, setup):
    products, contracts, product_id, contract_id = setup
    table_type = db_session.query(AssetTypeDb).filter(AssetTypeDb.name == "Table").first()
    dataset_type = AssetTypeDb(name="Dataset")
    db_session.add(dataset_type)
    db_session.flush()
    dataset = AssetDb(name="Sell-out", asset_type_id=dataset_type.id)
    table = AssetDb(name="sellout_week", asset_type_id=table_type.id, location="cat.sellout.sellout_week")
    db_session.add_all([dataset, table])
    db_session.flush()
    db_session.add_all([
        EntityRelationshipDb(id=uuid.uuid4(), source_type="Dataset", source_id=str(dataset.id), target_type="DataContract",
                             target_id=contract_id, relationship_type="governedBy", created_by="t"),
        EntityRelationshipDb(id=uuid.uuid4(), source_type="Dataset", source_id=str(dataset.id), target_type="Table",
                             target_id=str(table.id), relationship_type="hasTable", created_by="t"),
    ])
    db_session.flush()

    assets = product_manifest(db_session, products, contracts, product_id)["content"]["evidence"]["assets"]

    assert [(a["asset_identifier"], a.get("dataset")) for a in assets] == [
        ("cat.sellout.sellout_line", None), ("cat.sellout.sellout_week", "Sell-out")]
