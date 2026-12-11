"""Dashboards and Genie Agents from the Databricks connector (#1860)."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.connectors import databricks_consumers as consumers
from src.models.assets import UnifiedAssetType

DASHBOARD = json.dumps({
    "datasets": [
        {"name": "a", "queryLines": ["SELECT brand, SUM(units) ", "FROM main.sales.orders_mv"]},
        {"name": "b", "query": "select * from `main`.`sales`.`stores` s join main.ref.store_type t on 1=1"},
        {"name": "c", "asset_name": "Main.Sales.Other_MV"},
        {"name": "d", "queryLines": ["SELECT 1 FROM orders"]},  # not a three-part name
    ],
})
GENIE = json.dumps({
    "data_sources": {"tables": [
        {"identifier": "main.sales.orders_mv"}, {"identifier": "main.sales.stores"}, {"identifier": "bad"},
    ]},
})


def _ws():
    ws = MagicMock()
    ws.config.host = "https://example.cloud.databricks.com/"
    return ws


def test_a_dashboard_reads_the_tables_its_datasets_name():
    assert consumers.dashboard_reads(DASHBOARD) == [
        "main.ref.store_type", "main.sales.orders_mv", "main.sales.other_mv", "main.sales.stores",
    ]
    assert consumers.dashboard_reads("not json") == []
    assert consumers.dashboard_reads(None) == []


def test_a_genie_agent_reads_the_tables_it_is_configured_with():
    assert consumers.genie_agent_reads(GENIE) == ["main.sales.orders_mv", "main.sales.stores"]
    assert consumers.genie_agent_reads("{}") == []


def test_the_roots_list_dashboards_and_genie_agents():
    ws = _ws()
    ws.lakeview.list.return_value = [
        SimpleNamespace(dashboard_id="d1", display_name="Sell-out", path="/Users/x/Sell-out"),
        SimpleNamespace(dashboard_id=None, display_name="broken", path=None),
    ]
    ws.genie.list_spaces.side_effect = [
        SimpleNamespace(spaces=[SimpleNamespace(space_id="g1", title="RGM", description=None)],
                        next_page_token="t2"),
        SimpleNamespace(spaces=[SimpleNamespace(space_id="g2", title=None, description="x")],
                        next_page_token=None),
    ]

    [dashboard] = consumers.list_consumers(ws, consumers.DASHBOARDS_ROOT, 100)
    agents = consumers.list_consumers(ws, consumers.GENIE_AGENTS_ROOT, 100)

    assert (dashboard.identifier, dashboard.asset_type) == (
        "@dashboards/d1", UnifiedAssetType.DATABRICKS_DASHBOARD)
    assert dashboard.url == "https://example.cloud.databricks.com/dashboardsv3/d1"
    assert [(a.identifier, a.name) for a in agents] == [
        ("@genie-agents/g1", "RGM"), ("@genie-agents/g2", "g2")]
    assert consumers.list_consumers(ws, "@other", 100) == []


def test_metadata_carries_the_platform_ref_and_the_reads():
    ws = _ws()
    ws.lakeview.get.return_value = SimpleNamespace(
        display_name="Sell-out", serialized_dashboard=DASHBOARD, path="/Users/x/Sell-out")
    ws.genie.get_space.return_value = SimpleNamespace(
        title="RGM", description="Ask", serialized_space=GENIE)

    dashboard = consumers.consumer_metadata(ws, "@dashboards/d1")
    agent = consumers.consumer_metadata(ws, "@genie-agents/g1")

    assert dashboard.properties["platform_ref"] == {"kind": "dashboard", "id": "d1"}
    assert "main.sales.orders_mv" in dashboard.properties["reads"]
    assert dashboard.properties["dashboardPlatform"] == "databricks"
    assert agent.asset_type == UnifiedAssetType.DATABRICKS_GENIE_AGENT
    assert agent.properties["platform_ref"] == {"kind": "genie_agent", "id": "g1"}
    ws.genie.get_space.assert_called_once_with("g1", include_serialized_space=True)
    assert consumers.consumer_metadata(ws, "@dashboards") is None


def test_a_genie_agent_without_can_edit_is_read_without_its_tables():
    from databricks.sdk.errors import PermissionDenied

    ws = _ws()
    ws.genie.get_space.side_effect = [
        PermissionDenied('You need "Can Edit" permission'),
        SimpleNamespace(title="RGM", description=None, serialized_space=None),
    ]

    agent = consumers.consumer_metadata(ws, "@genie-agents/g1")

    assert agent.name == "RGM"
    assert agent.properties["reads"] == []
    assert agent.properties["platform_ref"] == {"kind": "genie_agent", "id": "g1"}
