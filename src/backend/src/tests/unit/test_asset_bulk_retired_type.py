"""Bulk import of assets whose type is retired (#970).

An exported file of archived terms (type Legacy Business Term) must re-import to
update them: the bulk import resolved type names without retired types, so every
row was refused as an unknown asset type. A row may update an asset that already
has the retired type; a new row of the type, or a row that moves an asset to it,
is refused with the coded ``asset_type_retired``, as POST/PUT /api/assets do.
"""
import csv
import io
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import pytest
from rdflib import ConjunctiveGraph, URIRef

from src.controller.asset_bulk_manager import AssetBulkManager, ImportAction
from src.controller.ontology_schema_manager import OntologySchemaManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.repositories.assets_repository import asset_type_repo

TTL = Path(__file__).resolve().parents[2] / "data" / "taxonomies" / "ontos-ontology.ttl"
LEGACY = "Legacy Business Term"


@pytest.fixture(scope="module")
def osm():
    graph = ConjunctiveGraph()
    graph.get_context(URIRef(OntologySchemaManager.BASE_ONTOLOGY_CONTEXT)).parse(
        str(TTL), format="turtle")
    return OntologySchemaManager(SimpleNamespace(_graph=graph))


@pytest.fixture()
def legacy(db_session, osm):
    osm.sync_asset_types(db_session)
    legacy = asset_type_repo.get_by_name(db_session, name=LEGACY)
    assert legacy.status == "retired"
    return legacy


def _asset(db, asset_type, name, **extra):
    a = AssetDb(id=uuid4(), name=name, asset_type_id=asset_type.id, status="active", **extra)
    db.add(a)
    db.flush()
    return a


def _csv(rows):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["id", "name", "asset_type", "description"])
    writer.writerows(rows)
    return out.getvalue().encode()


def test_an_exported_archived_term_re_imports_as_an_update(db_session, legacy):
    term = _asset(db_session, legacy, "net revenue", description="old text")
    manager = AssetBulkManager()
    data, _name, _type = manager.export_assets(db_session, fmt="csv", asset_ids=[term.id])
    # The exported row, with the description edited
    edited = data.decode().replace("old text", "new text").encode()

    preview = manager.preview_import(db_session, file_bytes=edited, filename="assets.csv")
    assert (preview.will_update, preview.errors) == (1, 0), preview
    assert preview.items[0].action == ImportAction.UPDATE

    result = manager.execute_import(
        db_session, file_bytes=edited, filename="assets.csv", current_user_id="alice@example.com")
    assert (result.updated, result.errors) == (1, 0), result
    db_session.expire_all()
    kept = db_session.get(AssetDb, term.id)
    assert (kept.description, kept.asset_type_id) == ("new text", legacy.id)


def test_a_row_naming_an_existing_archived_term_by_identity_updates_it(db_session, legacy):
    term = _asset(db_session, legacy, "gross margin", platform="ontos", location="glossary/gross-margin")
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["name", "asset_type", "platform", "location", "description"])
    writer.writerow(["gross margin", LEGACY, "ontos", "glossary/gross-margin", "by identity"])
    data = out.getvalue().encode()
    result = AssetBulkManager().execute_import(
        db_session, file_bytes=data, filename="assets.csv", current_user_id="alice@example.com")
    assert (result.updated, result.created, result.errors) == (1, 0, 0), result
    db_session.expire_all()
    assert db_session.get(AssetDb, term.id).description == "by identity"


def test_a_new_row_of_a_retired_type_is_refused_with_its_code(db_session, legacy):
    data = _csv([["", "brand new term", LEGACY, ""]])
    manager = AssetBulkManager()

    preview = manager.preview_import(db_session, file_bytes=data, filename="assets.csv")
    assert (preview.will_create, preview.errors) == (0, 1)
    item = preview.items[0]
    assert (item.action, item.code, item.params) == (
        ImportAction.ERROR, "asset_type_retired", {"name": LEGACY})

    result = manager.execute_import(
        db_session, file_bytes=data, filename="assets.csv", current_user_id="alice@example.com")
    assert (result.created, result.errors) == (0, 1)
    assert result.items[0].code == "asset_type_retired"
    assert db_session.query(AssetDb).filter(AssetDb.name == "brand new term").count() == 0


def test_a_row_moving_an_asset_to_a_retired_type_is_refused(db_session, legacy):
    table = db_session.query(AssetTypeDb).filter(AssetTypeDb.name == "Table").first()
    asset = _asset(db_session, table, "orders")
    data = _csv([[str(asset.id), "orders", LEGACY, ""]])
    manager = AssetBulkManager()

    preview = manager.preview_import(db_session, file_bytes=data, filename="assets.csv")
    assert preview.errors == 1 and preview.items[0].code == "asset_type_retired"

    result = manager.execute_import(
        db_session, file_bytes=data, filename="assets.csv", current_user_id="alice@example.com")
    assert (result.updated, result.errors) == (0, 1)
    db_session.expire_all()
    assert db_session.get(AssetDb, asset.id).asset_type_id == table.id
