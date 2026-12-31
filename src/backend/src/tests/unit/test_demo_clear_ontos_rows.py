"""Clearing demo data isn't blocked by rows Ontos itself makes for demo rows (#2152).

- The Authority Maturity seed added its "Affirmed by each function" gate to level 4
  of the ARF preset, which already has that gate (with the rule spelled
  ``MATCH (ar:AuthorityRelation) ASSERT ar.functions_covered = true``): a duplicate,
  on a demo level, that blocked the clear. The seed now sees the level's own gate,
  and a gate on a demo level is part of the level, so one added before goes with it.
- A Compute DNAco that fails (e.g. no ADM schema) keeps its run on purpose, and an
  MCP resolve records decisions: runs and decisions of a demo Authority Relation are
  part of it and go with it.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid

from src.controller.authority_resolution_manager import AuthorityResolutionManager
from src.db_models.authority_resolution import AuthorityDecisionDb, AuthorityDnaRunDb, AuthorityRelationDb
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.maturity import MaturityGateDb, MaturityLevelDb
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput
from src.repositories.maturity_repository import maturity_repo
from src.utils.demo_data_cleanup import plan_demo_clear, run_demo_clear

FUNCTIONS_SLUG = "ar-maturity-4-affirmed-by-each-function"


def _id():
    return str(uuid.uuid4())


def _policy(db, rule, slug=None):
    policy = CompliancePolicyDb(id=_id(), slug=slug, name=f"p-{uuid.uuid4().hex[:6]}", rule=rule,
                                category="Authority Maturity", severity="high", is_active=True)
    db.add(policy)
    db.flush()
    return policy


def _demo_ladder(db):
    """The ARF preset's four AR levels; level 4 with its own functions gate."""
    levels = []
    for order, name in [(1, "Documented"), (2, "Object-Resolved"), (3, "DNA-Measured"),
                        (4, "N-Functionally-Affirmed")]:
        level = MaturityLevelDb(id=uuid.uuid4(), level_order=order, name=name, entity_type="AuthorityRelation")
        db.add(level)
        levels.append(level)
    db.flush()
    policy = _policy(db, "MATCH (ar:AuthorityRelation) ASSERT ar.functions_covered = true")
    gate = MaturityGateDb(id=uuid.uuid4(), maturity_level_id=levels[3].id, compliance_policy_id=policy.id,
                          required=True, display_order=0)
    db.add(gate)
    db.flush()
    return levels, policy, gate


def _demo(levels, policies, gates, relations=()):
    return [
        ("authority_relations", "id", [r.id for r in relations]),
        ("maturity_gates", "id", [str(g.id) for g in gates]),
        ("maturity_levels", "id", [str(lv.id) for lv in levels]),
        ("compliance_policies", "id", [p.id for p in policies]),
    ]


def _clear(db, demo):
    plan = plan_demo_clear(db, demo)
    assert plan.blocking == {}, plan.blocking_report()
    deleted = run_demo_clear(db, plan)
    db.expire_all()  # the clear deletes with SQL, not through the session
    return deleted


def test_the_seed_doesnt_add_a_gate_the_level_already_has(db_session):
    levels, policy, gate = _demo_ladder(db_session)

    maturity_repo.seed_authority_defaults(db_session)   # startup / maturity routes
    db_session.flush()

    assert db_session.query(CompliancePolicyDb).filter_by(slug=FUNCTIONS_SLUG).count() == 0
    assert [g.id for g in db_session.query(MaturityGateDb).filter_by(maturity_level_id=levels[3].id)] == [gate.id]


def test_the_seed_still_adds_the_gate_to_a_level_without_it(db_session):
    levels, policy, gate = _demo_ladder(db_session)
    db_session.delete(gate)
    db_session.flush()

    maturity_repo.seed_authority_defaults(db_session)
    db_session.flush()

    added = db_session.query(CompliancePolicyDb).filter_by(slug=FUNCTIONS_SLUG).one()
    assert db_session.query(MaturityGateDb).filter_by(
        maturity_level_id=levels[3].id, compliance_policy_id=added.id).count() == 1


