"""What a resolve tells about a person's facts, and the budget of the fact reads (#1659 review).

The gap codes, the reason a fact check gave and the facts digest say whether a person has a
verified identity link and a current entitlement. A Read-only caller who resolves for someone
else gets them withheld: only a caller with Use or the person the request names sees them.
The recorded decision keeps them. The codes about the AR's setup (no_schema, read_failed)
stay visible. The fact reads of a resolve have their own budget, apart from the MCP calls',
and the reads a chain repeats are cached.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common.adm_sql import ADM_QUERY_TIMEOUT, AdmQueryError, AdmRows, run_query
from src.common.features import FeatureAccessLevel
from src.common.mcp_resolver import Deadline
from src.controller import authority_adm_manager as adm_mod
from src.controller import authority_resolution_manager as arm
from src.controller.authority_resolution_manager import (
    FACTS_WITHHELD_REASON,
    RESOLVE_ADM_POLL_S,
    STATUS_ACTIVE,
    AuthorityResolutionManager,
    may_see_fact_gaps,
    withhold_fact_gaps,
)
from src.db_models.app_settings import AppSettingDb
from src.db_models.authority_resolution import AuthorityDecisionDb
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput, PrerequisiteInput

FEATURE = "authority-resolution"
RULE = "ASSERT fact.entitlement_current = True"
FAILURE = "No current entitlement."
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def _fact_ar(mgr, db, slug, prerequisites=None):
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name=slug, slug=slug, actor_role="approver",
        criteria=[CriterionInput(name="Current", rule=RULE, failure_message=FAILURE)],
        prerequisites=prerequisites,
    ), caller_is_admin=True)
    rel.status = STATUS_ACTIVE
    db.commit()
    return rel


@pytest.fixture
def unverified(db_session, monkeypatch):
    """A configured schema where the actor has no VERIFIED link: the person code identity_unverified."""
    db_session.add(AppSettingDb(key=adm_mod.SHARED_SCHEMA_SETTING, value="demo.arf_adm"))
    db_session.commit()
    queries = []

    def fake(self, sql, **kw):
        queries.append(sql)
        return []
    monkeypatch.setattr(AuthorityResolutionManager, "_adm_query", fake)
    return queries


# ---------------------------------------------------------------- who may see

def test_a_use_caller_sees_the_details_for_anyone():
    assert may_see_fact_gaps("someone@x", SimpleNamespace(email="me@x"), caller_can_use=True)


def test_the_person_resolved_sees_their_own_details():
    assert may_see_fact_gaps("Me@X", SimpleNamespace(email="me@x"), caller_can_use=False)


def test_a_read_only_caller_does_not_see_another_persons_details():
    assert not may_see_fact_gaps("someone@x", SimpleNamespace(email="me@x"), caller_can_use=False)
    assert not may_see_fact_gaps(None, SimpleNamespace(email="me@x"), caller_can_use=False)
    assert not may_see_fact_gaps("someone@x", None, caller_can_use=False)


def test_withholding_drops_the_person_codes_the_digest_and_fact_reasons_only():
    record = {
        "reason": "No current entitlement.",
        "provenance": {
            "facts": {"keys": ["entitlement_current"], "gaps": ["identity_unverified", "read_failed"],
                      "values_digest": "d"},
            "chain": [
                {"slug": "pre", "reads_facts": True, "reason": "No role.", "fact_gaps": ["no_role"]},
                {"slug": "amount", "reads_facts": False, "reason": "Value above the limit."},
            ],
        },
        "missing_fields": ["fact.entitlement_current", "value"],
    }
    out = withhold_fact_gaps(record)
    assert out["reason"] == FACTS_WITHHELD_REASON
    assert out["provenance"]["facts"] == {"keys": ["entitlement_current"], "gaps": ["read_failed"]}
    assert out["provenance"]["chain"][0]["reason"] == FACTS_WITHHELD_REASON
    assert out["provenance"]["chain"][0]["fact_gaps"] == []
    assert out["provenance"]["chain"][1]["reason"] == "Value above the limit."   # no facts read
    assert out["missing_fields"] == ["value"]
    assert record["provenance"]["facts"]["values_digest"] == "d"   # the input is not changed
    assert withhold_fact_gaps(None) is None


def test_a_reason_without_a_fact_read_is_kept():
    out = withhold_fact_gaps({"reason": "Value above the limit.", "reads_facts": False, "prerequisite_chain": []})
    assert out["reason"] == "Value above the limit."


# ---------------------------------------------------------------- resolve

def test_resolve_withholds_the_person_details_by_default_and_records_them(db_session, unverified):
    mgr = AuthorityResolutionManager()
    rel = _fact_ar(mgr, db_session, "gap-default")
    result = mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"})
    db_session.commit()
    assert result["verdict"] == "indeterminate"   # an unknown fact: not approved, not a denial
    assert result["fact_gaps"] == []
    assert "fact.entitlement_current" not in (result.get("missing_fields") or [])
    assert result["reason"] == FACTS_WITHHELD_REASON
    assert result["reads_facts"] is True
    decision = db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).one()
    assert decision.provenance["facts"]["gaps"] == ["identity_unverified"]
    assert "values_digest" in decision.provenance["facts"]

    shown = mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"}, record=False, disclose_fact_gaps=True)
    assert shown["fact_gaps"] == ["identity_unverified"]
    assert shown["reason"] != FACTS_WITHHELD_REASON


def test_a_missing_fact_is_never_a_field_to_supply(db_session, unverified):
    """``fact.entitlement_current`` used to reach ``missing_fields`` as ``entitlement_current``:
    past the withholding (which drops only ``fact.`` names), and a field no request can carry
    (#1827 follow-up). It is in ``fact_gaps`` instead."""
    mgr = AuthorityResolutionManager()
    rel = _fact_ar(mgr, db_session, "gap-not-a-field")
    for disclose in (False, True):
        result = mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"}, record=not disclose,
                             disclose_fact_gaps=disclose)
        assert result["verdict"] == "indeterminate"
        assert not result.get("missing_fields")
        # The reason names the fact only where the fact details may be seen.
        assert ("fact.entitlement_current" in result["reason"]) is disclose
    db_session.commit()
    decision = db_session.query(AuthorityDecisionDb).filter_by(relation_id=rel.id).one()
    assert "entitlement_current" not in str(decision.provenance.get("missing_fields") or [])


