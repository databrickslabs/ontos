"""A fact-based denial records why the facts were missing (ARF 1.2.0 slice 4, review finding 3).

The decision's provenance carries the gap codes next to the values, so an author can tell
"no schema", "no identity", "an unverified identity", "no entitlement", "no role" and
"the read failed" apart from a real failing check.
"""
from datetime import datetime, timedelta, timezone

import pytest

from src.common.adm_sql import AdmQueryError
from src.controller import authority_adm_manager as adm_mod
from src.controller.authority_resolution_manager import AuthorityResolutionManager, STATUS_ACTIVE
from src.db_models.app_settings import AppSettingDb
from src.db_models.authority_resolution import AuthorityDecisionDb
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
SCHEMA = "demo.arf_adm"
RULE = "ASSERT fact.entitlement_current = True"


def _active_ar(mgr, db):
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name="gaps", slug="gaps", actor_role="approver",
        criteria=[CriterionInput(name="Current", rule=RULE, failure_message="No current entitlement.")],
    ), caller_is_admin=True)
    rel.status = STATUS_ACTIVE
    db.commit()
    return rel


def _gaps_of_last_decision(db, rel_id):
    decision = db.query(AuthorityDecisionDb).filter(AuthorityDecisionDb.relation_id == rel_id).order_by(
        AuthorityDecisionDb.created_at.desc()).first()
    return decision.provenance["facts"]["gaps"]


def _set_schema(db):
    db.add(AppSettingDb(key=adm_mod.SHARED_SCHEMA_SETTING, value=SCHEMA))
    db.commit()


def _adm(monkeypatch, *, links, entitlements=(), roles=(), fail_entitlements=False):
    from src.common.adm_sql import AdmRows

    def fake(self, sql, **kw):
        if "`source_identity_map`" in sql:
            return list(links)
        if "`entitlements`" in sql:
            if fail_entitlements:
                raise AdmQueryError("The ADM statement failed.")
            return list(entitlements)
        if "`roles`" in sql:
            return list(roles)
        return []
    monkeypatch.setattr(AuthorityResolutionManager, "_adm_query", fake)


def test_no_schema_is_recorded(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session)
    result = mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"})
    db_session.commit()
    assert result["verdict"] == "indeterminate"
    assert _gaps_of_last_decision(db_session, rel.id) == ["no_schema"]


def test_no_identity_is_recorded(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    _set_schema(db_session)
    _adm(monkeypatch, links=[])
    rel = _active_ar(mgr, db_session)
    mgr.resolve(db_session, rel.id, {})
    db_session.commit()
    assert _gaps_of_last_decision(db_session, rel.id) == ["no_identity"]


def test_an_unverified_identity_is_recorded(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    _set_schema(db_session)
    _adm(monkeypatch, links=[])   # the caller has no VERIFIED link
    rel = _active_ar(mgr, db_session)
    mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"})
    db_session.commit()
    assert _gaps_of_last_decision(db_session, rel.id) == ["identity_unverified"]


def test_a_verified_identity_without_an_entitlement_is_recorded(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    _set_schema(db_session)
    _adm(monkeypatch, links=[{"source_id": "a@x", "entity_id": "E1", "valid_from": NOW - timedelta(days=9),
                              "valid_to": None}], entitlements=[])
    rel = _active_ar(mgr, db_session)
    mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"})
    db_session.commit()
    assert _gaps_of_last_decision(db_session, rel.id) == ["no_entitlement"]


def test_a_failed_read_is_recorded_as_read_failed(db_session, monkeypatch):
    mgr = AuthorityResolutionManager()
    _set_schema(db_session)
    _adm(monkeypatch, links=[{"source_id": "a@x", "entity_id": "E1", "valid_from": NOW - timedelta(days=9),
                              "valid_to": None}], fail_entitlements=True)
    rel = _active_ar(mgr, db_session)
    result = mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"})
    db_session.commit()
    assert result["verdict"] == "indeterminate"
    assert _gaps_of_last_decision(db_session, rel.id) == ["read_failed"]


def test_the_resolve_result_names_the_fact_gaps_to_the_caller(db_session):
    mgr = AuthorityResolutionManager()
    rel = _active_ar(mgr, db_session)
    result = mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"}, record=False,
                         disclose_fact_gaps=True)
    assert result["verdict"] == "indeterminate"
    assert result["fact_gaps"] == ["no_schema"]


def test_a_resolve_without_fact_rules_reports_no_gaps(db_session):
    mgr = AuthorityResolutionManager()
    rel = mgr.create_relation(db_session, AuthorityRelationCreate(
        name="No facts", slug="no-facts", criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")],
    ), caller_is_admin=True)
    rel.status = STATUS_ACTIVE
    db_session.commit()
    result = mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"}, record=False)
    assert result["fact_gaps"] == []


def test_the_mcp_resolve_tool_describes_the_fact_gap_codes():
    from src.tools.authority_resolution import ResolveAuthorityTool
    assert "fact_gaps" in ResolveAuthorityTool.description
