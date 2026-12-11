"""The spec and fingerprints of a metric view are stored on its asset (#1263, phase 1).

``AssetDb.properties['metric_view']`` is written at import, at re-import and
when the view is read from Unity Catalog through the asset route. It holds the
view's definition, so asset reads and exports leave it out, and an update
from a client (which never saw it) keeps it.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from databricks.sdk.service.catalog import TableType
from rdflib import ConjunctiveGraph, URIRef

from src.common.metric_view_fingerprint import FINGERPRINT_VERSION
from src.common.metric_views import parse_metric_view_definition
from src.controller.asset_bulk_manager import _format_properties
from src.controller.assets_manager import AssetsManager
from src.controller.metric_view_consistency_manager import (
    STORE_KEY, build_stored_metric_view, store_metric_view,
)
from src.controller.metric_views_manager import MetricViewsManager
from src.controller.ontology_schema_manager import OntologySchemaManager
from src.controller.schema_import_manager import SchemaImportManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.models.assets import (
    AssetCreate, AssetMetadata, AssetRead, AssetUpdate, UnifiedAssetType, public_properties,
)
from src.models.metric_views import MetricViewLinks
from src.models.schema_import import ImportDepth, ImportRequest

TTL = Path(__file__).resolve().parents[2] / "data" / "taxonomies" / "ontos-ontology.ttl"
VIEW = "main.sales.revenue_metrics"
SPEC = """\
version: 1.1
source: main.sales.orders
measures:
  - name: Total Revenue
    expr: SUM(amount)
