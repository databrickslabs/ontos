"""DNA facts are read as of each observed event (ARF 1.2.0 slice 4, user decision A).

An event is judged by the entitlement that held at its own event_at: before the grant, inside
its validity, after its revocation, or for an actor with no VERIFIED identity (unknown, skipped).
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from src.common import authority_resolution_dna as dna
from src.common.adm_sql import AdmRows
from src.controller import authority_adm_manager as adm_mod
from src.controller.authority_resolution_manager import AuthorityResolutionManager
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput, EvidenceSlice

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
SCHEMA = "demo.arf_adm"
RULE = "ASSERT fact.entitlement_current = True"


def _obs(i, entity, event_at):
    return {"observation_id": f"obs-{i}", "business_decision_id": f"bd-{i}", "action_code": "approve",
            "object_ref": "dp:x", "actor_entity_id": entity, "actor_role": "APPROVER", "event_at": event_at,
            "approval_evidence_id": None, "context": "{}", "observation_status": "REPORTED"}


def _fake(observed):
    def fake(self, sql, **kw):
        if "observed_decision_provenance" in sql:
            return AdmRows(observed)
        if "`source_identity_map`" in sql:
            return [{"source_id": "a@x", "entity_id": "E1", "valid_from": NOW - timedelta(days=90), "valid_to": None}]
        if "`entitlements`" in sql:
            return [{"entitlement_id": "e1", "entity_id": "E1", "role_id": "approver",
                     "valid_from": NOW - timedelta(days=30), "valid_to": None,
                     "revoked_at": NOW - timedelta(days=5), "claim_status": "VERIFIED"}]
        if "`roles`" in sql:
            return [{"role_id": "approver", "permissions": '["approve"]',
                     "valid_from": NOW - timedelta(days=100), "valid_to": None}]
        return []
    return fake


def _ar(mgr, db):
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name="as-of", slug="as-of", actor_role="approver",
        criteria=[CriterionInput(name="Current", rule=RULE)],
        evidence_slice=EvidenceSlice(action_codes=["approve"])), caller_is_admin=True)
    db.commit()
    return rel


def test_each_event_is_judged_by_the_entitlement_at_its_own_time(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    from src.db_models.app_settings import AppSettingDb
    db_session.add(AppSettingDb(key=adm_mod.SHARED_SCHEMA_SETTING, value=SCHEMA))
    db_session.commit()
    observed = [
        _obs(1, "E1", NOW - timedelta(days=40)),   # before the grant
        _obs(2, "E1", NOW - timedelta(days=20)),   # inside its validity
        _obs(3, "E1", NOW - timedelta(days=1)),    # after its revocation
        _obs(4, "E9", NOW - timedelta(days=20)),   # no VERIFIED identity
    ]
    monkeypatch.setattr(AuthorityResolutionManager, "_adm_query", _fake(observed))
    rel = _ar(mgr, db_session)
    sample = mgr._collect_evidence(db_session, rel, SimpleNamespace(started_at=NOW))

    current = [row["fact"]["entitlement_current"] for row in sample.rows]
    assert current == [False, True, False, None]
    assert sample.basis["fact_gaps"] == {"no_entitlement": 2, "identity_unverified": 1}

    result = dna.compute_dnaco(
        [dna.Criterion(code="current", rule=RULE, direction=dna.DIR_ACTUAL_EXCEEDS)], sample.rows)
    assert result.skipped_count == 1      # the unverified actor's row is unknown, not divergent
    assert result.sampled_count == 3
    assert result.divergent_count == 2    # before the grant and after the revocation


def test_the_entitlement_read_is_batched_as_of_the_snapshot_and_role_matched(db_session, monkeypatch):
    seen = []
    base = _fake([_obs(1, "E1", NOW - timedelta(days=20))])

    def recording(self, sql, **kw):
        seen.append(sql)
        return base(self, sql, **kw)

    mgr = AuthorityResolutionManager()
    from src.db_models.app_settings import AppSettingDb
    db_session.add(AppSettingDb(key=adm_mod.SHARED_SCHEMA_SETTING, value=SCHEMA))
    db_session.commit()
    monkeypatch.setattr(AuthorityResolutionManager, "_adm_query", recording)
    rel = _ar(mgr, db_session)
    mgr._collect_evidence(db_session, rel, SimpleNamespace(started_at=NOW))
    entitlement_reads = [q for q in seen if "`entitlements`" in q]
    assert entitlement_reads and "role_id = 'approver'" in entitlement_reads[0]
    assert "entity_id IN ('E1')" in entitlement_reads[0]
    assert "recorded_at <= CAST(" in entitlement_reads[0]


def test_a_failed_fact_read_leaves_the_rows_unknown_not_true(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    from src.db_models.app_settings import AppSettingDb
    from src.common.adm_sql import AdmQueryError
    db_session.add(AppSettingDb(key=adm_mod.SHARED_SCHEMA_SETTING, value=SCHEMA))
    db_session.commit()
    observed = [_obs(1, "E1", NOW - timedelta(days=20))]
    base = _fake(observed)

    def failing_facts(self, sql, **kw):
        if "`entitlements`" in sql:
            raise AdmQueryError("The ADM statement failed.")
        return base(self, sql, **kw)

    monkeypatch.setattr(AuthorityResolutionManager, "_adm_query", failing_facts)
    rel = _ar(mgr, db_session)
    sample = mgr._collect_evidence(db_session, rel, SimpleNamespace(started_at=NOW))
    assert sample.rows[0]["fact"] == {}
    assert sample.basis["fact_gaps"] == {"adm_query_failed": 1}
    result = dna.compute_dnaco(
        [dna.Criterion(code="current", rule=RULE, direction=dna.DIR_ACTUAL_EXCEEDS)], sample.rows)
    assert result.sampled_count == 0      # every row unknown: the run can't be measured, and it says so
