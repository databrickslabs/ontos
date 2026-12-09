"""ARF 1.2.0 beta, author feedback A6: disputed evidence is disclosed, not hidden (#1294).

The DNA sample is read exactly as before. Alongside it, the run records how the sample breaks
down by observation status (REPORTED / CORROBORATED / DISPUTED) and why observations were left
out: not DNA-contributing, unknown actor, fact gaps, out of scope, missing an operand. The counts
are disclosure only; a failed count never fails the measurement.
"""
from datetime import datetime, timedelta, timezone

import pytest

from src.common import adm
from src.common.adm_sql import AdmQueryError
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


def _fake(monkeypatch, observed, *, not_contributing=4, count_fails=False):
    def fake_query(self, sql, **kw):
        if "COUNT(*)" in sql:
            if count_fails:
                raise AdmQueryError("The ADM read failed.", code="adm_query_failed")
            return [{"n": not_contributing}]
        if "observed_decision_provenance" in sql:
            return list(observed)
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


def test_the_excluded_rows_are_counted_by_reason(db_session, monkeypatch):
    _fake(monkeypatch, [_obs(1, "DISPUTED")], not_contributing=7)
    _, _, run = _measured(db_session, "disc-excluded")
    excluded = run.sample_basis["disclosure"]["excluded"]
    assert excluded["not_contributing"] == 7
    assert excluded["identity_unknown"] == 1      # no VERIFIED link for the actor
    assert excluded["fact_gaps"] == 0
    assert excluded["out_of_scope"] == 0
    assert excluded["missing_operand"] == 0


def test_a_failed_count_is_reported_as_unknown_and_the_measurement_still_succeeds(db_session, monkeypatch):
    _fake(monkeypatch, [_obs(1, "REPORTED")], count_fails=True)
    _, _, run = _measured(db_session, "disc-count-fails")
    assert run.status == "succeeded"
    assert run.sample_basis["disclosure"]["excluded"]["not_contributing"] is None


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
