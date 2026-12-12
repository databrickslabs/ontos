"""ARF 1.2.0 beta, author feedback A7: the structural score is traceable (#1294).

The structural score and its per-item breakdown are kept on each DNA run and in each recorded
decision's provenance. It stays display-only: a missing essential changes the score, never a
verdict, a magnitude or an activation.
"""
import asyncio

from src.controller.authority_resolution_manager import AuthorityResolutionManager
from src.db_models.authority_resolution import AuthorityDecisionDb
from src.models.authority_resolution import AffirmationInput, AuthorityRelationCreate, CriterionInput, EvidenceSlice
from src.routes import authority_resolution_routes as routes

ITEMS = ["justification", "object", "evidence_slice", "decision_check", "approver"]


def _ar(mgr, db, slug, **kwargs):
    kwargs.setdefault("object_id", "dp-1")
    kwargs.setdefault("justification_chain", {"policy_id": "pol-1"})
    kwargs.setdefault("evidence_slice", EvidenceSlice(action_codes=["approve"]))
    kwargs.setdefault("criteria", [CriterionInput(name="Ok", rule="ASSERT TRUE")])
    kwargs.setdefault("affirmations", [AffirmationInput(role="Approver", principal="approver@x.com")])
    rel = mgr.create_relation(db, AuthorityRelationCreate(name=f"AR {slug}", slug=slug, **kwargs),
                              caller_is_admin=True)
    db.commit()
    return rel


def test_a_complete_definition_has_no_missing_items(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "st-complete")
    breakdown = mgr.structural_breakdown(rel)
    assert breakdown["score"] == 0.0
    assert breakdown["missing"] == []
    assert [i["key"] for i in breakdown["items"]] == ITEMS
    assert all(i["present"] for i in breakdown["items"])


def test_each_missing_item_is_named_and_the_score_follows(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "st-missing", object_id=None, evidence_slice=None)
    breakdown = mgr.structural_breakdown(rel)
    assert breakdown["missing"] == ["object", "evidence_slice"]
    assert breakdown["score"] == 0.4
    assert breakdown["display_only"] is True


def test_the_run_keeps_the_breakdown_and_the_dimension_matches_it(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "st-run", object_id=None)
    run = mgr.compute_dnaco(db_session, rel.id, rows=[{"actor_identity": "a"}])
    db_session.commit()
    structural = run.sample_basis["structural"]
    assert structural["missing"] == ["object"]
    assert run.per_dimension_scores["structural"]["magnitude"] == structural["score"]


def test_a_recorded_decision_keeps_the_breakdown_in_its_provenance(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "st-prov", evidence_slice=None)
    mgr.resolve(db_session, rel.slug, {"value": 1}, record=True, require_active=False)
    db_session.commit()
    decision = db_session.query(AuthorityDecisionDb).filter(AuthorityDecisionDb.relation_id == rel.id).one()
    assert decision.provenance["structural"]["missing"] == ["evidence_slice"]


def test_the_run_list_carries_the_breakdown(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "st-route")
    mgr.compute_dnaco(db_session, rel.id, rows=[{"actor_identity": "a"}])
    db_session.commit()
    runs = asyncio.run(routes.list_dna_runs(rel.id, db_session, True))
    assert runs[0]["structural"]["score"] == 0.0


def test_a_missing_item_does_not_change_the_verdict_or_the_magnitude(db_session):
    mgr = AuthorityResolutionManager()
    complete = _ar(mgr, db_session, "st-gate-a")
    incomplete = _ar(mgr, db_session, "st-gate-b", object_id=None, evidence_slice=None)
    a = mgr.resolve(db_session, complete.slug, {"value": 1}, record=False, require_active=False)
    b = mgr.resolve(db_session, incomplete.slug, {"value": 1}, record=False, require_active=False)
    assert a["verdict"] == b["verdict"]
    run_a = mgr.compute_dnaco(db_session, complete.id, rows=[{"actor_identity": "a"}])
    run_b = mgr.compute_dnaco(db_session, incomplete.id, rows=[{"actor_identity": "a"}])
    db_session.commit()
    assert run_a.magnitude == run_b.magnitude
