"""ARF 1.2.0 beta, author feedback A6: disputed evidence is disclosed, not hidden (#1294).

The DNA sample is read exactly as before. Alongside it, the run records the sample by observation
status (every status, UNRECORDED included), what was left out of the measurement (not
DNA-contributing, out of scope), and the rows a check could not read. Disclosure only.
"""
from datetime import datetime, timedelta, timezone

import pytest

from src.common import adm
from src.controller import authority_adm_manager as adm_mod
from src.controller.authority_resolution_manager import AuthorityResolutionManager
from src.db_models.app_settings import AppSettingDb
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput, EvidenceSlice
from src.routes import authority_resolution_routes as routes

SCHEMA = "demo.arf_adm"
EVENT = datetime.now(timezone.utc) - timedelta(days=2)


def _obs(i, status):
    return {
        "observation_id": f"obs-{i}", "business_decision_id": f"bd-{i}", "action_code": "approve",
        "object_ref": "dp-1", "actor_entity_id": None, "actor_role": "approver",
        "event_at": EVENT, "approval_evidence_id": None, "context": "{}", "observation_status": status,
    }


def _fake(monkeypatch, observed, *, not_contributing=4):
    """The sample statement answers with the window column on each row, as the warehouse does."""
    rows = [dict(o, not_contributing_total=not_contributing) for o in observed]

    def fake_query(self, sql, **kw):
        if "observed_decision_provenance" in sql:
            return list(rows)
        return []

    monkeypatch.setattr(AuthorityResolutionManager, "_adm_query", fake_query)


def _measured(db, slug, *, observed_rows=None):
    db.add(AppSettingDb(key=adm_mod.SHARED_SCHEMA_SETTING, value=SCHEMA))
    db.commit()
    mgr = AuthorityResolutionManager()
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name=f"AR {slug}", slug=slug, criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")],
        evidence_slice=EvidenceSlice(action_codes=["approve"]),
    ), caller_is_admin=True)
    db.commit()
    run = mgr.compute_dnaco(db, rel.id)
    db.commit()
    return mgr, rel, run


def test_the_sample_is_broken_down_by_observation_status(db_session, monkeypatch):
    observed = [_obs(1, "REPORTED"), _obs(2, "REPORTED"), _obs(3, "CORROBORATED"), _obs(4, "DISPUTED")]
    _fake(monkeypatch, observed)
    _, _, run = _measured(db_session, "disc-status")
    assert run.status == "succeeded"
    assert run.sampled_count == 4  # the sample itself is unchanged
    disclosure = run.sample_basis["disclosure"]
    assert disclosure["sampled"] == 4
    assert disclosure["observation_status"] == {"REPORTED": 2, "CORROBORATED": 1, "DISPUTED": 1}


def test_excluded_lists_only_rows_not_measured_and_skips_are_reported_apart(db_session, monkeypatch):
    _fake(monkeypatch, [_obs(1, "DISPUTED")], not_contributing=7)
    _, _, run = _measured(db_session, "disc-excluded")
    disclosure = run.sample_basis["disclosure"]
    assert disclosure["excluded"] == {"not_contributing": 7, "out_of_scope": 0}
    assert disclosure["skipped_by_checks"] == {"missing_operand": 0, "unknown_actor_rows": 1, "fact_gap_rows": 0}


def test_a_slice_without_the_count_reports_it_as_unknown(db_session, monkeypatch):
    """A read that carries no window column (an older fake or a partial read) reports None, not zero."""
    _fake(monkeypatch, [_obs(1, "REPORTED")])
    monkeypatch.setattr(AuthorityResolutionManager, "_adm_query",
                        lambda self, sql, **kw: [_obs(1, "REPORTED")] if "observed_decision_provenance" in sql else [])
    _, _, run = _measured(db_session, "disc-no-count")
    assert run.status == "succeeded"
    assert run.sample_basis["disclosure"]["excluded"]["not_contributing"] is None


def test_every_status_is_counted_over_the_sampled_rows(db_session, monkeypatch):
    _fake(monkeypatch, [_obs(1, "REPORTED"), _obs(2, None), _obs(3, "SUPERSEDED")])
    _, _, run = _measured(db_session, "disc-all-statuses")
    assert run.sample_basis["disclosure"]["observation_status"] == {"REPORTED": 1, "UNRECORDED": 1, "SUPERSEDED": 1}


def test_the_run_list_carries_the_disclosure(db_session, monkeypatch):
    _fake(monkeypatch, [_obs(1, "CORROBORATED")], not_contributing=2)
    _, rel, _ = _measured(db_session, "disc-route")
    runs = __import__("asyncio").run(routes.list_dna_runs(rel.id, db_session, True))
    assert runs[0]["disclosure"]["observation_status"] == {"CORROBORATED": 1}
    assert runs[0]["disclosure"]["excluded"]["not_contributing"] == 2


def test_a_supplied_sample_has_no_status_breakdown(db_session, monkeypatch):
    _fake(monkeypatch, [])
    db_session.add(AppSettingDb(key=adm_mod.SHARED_SCHEMA_SETTING, value=SCHEMA))
    db_session.commit()
    mgr = AuthorityResolutionManager()
    rel = mgr.create_relation(db_session, AuthorityRelationCreate(
        name="AR supplied", slug="disc-supplied", criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")],
    ), caller_is_admin=True)
    db_session.commit()
    run = mgr.compute_dnaco(db_session, rel.id, rows=[{"actor_identity": "a"}])
    db_session.commit()
    assert run.sample_basis["source"] == "supplied"
    assert run.sample_basis["disclosure"]["observation_status"] is None


def test_the_count_rides_on_the_sample_statement_and_treats_null_as_not_contributing():
    from datetime import timedelta as _td
    from src.common import adm as _adm
    now = datetime.now(timezone.utc)
    sql = _adm.observed_sample_sql(
        SCHEMA, action_codes=["approve"], object_refs=[], window_start=now - _td(days=90), window_end=now,
        as_of=now, seed="s", sample_size=10)
    assert "not_contributing_total" in sql
    assert "dna_contribution_flag IS NOT TRUE" in sql
    assert "WHERE dna_contribution_flag = true" in sql
    assert sql.count("observed_decision_provenance") == 1
