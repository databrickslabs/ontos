"""UC ABAC runtime: the tag checker, the GrantManager policy calls, and the SDK PolicyInfo for column masks."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.service.catalog import PolicyType, SecurableType
from databricks.sdk.service.sql import StatementState

from src.common import uc_policy_adapter as uc
from src.common.odrl_compiler import AbacConfig, PolicyInput, compile_policies
from src.controller import access_policy_releases_manager as arm
from src.controller.grant_manager import GrantManager, _abac_policy_info

NOW = datetime(2026, 10, 24, tzinfo=timezone.utc)
ABAC = AbacConfig(mask_function="gov.abac.mask", row_filter_function="gov.abac.region_eq", spatial_tag="region")
MASK = {"prohibition": [{"target": "uc:main.sales", "action": "read", "assignee": "group:contractors",
                         "constraint": [{"leftOperand": "ontos:columnTag", "operator": "eq", "rightOperand": "pii=ssn"}]}],
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": "group:contractors"}]}


def _mask_spec():
    plan = compile_policies([PolicyInput(doc={"uid": "urn:ontos:policy:p", "type": "Set", "conflict": "prohibit", **MASK},
                                         id="p", name="P", version="1.0.0")], now=NOW, abac=ABAC)
    [row] = uc.build_abac(plan, ABAC)
    return row.spec


@pytest.fixture(autouse=True)
def _fresh_tag_cache():
    arm._column_tag_cache.clear()  # verdicts are cached across compiles
    yield
    arm._column_tag_cache.clear()


def _ws_with_rows(rows, state=StatementState.SUCCEEDED):
    res = SimpleNamespace(status=SimpleNamespace(state=state),
                          result=SimpleNamespace(data_array=rows) if rows is not None else None)
    ws = MagicMock()
    ws.statement_execution.execute_statement.return_value = res
    return ws


def _checker(monkeypatch, ws, warehouse="wh-1"):
    import src.controller.grant_manager as gm
    monkeypatch.setattr(gm, "get_grant_manager", lambda: SimpleNamespace(workspace_client=ws))
    return arm.column_tag_checker(SimpleNamespace(DATABRICKS_WAREHOUSE_ID=warehouse))


# ------------------------------------------------------------ column_tag_checker

def test_tag_checker_without_a_workspace_client_cannot_tell(monkeypatch):
    check = _checker(monkeypatch, None)
    assert check("main.sales.orders", "region") is None


def test_tag_checker_without_a_warehouse_cannot_tell(monkeypatch):
    ws = _ws_with_rows([["1"]])
    check = _checker(monkeypatch, ws, warehouse=None)
    assert check("main.sales.orders", "region") is None
    ws.statement_execution.execute_statement.assert_not_called()


def test_tag_checker_without_a_grant_manager_cannot_tell(monkeypatch):
    import src.controller.grant_manager as gm

    def not_initialised():
        raise RuntimeError("Grant manager not initialized")
    monkeypatch.setattr(gm, "get_grant_manager", not_initialised)
    assert arm.column_tag_checker(SimpleNamespace(DATABRICKS_WAREHOUSE_ID="wh-1"))("main.sales.orders", "region") is None


def test_tag_checker_counts_tagged_columns(monkeypatch):
    check = _checker(monkeypatch, _ws_with_rows([["0"]]))
    assert check("main.sales.orders", "region") is False
    check = _checker(monkeypatch, _ws_with_rows([["2"]]))
    assert check("main.sales.customers", "region") is True


def test_tag_checker_sends_parameters_not_the_tag_into_the_sql(monkeypatch):
    ws = _ws_with_rows([["1"]])
    check = _checker(monkeypatch, ws)
    assert check("ma`in.sales.orders", "region") is True
    kwargs = ws.statement_execution.execute_statement.call_args.kwargs
    assert "region" not in kwargs["statement"] and kwargs["warehouse_id"] == "wh-1"
    assert "`ma``in`.information_schema.column_tags" in kwargs["statement"]
    assert {p.name: p.value for p in kwargs["parameters"]} == {"s": "sales", "t": "orders", "g": "region"}


def test_tag_checker_fails_closed_when_the_result_is_empty(monkeypatch):
    """No result rows (statement failed or still running) must not read as 'verified'."""
    for rows in (None, []):
        check = _checker(monkeypatch, _ws_with_rows(rows))
        assert check("main.sales.orders", "region") is None  # can't tell, not "no tagged column"


def test_tag_checker_fails_closed_when_the_statement_did_not_succeed(monkeypatch):
    for state in (StatementState.PENDING, StatementState.FAILED, None):
        check = _checker(monkeypatch, _ws_with_rows([["0"]], state=state))
        assert check("main.sales.orders", "region") is None


def test_tag_checker_error_is_none_and_not_cached(monkeypatch):
    ws = MagicMock()
    ws.statement_execution.execute_statement.side_effect = RuntimeError("warehouse down")
    check = _checker(monkeypatch, ws)
    assert check("main.sales.orders", "region") is None
    assert check("main.sales.orders", "region") is None
    assert ws.statement_execution.execute_statement.call_count == 2  # "can't tell" is asked again, not cached


def test_tag_checker_caches_verdicts_per_table_and_tag(monkeypatch):
    ws = _ws_with_rows([["1"]])
    check = _checker(monkeypatch, ws)
    assert check("main.sales.orders", "region") is True
    assert check("main.sales.orders", "region") is True
    assert ws.statement_execution.execute_statement.call_count == 1
    check("main.sales.orders", "pii")
    assert ws.statement_execution.execute_statement.call_count == 2


def test_tag_checker_two_part_name_cannot_tell(monkeypatch):
    ws = _ws_with_rows([["1"]])
    check = _checker(monkeypatch, ws)
    assert check("sales.orders", "region") is None
    ws.statement_execution.execute_statement.assert_not_called()


# ------------------------------------------------------------ GrantManager ABAC calls

def _gm(ws):
    return GrantManager(ws_client=ws, settings=SimpleNamespace())


def test_apply_abac_without_a_workspace_client_fails():
    res = _gm(None).apply_abac_policy(_mask_spec())
    assert res == {"success": False, "error": "Workspace client not available"}


def test_apply_abac_dry_run_creates_nothing():
    ws = MagicMock()
    res = _gm(ws).apply_abac_policy(_mask_spec(), dry_run=True)
    assert res["success"] is True and res["dry_run"] is True and res["message"].startswith("Would create ABAC policy")
    ws.policies.create_policy.assert_not_called()


def test_apply_abac_dry_run_without_a_workspace_client_still_fails():
    res = _gm(None).apply_abac_policy(_mask_spec(), dry_run=True)
    assert res["success"] is False


def test_apply_abac_creates_the_sdk_policy():
    ws = MagicMock()
    spec = _mask_spec()
    res = _gm(ws).apply_abac_policy(spec)
    assert res == {"success": True, "message": f"Created ABAC policy {spec['name']}"}
    [info], _ = ws.policies.create_policy.call_args
    assert info.name == spec["name"] and info.policy_type == PolicyType.POLICY_TYPE_COLUMN_MASK


def test_apply_abac_already_exists_counts_as_applied():
    ws = MagicMock()
    ws.policies.create_policy.side_effect = RuntimeError("Policy ontos_column_mask_x already exists on TABLE")
    spec = _mask_spec()
    res = _gm(ws).apply_abac_policy(spec)
    assert res == {"success": True, "message": f"ABAC policy {spec['name']} already exists"}


def test_apply_abac_other_errors_fail_with_the_message():
    ws = MagicMock()
    ws.policies.create_policy.side_effect = RuntimeError("PERMISSION_DENIED: not the owner")
    res = _gm(ws).apply_abac_policy(_mask_spec())
    assert res == {"success": False, "error": "PERMISSION_DENIED: not the owner"}


def test_drop_abac_without_a_workspace_client_fails():
    ref = {"on_securable_type": "SCHEMA", "on_securable_fullname": "main.sales", "name": "p"}
    assert _gm(None).drop_abac_policy(ref)["success"] is False


def test_drop_abac_dry_run_deletes_nothing():
    ws = MagicMock()
    ref = {"on_securable_type": "SCHEMA", "on_securable_fullname": "main.sales", "name": "p"}
    res = _gm(ws).drop_abac_policy(ref, dry_run=True)
    assert res["success"] is True and res["dry_run"] is True and res["message"] == "Would drop ABAC policy p"
    ws.policies.delete_policy.assert_not_called()


def test_drop_abac_deletes_the_policy_on_its_securable():
    ws = MagicMock()
    ref = {"on_securable_type": "SCHEMA", "on_securable_fullname": "main.sales", "name": "p"}
    assert _gm(ws).drop_abac_policy(ref) == {"success": True, "message": "Dropped ABAC policy p"}
    ws.policies.delete_policy.assert_called_once_with("SCHEMA", "main.sales", "p")


def test_drop_abac_missing_policy_counts_as_gone():
    name = "ontos_column_mask_0123456789ab"
    ref = {"on_securable_type": "SCHEMA", "on_securable_fullname": "main.sales", "name": name}
    for err in (f"Policy {name} does not exist", f"Policy '{name}' NOT FOUND"):
        ws = MagicMock()
        ws.policies.delete_policy.side_effect = RuntimeError(err)
        assert _gm(ws).drop_abac_policy(ref) == {"success": True, "message": f"ABAC policy {name} already gone"}


def test_drop_abac_a_missing_container_is_not_proof_the_policy_is_gone():
    """Isaac review: 'not found' about the schema (or one the caller can't see) kept dropping the restriction."""
    name = "ontos_column_mask_0123456789ab"
    ref = {"on_securable_type": "SCHEMA", "on_securable_fullname": "main.sales", "name": name}
    ws = MagicMock()
    ws.policies.delete_policy.side_effect = RuntimeError("Schema 'main.sales' does not exist")
    assert _gm(ws).drop_abac_policy(ref)["success"] is False


def test_drop_abac_other_errors_fail_so_the_restriction_stays_tracked():
    ws = MagicMock()
    ws.policies.delete_policy.side_effect = RuntimeError("PERMISSION_DENIED")
    ref = {"on_securable_type": "SCHEMA", "on_securable_fullname": "main.sales", "name": "p"}
    res = _gm(ws).drop_abac_policy(ref)
    assert res == {"success": False, "error": "PERMISSION_DENIED"}


# ------------------------------------------------------------ SDK PolicyInfo for column masks

def test_column_mask_policy_info_targets_the_schema_and_the_masked_column():
    info = _abac_policy_info(_mask_spec())
    assert info.policy_type == PolicyType.POLICY_TYPE_COLUMN_MASK
    assert info.row_filter is None
    assert info.column_mask.function_name == "gov.abac.mask"
    assert info.column_mask.on_column == "c" and info.column_mask.using is None  # no extra arguments
    assert info.on_securable_type == SecurableType.SCHEMA and info.on_securable_fullname == "main.sales"
    assert info.for_securable_type == SecurableType.TABLE
    assert info.to_principals == ["contractors"]
    assert [(m.alias, m.condition) for m in info.match_columns] == [("c", "has_tag_value('pii', 'ssn')")]


def test_column_mask_policy_info_passes_using_arguments_and_alias():
    spec = {"kind": "column_mask", "name": "ontos_column_mask_x", "comment": "c", "on_securable_type": "TABLE",
            "on_securable_fullname": "main.sales.customers", "to_principals": ["a"], "function_name": "gov.abac.mask",
            "match_condition": "has_tag('pii')", "alias": "col", "using": [{"constant": "x"}]}
    info = _abac_policy_info(spec)
    assert info.column_mask.on_column == "col"
    assert [u.constant for u in info.column_mask.using] == ["'x'"]  # a SQL literal, as UC requires (#1196)
    assert info.on_securable_type == SecurableType.TABLE
    assert info.match_columns[0].alias == "col"