def test_a_gate_ontos_added_to_a_demo_level_goes_with_it(db_session):
    """Installs where the seed added the duplicate before this fix."""
    levels, policy, gate = _demo_ladder(db_session)
    added_policy = _policy(db_session, "ASSERT obj.functions_covered = True", slug=FUNCTIONS_SLUG)
    added = MaturityGateDb(id=uuid.uuid4(), maturity_level_id=levels[3].id, compliance_policy_id=added_policy.id,
                           required=True, display_order=1)
    db_session.add(added)
    db_session.flush()

    added_id = added.id
    deleted = _clear(db_session, _demo(levels, [policy], [gate]))

    assert deleted["maturity_gates"] == 2
    assert db_session.get(MaturityGateDb, added_id) is None
    assert db_session.query(MaturityLevelDb).filter_by(entity_type="AuthorityRelation").count() == 0


def _relation(db):
    rel = AuthorityResolutionManager().create_relation(db, AuthorityRelationCreate(
        name="Demo rule", object_id="dp-1", criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")]),
        caller_is_admin=True)
    db.flush()
    return rel


def test_runs_and_decisions_of_a_demo_relation_go_with_it(db_session):
    demo, users = _relation(db_session), _relation(db_session)
    failed = AuthorityDnaRunDb(id=_id(), relation_id=demo.id, status="failed")  # e.g. no ADM schema
    measured = AuthorityDnaRunDb(id=_id(), relation_id=demo.id, status="succeeded")
    kept_run = AuthorityDnaRunDb(id=_id(), relation_id=users.id, status="failed")
    db_session.add_all([failed, measured, kept_run])
    db_session.flush()
    db_session.add_all([
        AuthorityDecisionDb(id=_id(), relation_id=demo.id, source="mcp"),            # an MCP resolve
        AuthorityDecisionDb(id=_id(), relation_id=demo.id, source="evidence", dna_run_id=measured.id),
        AuthorityDecisionDb(id=_id(), relation_id=users.id, source="mcp"),
    ])
    db_session.flush()

    demo_id, users_id, kept_run_id = demo.id, users.id, kept_run.id
    deleted = _clear(db_session, [("authority_relations", "id", [demo_id])])

    assert deleted["authority_dna_runs"] == 2
    assert deleted["authority_decisions"] == 2
    assert deleted["authority_criteria"] == 1  # created with the relation, not in the pack here
    assert db_session.get(AuthorityRelationDb, demo_id) is None
    assert db_session.get(AuthorityDnaRunDb, kept_run_id) is not None
    assert db_session.query(AuthorityDecisionDb).filter_by(relation_id=users_id).count() == 1


def test_rule_spellings_of_the_same_gate():
    from src.repositories.maturity_repository import _asserted_field

    for rule in ("ASSERT obj.functions_covered = True",
                 "MATCH (ar:AuthorityRelation) ASSERT ar.functions_covered = true",
                 "MATCH (ar:AuthorityRelation) ASSERT ar.functions_covered == TRUE;",
                 "ASSERT x.functions_covered = true -- level four"):
        assert _asserted_field(rule) == "functions_covered", rule
    assert _asserted_field("ASSERT obj.functions_covered = False") is None
    assert _asserted_field(None) is None


def test_an_inactive_or_optional_gate_doesnt_count(db_session):
    levels, policy, gate = _demo_ladder(db_session)
    policy.is_active = False
    db_session.flush()

    maturity_repo.seed_authority_defaults(db_session)
    db_session.flush()

    added = db_session.query(CompliancePolicyDb).filter_by(slug=FUNCTIONS_SLUG).one()
    assert db_session.query(MaturityGateDb).filter_by(
        maturity_level_id=levels[3].id, compliance_policy_id=added.id).count() == 1


def test_a_later_ladder_still_gets_the_gate_when_the_old_seeds_policy_was_left(db_session):
    """After a clear, the policy the old seed added for a demo level is left; a new
    ladder seeded later reuses it for its level-four gate."""
    left = _policy(db_session, "ASSERT obj.functions_covered = True", slug=FUNCTIONS_SLUG)

    levels = maturity_repo.seed_authority_defaults(db_session)   # no AR levels: the full seed
    db_session.flush()

    level4 = next(lv for lv in levels if lv.level_order == 4)
    assert db_session.query(MaturityGateDb).filter_by(
        maturity_level_id=level4.id, compliance_policy_id=left.id).count() == 1
