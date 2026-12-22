"""The ADM schema status and the demo dataset (ARF 1.2.0 slice 4, review findings 1, 2 and 5).

A missing schema is ``unavailable`` with its own code, distinct from an existing schema with
the wrong tables (``nonconformant``). The demo dataset is parametrised by placeholder, and every
operand the demo Authority Relations' checks read is carried by the seed, so each is measurable.
"""
import re
from pathlib import Path

import pytest

from src.common import adm
from src.common.adm_sql import AdmQueryError, run_query
from src.controller import authority_adm_manager as adm_mod
from src.controller.authority_adm_manager import AuthorityAdmManager

DATA = Path(__file__).resolve().parents[2] / "data"
DEMO_DATA_SQL = (DATA / "demo_data_arf.sql").read_text()
SEED = (DATA / "adm" / "adm_demo_seed.sql").read_text()


# ------------------------------------------------------- 2. missing vs wrong schema

def test_a_missing_schema_is_unavailable_with_its_own_code(db_session, monkeypatch):
    def not_found(sql, **kw):
        raise AdmQueryError("The ADM statement failed.", remote_code="SCHEMA_NOT_FOUND")

    monkeypatch.setattr(adm_mod, "run_query", not_found)
    monkeypatch.setattr(adm_mod, "workspace_and_warehouse", lambda: (object(), "wh"))
    with pytest.raises(adm.AdmError) as exc:
        AuthorityAdmManager().conformance("ghost.schema")
    assert exc.value.code == adm_mod.ADM_SCHEMA_NOT_FOUND


def test_an_existing_schema_with_no_adm_tables_is_nonconformant_with_per_table_findings(monkeypatch):
    def fake(sql, **kw):
        return [{"schema_name": "empty"}] if "schemata" in sql else []

    monkeypatch.setattr(adm_mod, "run_query", fake)
    monkeypatch.setattr(adm_mod, "workspace_and_warehouse", lambda: (object(), "wh"))
    report = AuthorityAdmManager().conformance("empty.schema")
    assert report["status"] == "nonconformant"
    missing = {f["table"] for f in report["findings"] if f["code"] == "missing_table"}
    assert missing == set(adm.TABLES)


def test_a_schema_that_does_not_exist_is_not_found_by_the_existence_check(monkeypatch):
    monkeypatch.setattr(adm_mod, "run_query", lambda sql, **kw: [] if "schemata" in sql else [])
    monkeypatch.setattr(adm_mod, "workspace_and_warehouse", lambda: (object(), "wh"))
    with pytest.raises(adm.AdmError) as exc:
        AuthorityAdmManager().conformance("ghost.schema")
    assert exc.value.code == adm_mod.ADM_SCHEMA_NOT_FOUND


def test_an_sdk_not_found_is_the_warehouse_not_the_schema():
    class NotFound(Exception):
        pass

    class Stmt:
        def execute_statement(self, **kw):
            raise NotFound("warehouse abc gone")

    with pytest.raises(AdmQueryError) as exc:
        run_query("SELECT 1", ws=type("W", (), {"statement_execution": Stmt()})(), warehouse_id="wh")
    assert exc.value.code == "adm_warehouse_unavailable"


def test_a_missing_schema_never_comes_from_the_warehouse_not_found(monkeypatch):
    class NotFound(Exception):
        pass

    def warehouse_gone(sql, **kw):
        raise AdmQueryError("The SQL warehouse or statement is not available.", code="adm_warehouse_unavailable")

    monkeypatch.setattr(adm_mod, "run_query", warehouse_gone)
    monkeypatch.setattr(adm_mod, "workspace_and_warehouse", lambda: (object(), "wh"))
    with pytest.raises(AdmQueryError) as exc:
        AuthorityAdmManager().conformance("some.schema")
    assert exc.value.code == "adm_warehouse_unavailable"


@pytest.mark.parametrize("schema", ["", "   "])
def test_an_empty_schema_is_not_configured_for_the_ddl_and_the_demo(schema):
    with pytest.raises(adm.AdmError) as exc:
        AuthorityAdmManager().ddl(schema)
    assert exc.value.code == "adm_schema_not_configured"
    with pytest.raises(adm.AdmError) as exc:
        AuthorityAdmManager().demo_seed(schema)
    assert exc.value.code == "adm_schema_not_configured"


def test_the_demo_dataset_creates_each_pinned_table_once_and_its_seed_has_no_ddl():
    import re
    text = AuthorityAdmManager().demo_seed("lab.adm_test")
    created = re.findall(r"CREATE TABLE IF NOT EXISTS `lab`\.`adm_test`\.`(\w+)`", text)
    assert sorted(created) == sorted(adm.TABLES)
    seed = (DATA / "adm" / "adm_demo_seed.sql").read_text()
    assert "CREATE " not in seed


def test_an_existing_schema_with_the_wrong_tables_is_nonconformant(monkeypatch):
    rows = [{"table_name": "roles", "column_name": "role_id", "data_type": "STRING"}]
    monkeypatch.setattr(adm_mod, "run_query", lambda sql, **kw: rows)
    monkeypatch.setattr(adm_mod, "workspace_and_warehouse", lambda: (object(), "wh"))
    report = AuthorityAdmManager().conformance("wrong.schema")
    assert report["status"] == "nonconformant"
    assert any(f["code"] == "missing_table" for f in report["findings"])