"""
CHANGED = SPEC.replace("SUM(amount)", "SUM(net_amount)")


@pytest.fixture(scope="module")
def osm():
    graph = ConjunctiveGraph()
    graph.get_context(URIRef(OntologySchemaManager.BASE_ONTOLOGY_CONTEXT)).parse(
        str(TTL), format="turtle")
    return OntologySchemaManager(SimpleNamespace(_graph=graph))


@pytest.fixture
def asset_types(db_session, osm):
    osm.sync_asset_types(db_session)
    return {t.name: t for t in db_session.query(AssetTypeDb).all()}


class _Connector:
    """A Unity Catalog connector whose metric view has the definition ``self.definition``."""
    connector_type = "databricks"

    def __init__(self, definition=SPEC):
        self.definition = definition

    def get_asset_metadata(self, path):
        kinds = {"main": UnifiedAssetType.UC_CATALOG, "main.sales": UnifiedAssetType.UC_SCHEMA,
                 VIEW: UnifiedAssetType.UC_METRIC}
        if path not in kinds:
            return None
        properties = {}
        if path == VIEW:
            # As the Databricks connector reports a metric view
            properties["metric_view"] = parse_metric_view_definition(self.definition)
            properties["metric_view_definition"] = self.definition
            properties["delta.enableChangeDataFeed"] = "true"
            properties["tag_domain"] = "sales"
        return AssetMetadata(
            identifier=path, name=path.rsplit(".", 1)[-1], asset_type=kinds[path],
            connector_type="databricks", properties=properties,
        )

    def list_assets(self, options=None):
        return []

    def list_containers(self, parent_path=None):
        return []


def _import(db, connector):
    connections = MagicMock()
    connections.get_connector_for_connection.return_value = connector
    result = SchemaImportManager(connections, AssetsManager()).execute_import(
        db, ImportRequest(connection_id=uuid4(), selected_paths=[VIEW],
                          depth=ImportDepth.SELECTED_ONLY),
        current_user_id="u@x.com",
    )
    assert result.errors == 0, result.error_messages
    [asset] = db.query(AssetDb).filter(AssetDb.location == VIEW).all()
    return asset


def _metric_views(db):
    links = MagicMock()
    links.list_for_metric_view.return_value = MetricViewLinks(view_entity_id=VIEW)
    return MetricViewsManager(db, links)


def _expressions(asset):
    return [m["components"]["expression"] for m in asset.properties[STORE_KEY]["measures"]]


def test_an_imported_metric_view_stores_its_spec_and_fingerprints(db_session, asset_types):
    asset = _import(db_session, _Connector())

    stored = asset.properties[STORE_KEY]
    assert asset.asset_type.name == "Metric View"
    assert stored["spec"] == parse_metric_view_definition(SPEC)
    assert stored["fingerprint_version"] == FINGERPRINT_VERSION
    [measure] = stored["measures"]
    assert measure["name"] == "Total Revenue"
    assert set(measure["digests"]) == {"expression", "scope", "full"}
    assert measure["footprint"]["columns"] == ["main.sales.orders.amount"]


def test_a_reimport_refreshes_the_stored_fingerprints(db_session, asset_types):
    asset = _import(db_session, _Connector())
    before = asset.properties[STORE_KEY]["measures"][0]["digests"]

    asset = _import(db_session, _Connector(CHANGED))

    assert _expressions(asset) == ["sum(net_amount)"]
    assert asset.properties[STORE_KEY]["measures"][0]["digests"] != before


def test_a_legacy_view_converted_on_reimport_gets_fingerprints(db_session, asset_types):
    AssetsManager().create_asset(db_session, asset_in=AssetCreate(
        name="revenue_metrics", asset_type_id=asset_types["View"].id,
        platform="databricks", location=VIEW,
    ), current_user_id="u@x.com")

    asset = _import(db_session, _Connector())

    assert asset.asset_type.name == "Metric View"
    assert _expressions(asset) == ["sum(amount)"]


def test_reading_the_metric_view_refreshes_the_stored_fingerprints(db_session, asset_types):
    asset = _import(db_session, _Connector())
    ws = MagicMock()
    ws.tables.get.return_value = SimpleNamespace(
        table_type=TableType.METRIC_VIEW, view_definition=CHANGED)

    _metric_views(db_session).get_for_asset(asset.id, ws)

    db_session.refresh(asset)
    assert _expressions(asset) == ["sum(net_amount)"]


def test_reading_a_plain_view_asset_stores_nothing(db_session, asset_types):
    asset = AssetsManager().create_asset(db_session, asset_in=AssetCreate(
        name="revenue_metrics", asset_type_id=asset_types["View"].id,
        platform="databricks", location=VIEW,
    ), current_user_id="u@x.com")
    ws = MagicMock()
    ws.tables.get.return_value = SimpleNamespace(
        table_type=TableType.METRIC_VIEW, view_definition=SPEC)

    _metric_views(db_session).get_for_asset(asset.id, ws)

    assert STORE_KEY not in (db_session.get(AssetDb, asset.id).properties or {})


def test_storing_the_same_spec_again_changes_nothing(db_session, asset_types):
    asset = _import(db_session, _Connector())
    stored_at = asset.properties[STORE_KEY]["stored_at"]

    assert store_metric_view(db_session, asset, parse_metric_view_definition(SPEC)) is False
    assert asset.properties[STORE_KEY]["stored_at"] == stored_at
    assert store_metric_view(db_session, asset, None) is False


def test_asset_reads_and_exports_leave_the_stored_definition_out(db_session, asset_types):
    asset = _import(db_session, _Connector())
    asset.properties = {**asset.properties, "owner_note": "kept"}
    db_session.flush()

    read = AssetsManager().get_asset(db_session, asset_id=asset.id)

    assert STORE_KEY not in (read.properties or {})
    assert read.properties["owner_note"] == "kept"
    assert STORE_KEY not in AssetRead.model_validate(asset).properties
    assert STORE_KEY not in _format_properties(asset.properties)
    assert public_properties(None) is None


def test_an_update_from_a_client_keeps_the_stored_definition(db_session, asset_types):
    asset = _import(db_session, _Connector())

    AssetsManager().update_asset(
        db_session, asset_id=asset.id,
        asset_in=AssetUpdate(properties={"owner_note": "new"}), current_user_id="u@x.com",
    )

    db_session.refresh(asset)
    assert asset.properties["owner_note"] == "new"
    assert _expressions(asset) == ["sum(amount)"]


def test_without_a_spec_nothing_is_built():
    assert build_stored_metric_view(None) is None


def test_an_imported_metric_view_stores_its_yaml_and_sync_time(db_session, asset_types):
    asset = _import(db_session, _Connector())

    stored = asset.properties[STORE_KEY]
    assert stored["definition"] == SPEC
    assert stored["synced_at"]
    assert "metric_view_definition" not in asset.properties


def test_the_platform_settings_are_kept_as_storage_properties(db_session, asset_types):
    asset = _import(db_session, _Connector())

    # Apart from the business metadata; tag_* entries are tags, not settings
    assert asset.properties["storage_properties"] == {"delta.enableChangeDataFeed": "true"}
    assert "delta.enableChangeDataFeed" not in asset.properties


def test_a_reimport_with_the_same_spec_refreshes_the_sync_time(db_session, asset_types):
    asset = _import(db_session, _Connector())
    first = asset.properties[STORE_KEY]["synced_at"]

    asset = _import(db_session, _Connector())

    assert asset.properties[STORE_KEY]["synced_at"] >= first
    assert asset.properties[STORE_KEY]["definition"] == SPEC


def test_a_metric_view_column_records_its_role_and_expression():
    meta = SimpleNamespace(properties={
        "metric_view": parse_metric_view_definition(SPEC + "dimensions:\n  - name: Month\n    expr: month\n"),
    })
    fields = SchemaImportManager._metric_view_field_properties

    assert fields(meta, "Total Revenue") == {"metric_role": "measure", "expression": "SUM(amount)"}
    assert fields(meta, "Month") == {"metric_role": "dimension", "expression": "month"}
    assert fields(meta, "other") == {}
    assert fields(SimpleNamespace(properties={}), "Month") == {}
    assert fields(None, "Month") == {}


def test_importing_a_view_links_the_dashboards_that_read_it(db_session, asset_types):
    from src.controller.downstream_use import record_reads
    from src.db_models.entity_relationships import EntityRelationshipDb

    dashboard = AssetDb(name="Sell-out", asset_type_id=asset_types["Dashboard"].id)
    db_session.add(dashboard)
    db_session.flush()
    record_reads(db_session, dashboard, [VIEW.upper()], "u@x.com")

    view = _import(db_session, _Connector())

    rel = db_session.query(EntityRelationshipDb).filter_by(
        source_id=str(dashboard.id), target_id=str(view.id), relationship_type="consumesFrom",
    ).one()
    assert (rel.source_type, rel.target_type) == ("Dashboard", "MetricView")


class _ConnectorWithDashboard(_Connector):
    """The metric view connector, plus a dashboard that reads the view."""

    def get_asset_metadata(self, path):
        if path == "@dashboards/d1":
            return AssetMetadata(
                identifier=path, name="Sell-out", asset_type=UnifiedAssetType.DATABRICKS_DASHBOARD,
                connector_type="databricks",
                properties={"platform_ref": {"kind": "dashboard", "id": "d1"}, "reads": [VIEW]},
            )
        return super().get_asset_metadata(path)


def test_an_imported_dashboard_is_linked_to_the_metric_view_it_reads(db_session, asset_types):
    from src.controller.downstream_use import UNRESOLVED_PROPERTY, record_consumers
    from src.db_models.entity_relationships import EntityRelationshipDb

    view = _import(db_session, _Connector())
    # Lineage had named the dashboard before it was imported
    record_consumers(db_session, view, [{"kind": "dashboard", "id": "d1"}], "u@x.com")
    connections = MagicMock()
    connections.get_connector_for_connection.return_value = _ConnectorWithDashboard()

    result = SchemaImportManager(connections, AssetsManager()).execute_import(
        db_session, ImportRequest(connection_id=uuid4(), selected_paths=["@dashboards/d1"],
                                  depth=ImportDepth.SELECTED_ONLY),
        current_user_id="u@x.com",
    )

    assert result.errors == 0, result.error_messages
    [dashboard] = db_session.query(AssetDb).filter(AssetDb.location == "@dashboards/d1").all()
    assert dashboard.asset_type.name == "Dashboard"
    assert dashboard.properties["platform_ref"] == {"kind": "dashboard", "id": "d1"}
    assert "storage_properties" not in dashboard.properties
    rel = db_session.query(EntityRelationshipDb).filter_by(
        source_id=str(dashboard.id), target_id=str(view.id), relationship_type="consumesFrom",
    ).one()
    assert rel.source_type == "Dashboard"
    db_session.refresh(view)
    assert UNRESOLVED_PROPERTY not in (view.properties or {})


def test_the_genie_agent_asset_type_is_seeded(asset_types):
    assert "Genie Agent" in asset_types


def test_a_reimported_dashboard_is_linked_to_what_it_reads_now(db_session, asset_types):
    from src.db_models.entity_relationships import EntityRelationshipDb

    class _Reads(_ConnectorWithDashboard):
        reads = []

        def get_asset_metadata(self, path):
            meta = super().get_asset_metadata(path)
            if path == "@dashboards/d1":
                meta.properties["reads"] = list(self.reads)
            return meta

    view = _import(db_session, _Connector())
    connector = _Reads()
    connections = MagicMock()
    connections.get_connector_for_connection.return_value = connector
    request = ImportRequest(connection_id=uuid4(), selected_paths=["@dashboards/d1"],
                            depth=ImportDepth.SELECTED_ONLY)
    manager = SchemaImportManager(connections, AssetsManager())
    manager.execute_import(db_session, request, current_user_id="u@x.com")
    assert db_session.query(EntityRelationshipDb).filter_by(target_id=str(view.id),
                                                            relationship_type="consumesFrom").count() == 0

    connector.reads = [VIEW]  # the dashboard now reads the metric view
    manager.execute_import(db_session, request, current_user_id="u@x.com")

    assert db_session.query(EntityRelationshipDb).filter_by(target_id=str(view.id),
                                                            relationship_type="consumesFrom").count() == 1
@pytest.mark.parametrize("enabled", [False, True])
def test_an_import_reads_lineage_only_when_enabled(db_session, asset_types, monkeypatch, enabled):
    from src.controller import schema_import_manager as sim

    calls = []
    monkeypatch.setattr(sim, "_lineage_on_import", lambda: enabled)
    monkeypatch.setattr(sim, "app_lineage_runner", lambda: "runner")
    monkeypatch.setattr(sim, "refresh_downstream_use",
                        lambda db, runner, assets, user: calls.append((runner, len(assets))) or (0, 0))

    _import(db_session, _Connector())

    assert calls == ([("runner", 1)] if enabled else [])
