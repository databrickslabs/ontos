"""Evidence SQL reads only allow-listed catalogs (#859 review; Lars's decision).

The list is an app setting, empty by default, and no route or screen fills it: table
evidence stays off in this release. The save refuses a table outside the list, and the run
refuses it again. Only an Admin changes the list (the manager call the tests use).
"""
import pytest

from src.controller.authority_resolution_manager import (
    AuthorityEvidenceSourceError,
    AuthorityPermissionError,
    AuthorityResolutionManager,
)
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput

CHECK = CriterionInput(name="Limit", rule="ASSERT obj.value <= 5")


def _binding(table):
    return {"source_table_fqn": table, "row_filter": None, "column_map": {}}


def test_by_default_no_evidence_catalog_is_readable(db_session):
    mgr = AuthorityResolutionManager()
    assert AuthorityResolutionManager.evidence_allowed_catalogs(db_session) == []
    with pytest.raises(AuthorityEvidenceSourceError) as exc:
        mgr.refuse_unlisted_evidence(db_session, "hr.payroll.salaries")
    assert exc.value.code == "authority_evidence_source_refused"
    assert isinstance(exc.value, AuthorityPermissionError)
    # The refusal doesn't send the author to a setting that doesn't exist.
    assert "settings" not in str(exc.value)


def test_no_route_changes_the_evidence_catalogs():
    from src.routes.authority_resolution_routes import router
    assert not [r.path for r in router.routes if "catalog" in getattr(r, "path", "")]


def test_an_admin_allow_lists_a_catalog_and_only_that_catalog_is_readable(db_session):
    mgr = AuthorityResolutionManager()
    AuthorityResolutionManager.set_evidence_allowed_catalogs(db_session, ["Ops"], caller_is_admin=True)
    mgr.refuse_unlisted_evidence(db_session, "ops.sales.orders")        # listed (case-insensitive)
    with pytest.raises(AuthorityEvidenceSourceError):
        mgr.refuse_unlisted_evidence(db_session, "hr.payroll.salaries")


def test_only_an_admin_changes_the_list(db_session):
    with pytest.raises(AuthorityPermissionError):
        AuthorityResolutionManager.set_evidence_allowed_catalogs(db_session, ["ops"], caller_is_admin=False)
    assert AuthorityResolutionManager.evidence_allowed_catalogs(db_session) == []


def test_a_save_naming_an_unlisted_table_is_refused(db_session):
    mgr = AuthorityResolutionManager()
    with pytest.raises(AuthorityEvidenceSourceError):
        mgr.create_relation(db_session, AuthorityRelationCreate(
            name="Evidence AR", slug="evidence-save", criteria=[CHECK],
            evidence_binding=_binding("hr.payroll.salaries"),
        ), current_user="author@x.com", caller_is_admin=True)


def test_a_run_reading_an_unlisted_table_is_refused_before_any_query(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    reads = []
    monkeypatch.setattr("src.common.config.get_settings", lambda: type("S", (), {"DATABRICKS_WAREHOUSE_ID": "w"})())
    monkeypatch.setattr("src.common.workspace_client.get_workspace_client", lambda *a, **k: reads.append(1))
    with pytest.raises(AuthorityEvidenceSourceError):
        mgr._read_evidence_rows(_binding("hr.payroll.salaries"), db=db_session)
    assert reads == []