def test_the_state_reports_a_missing_schema_as_unavailable_with_the_code(db_session, monkeypatch):
    from src.db_models.app_settings import AppSettingDb
    db_session.add(AppSettingDb(key=adm_mod.SHARED_SCHEMA_SETTING, value="ghost.schema"))
    db_session.commit()

    def not_found(self, schema):
        raise adm.AdmError(adm_mod.ADM_SCHEMA_NOT_FOUND, "missing", schema=schema)

    monkeypatch.setattr(AuthorityAdmManager, "conformance", not_found)
    state = AuthorityAdmManager().check(db_session, caller_is_admin=True)
    assert state["conformance"]["status"] == "unavailable"
    assert state["conformance"]["error_code"] == adm_mod.ADM_SCHEMA_NOT_FOUND


def test_a_workspace_not_found_statement_keeps_its_remote_code_without_the_text():
    class Stmt:
        def execute_statement(self, **kw):
            return type("R", (), {"statement_id": "s", "status": type("S", (), {
                "state": "FAILED",
                "error": type("E", (), {"message": "PERMISSION on hr.secret", "error_code": "SCHEMA_NOT_FOUND"})(),
            })()})()

    with pytest.raises(AdmQueryError) as exc:
        run_query("SELECT 1", ws=type("W", (), {"statement_execution": Stmt()})(), warehouse_id="wh")
    assert exc.value.params["remote_code"] == "SCHEMA_NOT_FOUND"
    assert "hr.secret" not in str(exc.value)


# ------------------------------------------------------- 1. the placeholders

def test_the_seed_uses_placeholders_only_and_renders_for_any_valid_schema():
    assert "`demo`" not in SEED
    rendered = adm.render_placeholders(SEED, "lab.adm_test")
    assert "__CATALOG__" not in rendered and "__SCHEMA__" not in rendered
    assert "`lab`.`adm_test`" in rendered


def test_the_seed_writes_into_the_pinned_tables_only():
    rendered = adm.render_placeholders(SEED, "lab.adm_test")
    written = set(re.findall(r"INTO `lab`\.`adm_test`\.`(\w+)`", rendered))
    # Only the pinned tables, and the observations the demo ARs read. The demo has no delegations.
    assert written <= set(adm.TABLES)
    assert {"observed_decision_provenance", "source_identity_map", "entitlements", "roles"} <= written


def test_the_placeholder_rendering_refuses_an_unsafe_schema():
    with pytest.raises(adm.AdmError):
        adm.render_placeholders(SEED, "a.b`; DROP TABLE x")


def test_the_demo_seed_endpoint_returns_the_rendered_dataset():
    text = AuthorityAdmManager().demo_seed("lab.adm_test")
    assert "`lab`.`adm_test`" in text and "__SCHEMA__" not in text


# ------------------------------------------------------- 5. every demo AR is measurable

def _demo_slice_refs():
    """The object refs each demo AR's slice reads, in the demo's order (AR1 to AR4)."""
    return re.findall(r'"object_refs": (\[[^\]]*\])', DEMO_DATA_SQL)


def test_each_demo_ar_reads_its_own_observations_from_the_seed():
    refs = _demo_slice_refs()
    assert len(refs) == 6
    prefixes = ["dp:trade-promotion-", "grant:platform-", "request:role-", "dp:decommission-",
                "market:clearance-", "budget:delegation-"]
    for ar_refs, prefix in zip(refs, prefixes):
        assert prefix in ar_refs
        assert f"concat('{prefix}'" in SEED or f"'{prefix}'" in SEED


@pytest.mark.parametrize("key", [
    "expected_margin_pct", "has_vp_sign_off",            # Trade Promotion
    "mfa_enabled", "has_sod_conflict", "grantee", "env", "tier",   # Platform Access
    "system", "sponsor_role", "has_expiry_date",         # Ontos Role Request
    "active_consumer_count", "retention_plan_approved",  # Decommissioning
    "market",                                            # Market Compliance Clearance
    "budget_usd",                                        # Promotion Budget Delegation
])
def test_the_seed_carries_every_operand_the_demo_checks_read(key):
    assert f'"{key}": ' in SEED or f'"{key}", ' in SEED or f'"{key}"' in SEED


@pytest.mark.parametrize("expression", [
    "CASE WHEN id % 5 = 0 THEN 'US'",                     # a market not cleared: the market rule diverges
    "CASE WHEN id % 4 = 0 THEN 2500000",                  # above the delegation ceiling
    "CASE WHEN id % 9 = 0 THEN 'false' ELSE 'true' END",        # no MFA: the MFA check diverges
    "CASE WHEN id % 6 = 0 THEN 'true' ELSE 'false' END",        # duty conflict: the SoD check diverges
    "CASE WHEN id % 11 = 0 THEN 'trade.marketing.director@demo.local'",  # self-grant: the prohibition
    "CASE WHEN id % 5 = 0 THEN 'Auditor' ELSE 'Data Steward' END",       # sponsor outside the list
    "CASE WHEN id % 8 = 0 THEN 'false' ELSE 'true' END",        # no expiry date
    "CASE WHEN id % 4 = 0 THEN '2' ELSE '0' END",               # consumers still active
    "CASE WHEN id % 3 = 0 THEN 'false' ELSE 'true' END",        # no approved retention plan
])
def test_the_seed_has_divergent_rows_for_each_demo_check(expression):
    assert expression in SEED