def test_the_setup_codes_stay_visible_when_the_rest_is_withheld(db_session):
    mgr = AuthorityResolutionManager()
    rel = _fact_ar(mgr, db_session, "gap-no-schema")
    result = mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"}, record=False)
    assert result["fact_gaps"] == ["no_schema"]   # about the AR, not the person
    assert result["reads_facts"] is False          # nobody's facts were read
    assert result["reason"] != FACTS_WITHHELD_REASON


def test_a_prerequisite_fact_read_withholds_the_parents_reason(db_session, unverified):
    mgr = AuthorityResolutionManager()
    _fact_ar(mgr, db_session, "gap-pre")
    parent = mgr.create_relation(db_session, AuthorityRelationCreate(
        name="parent", slug="gap-parent",
        criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")],
        prerequisites=[PrerequisiteInput(prerequisite_family_slug="gap-pre")],
    ), caller_is_admin=True)
    parent.status = STATUS_ACTIVE
    db_session.commit()
    result = mgr.resolve(db_session, parent.id, {"actor_identity": "a@x"}, record=False)
    assert result["verdict"] == "indeterminate"
    assert result["reads_facts"] is False
    assert result["prerequisite_chain"][0]["reads_facts"] is True
    assert result["reason"] == FACTS_WITHHELD_REASON                  # it embeds the hop's reason
    assert result["prerequisite_chain"][0]["reason"] == FACTS_WITHHELD_REASON
    # The parent's attribution to the blocking prerequisite is withheld the same way
    assert result["blocked_by"]["slug"] == "gap-pre"
    assert result["blocked_by"]["reason"] == FACTS_WITHHELD_REASON
    assert result["fact_gaps"] == []
    assert not [f for f in result.get("missing_fields") or [] if f.startswith("fact.")]

    shown = mgr.resolve(db_session, parent.id, {"actor_identity": "a@x"}, record=False, disclose_fact_gaps=True)
    assert shown["fact_gaps"] == ["identity_unverified"]
    assert shown["blocked_by"]["reason"] != FACTS_WITHHELD_REASON


