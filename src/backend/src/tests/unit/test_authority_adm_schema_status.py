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


def test_a_schema_with_no_adm_tables_is_not_found_not_nonconformant(monkeypatch):
    monkeypatch.setattr(adm_mod, "run_query", lambda sql, **kw: [])
    monkeypatch.setattr(adm_mod, "workspace_and_warehouse", lambda: (object(), "wh"))
    with pytest.raises(adm.AdmError) as exc:
        AuthorityAdmManager().conformance("empty.schema")
    assert exc.value.code == adm_mod.ADM_SCHEMA_NOT_FOUND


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


def test_the_seed_still_creates_exactly_the_pinned_tables_after_rendering():
    created = set(re.findall(r"CREATE TABLE IF NOT EXISTS `lab`\.`adm_test`\.`(\w+)`",
                             adm.render_placeholders(SEED, "lab.adm_test")))
    assert created == set(adm.TABLES)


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
    assert len(refs) == 4
    prefixes = ["dp:trade-promotion-", "grant:platform-", "request:role-", "dp:decommission-"]
    for ar_refs, prefix in zip(refs, prefixes):
        assert prefix in ar_refs
        assert f"concat('{prefix}'" in SEED or f"'{prefix}'" in SEED


@pytest.mark.parametrize("key", [
    "expected_margin_pct", "has_vp_sign_off",            # Trade Promotion
    "mfa_enabled", "has_sod_conflict", "grantee", "env", "tier",   # Platform Access
    "system", "sponsor_role", "has_expiry_date",         # Ontos Role Request
    "active_consumer_count", "retention_plan_approved",  # Decommissioning
])
def test_the_seed_carries_every_operand_the_demo_checks_read(key):
    assert f'"{key}": ' in SEED or f'"{key}", ' in SEED or f'"{key}"' in SEED


@pytest.mark.parametrize("expression", [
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