def test_the_test_dialog_shows_the_details_when_the_route_says_so(db_session, unverified):
    mgr = AuthorityResolutionManager()
    rel = _fact_ar(mgr, db_session, "gap-test-dialog")
    result = mgr.test_relation(db_session, rel.id, {"actor_identity": "a@x"},
                               caller_can_write=True, caller_is_admin=False, disclose_fact_gaps=True)
    assert result["fact_gaps"] == ["identity_unverified"]


def _tool_ctx(db, level, email=None):
    from src.tools.base import ToolCaller, ToolContext
    caller = ToolCaller(email=email, auth_path="test", permissions={FEATURE: level})
    return ToolContext(db=db, settings=MagicMock(), caller=caller)


@pytest.fixture
def inline_threadpool(monkeypatch):
    import src.tools.authority_resolution as artools

    async def run_here(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(artools, "run_in_threadpool", run_here)
    return artools


def test_the_mcp_resolve_shows_the_details_only_to_use_or_the_person(
        db_session, unverified, inline_threadpool):
    from src.tools.authority_resolution import ResolveAuthorityTool
    mgr = AuthorityResolutionManager()
    rel = _fact_ar(mgr, db_session, "gap-mcp")
    tool = ResolveAuthorityTool()
    ro = FeatureAccessLevel.READ_ONLY
    use = FeatureAccessLevel.USE

    # A Read-only caller can't resolve for someone else at all, so no details reach them.
    other = asyncio.run(tool.execute(_tool_ctx(db_session, ro, "me@x"), ar_id=rel.id, actor_identity="a@x"))
    assert other.success is False and other.error_code == "authority_permission_denied"

    self_ = asyncio.run(tool.execute(_tool_ctx(db_session, ro, "a@x"), ar_id=rel.id, actor_identity="a@x"))
    assert self_.success and self_.data["fact_gaps"] == ["identity_unverified"]

    user = asyncio.run(tool.execute(_tool_ctx(db_session, use, "me@x"), ar_id=rel.id, actor_identity="a@x"))
    assert user.success and user.data["fact_gaps"] == ["identity_unverified"]

    writer = asyncio.run(tool.execute(_tool_ctx(db_session, FeatureAccessLevel.READ_WRITE, "me@x"),
                                      ar_id=rel.id, actor_identity="a@x"))
    assert writer.success and writer.data["fact_gaps"] == ["identity_unverified"]


# ---------------------------------------------------------------- the fact budget

def test_a_fact_read_past_the_budget_fails_closed_without_a_statement(monkeypatch):
    calls = []
    monkeypatch.setattr(arm, "workspace_and_warehouse", lambda: (object(), "wh"))
    monkeypatch.setattr(arm, "run_query", lambda *a, **k: calls.append(k) or AdmRows([]))
    with pytest.raises(AdmQueryError) as exc:
        AuthorityResolutionManager()._adm_query("SELECT 1", deadline=Deadline(0))
    assert exc.value.code == ADM_QUERY_TIMEOUT
    assert calls == []


def test_a_fact_read_gets_only_the_budget_that_is_left(monkeypatch):
    calls = []
    monkeypatch.setattr(arm, "workspace_and_warehouse", lambda: (object(), "wh"))
    monkeypatch.setattr(arm, "run_query", lambda *a, **k: calls.append(k) or AdmRows([]))
    AuthorityResolutionManager()._adm_query("SELECT 1", deadline=Deadline(3.0))
    assert 0 < calls[0]["timeout_s"] <= 3.0
    assert calls[0]["poll_s"] == RESOLVE_ADM_POLL_S
    AuthorityResolutionManager()._adm_query("SELECT 1")   # outside a resolve: the defaults
    assert "timeout_s" not in calls[1] and "poll_s" not in calls[1]


def test_the_fact_reads_have_their_own_budget_apart_from_the_mcp_calls(db_session, monkeypatch):
    seen = []
    real = AuthorityResolutionManager._facts_for

    def spy(self, db, relation, req, rctx=None):
        seen.append(rctx)
        return real(self, db, relation, req, rctx=rctx)

    monkeypatch.setattr(AuthorityResolutionManager, "_facts_for", spy)
    mgr = AuthorityResolutionManager()
    rel = _fact_ar(mgr, db_session, "gap-budget")
    mgr.resolve(db_session, rel.id, {"actor_identity": "a@x"}, record=False)
    rctx = seen[0]
    assert isinstance(rctx.facts_deadline, Deadline) and rctx.facts_deadline is not rctx.deadline
    assert rctx.facts_deadline.remaining() > 0


def test_a_chain_reads_the_same_identity_links_once(db_session, unverified):
    mgr = AuthorityResolutionManager()
    _fact_ar(mgr, db_session, "gap-cache-pre")
    head = _fact_ar(mgr, db_session, "gap-cache-head",
                    prerequisites=[PrerequisiteInput(prerequisite_family_slug="gap-cache-pre")])
    mgr.resolve(db_session, head.id, {"actor_identity": "a@x"}, record=False)
    identity_reads = [q for q in unverified if "`source_identity_map`" in q]
    assert len(identity_reads) == 1


def test_run_query_never_sleeps_past_its_deadline():
    sleeps, now = [], [0.0]

    class Stmt:
        def execute_statement(self, **kw):
            return SimpleNamespace(statement_id="s", status=SimpleNamespace(state="PENDING"))

        def get_statement(self, sid):
            return SimpleNamespace(statement_id=sid, status=SimpleNamespace(state="RUNNING"))

        def cancel_execution(self, sid):
            pass

    def sleep(s):
        sleeps.append(s)
        now[0] += s

    with pytest.raises(AdmQueryError) as exc:
        run_query("SELECT 1", ws=SimpleNamespace(statement_execution=Stmt()), warehouse_id="wh",
                  timeout_s=0.5, poll_s=0.2, sleep=sleep, clock=lambda: now[0])
    assert exc.value.code == ADM_QUERY_TIMEOUT
    assert sum(sleeps) == pytest.approx(0.5)
    assert all(s <= 0.2 for s in sleeps)


def test_run_query_stops_fetching_chunks_at_its_deadline():
    now = [0.0]

    class Stmt:
        def execute_statement(self, **kw):
            cols = [SimpleNamespace(name="x", type_name=SimpleNamespace(value="STRING"))]
            return SimpleNamespace(
                statement_id="s", status=SimpleNamespace(state="SUCCEEDED"),
                manifest=SimpleNamespace(schema=SimpleNamespace(columns=cols)),
                result=SimpleNamespace(data_array=[["a"]], next_chunk_index=1),
            )

        def get_statement_result_chunk_n(self, sid, index):
            now[0] += 1.0   # every chunk takes a second
            return SimpleNamespace(data_array=[["b"]], next_chunk_index=index + 1)

    with pytest.raises(AdmQueryError) as exc:
        run_query("SELECT 1", ws=SimpleNamespace(statement_execution=Stmt()), warehouse_id="wh",
                  timeout_s=2.5, sleep=lambda s: None, clock=lambda: now[0])
    assert exc.value.code == ADM_QUERY_TIMEOUT
