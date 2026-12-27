"""Level four is gated on functions, the approval gate stays about approvals (ARF 1.2.0, review
findings 2, 3 and 8). ``fully_affirmed`` is the approval gate (the L2 policy reads it);
``functions_covered`` is level four's own input. The L4 gate is installed on fresh and on
existing installs, and the approval state costs one affirmation read.
"""
from src.common.authority_resolution_dna import AFFIRMATION_FUNCTIONS
from src.controller import entity_dict_builder
from src.controller.authority_resolution_manager import AuthorityResolutionManager
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.maturity import MaturityGateDb
from src.models.authority_resolution import AffirmationInput, AuthorityRelationCreate, CriterionInput
from src.repositories.maturity_repository import maturity_repo


def _ar(db, functions):
    mgr = AuthorityResolutionManager()
    affirmations = [AffirmationInput(role=f"{f} owner", principal=f"{f}@x.com", role_category=f)
                    for f in functions]
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name="Gate", object_id="dp-1", criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")],
        affirmations=affirmations), caller_is_admin=True)
    db.commit()
    return mgr, rel


def _affirm_all(db, mgr, rel, *, skip=()):
    current = mgr.definition_hash(db, rel)
    for a in rel.affirmations:
        a.affirmed = a.role_category not in skip
        a.definition_hash = current
    db.commit()


def test_fully_affirmed_is_about_approvals_and_functions_are_their_own_input(db_session):
    mgr, rel = _ar(db_session, ["business", "technical"])
    _affirm_all(db_session, mgr, rel)
    entity = entity_dict_builder.build_authority_relation_dict(db_session, rel.id)
    assert entity["fully_affirmed"] is True          # every required approver affirmed
    assert entity["functions_covered"] is False      # no governance affirmer
    assert entity["affirmation_functions"] == ["business", "technical"]


def test_level_four_input_is_true_only_with_every_function(db_session):
    mgr, rel = _ar(db_session, list(AFFIRMATION_FUNCTIONS))
    _affirm_all(db_session, mgr, rel, skip=("governance",))
    partial = entity_dict_builder.build_authority_relation_dict(db_session, rel.id)
    assert partial["fully_affirmed"] is False and partial["functions_covered"] is False
    _affirm_all(db_session, mgr, rel)
    full = entity_dict_builder.build_authority_relation_dict(db_session, rel.id)
    assert full["functions_covered"] is True and full["fully_affirmed"] is True


def test_the_approval_state_reads_the_affirmations_once(db_session, monkeypatch):
    mgr, rel = _ar(db_session, list(AFFIRMATION_FUNCTIONS))
    _affirm_all(db_session, mgr, rel)
    reads = []
    original = AuthorityResolutionManager._approvers

    def counting(db, relation_id, prefetch=None):
        reads.append(relation_id)
        return original(db, relation_id, prefetch=prefetch)

    monkeypatch.setattr(AuthorityResolutionManager, "_approvers", staticmethod(counting))
    entity_dict_builder.build_authority_relation_dict(db_session, rel.id)
    assert len(reads) == 1


def test_the_level_four_gate_is_installed_once_on_a_fresh_install(db_session):
    maturity_repo.seed_authority_defaults(db_session)
    db_session.commit()
    policies = db_session.query(CompliancePolicyDb).filter(
        CompliancePolicyDb.slug == "ar-maturity-4-affirmed-by-each-function").all()
    assert len(policies) == 1 and policies[0].rule == "ASSERT obj.functions_covered = True"
    gate_count = db_session.query(MaturityGateDb).filter(
        MaturityGateDb.compliance_policy_id == policies[0].id).count()
    assert gate_count == 1


def test_an_existing_install_gets_the_level_four_gate_on_startup(db_session):
    maturity_repo.seed_authority_defaults(db_session)
    db_session.commit()
    policy = db_session.query(CompliancePolicyDb).filter(
        CompliancePolicyDb.slug == "ar-maturity-4-affirmed-by-each-function").one()
    db_session.query(MaturityGateDb).filter(MaturityGateDb.compliance_policy_id == policy.id).delete()
    db_session.delete(policy)
    db_session.commit()

    maturity_repo.seed_authority_defaults(db_session)   # the startup call, levels already exist
    db_session.commit()
    restored = db_session.query(CompliancePolicyDb).filter(
        CompliancePolicyDb.slug == "ar-maturity-4-affirmed-by-each-function").all()
    assert len(restored) == 1
    assert db_session.query(MaturityGateDb).filter(MaturityGateDb.compliance_policy_id == restored[0].id).count() == 1
    # Running it again adds nothing.
    maturity_repo.seed_authority_defaults(db_session)
    db_session.commit()
    assert db_session.query(CompliancePolicyDb).filter(
        CompliancePolicyDb.slug == "ar-maturity-4-affirmed-by-each-function").count() == 1


def test_the_demo_links_the_functions_gate_to_level_four():
    from pathlib import Path
    demo = (Path(__file__).resolve().parents[2] / "data" / "demo_data_arf.sql").read_text()
    assert "ASSERT ar.functions_covered = true" in demo
    assert "'0fe00006-0005-4000-8000-000000000006', '0ff00004-0005-4000-8000-000000000004'" in demo


def test_demo_seed_ladder_matches_the_four_code_levels():
    """The ARF demo seed (demo_data_arf.sql) seeds the same four AR levels the code seeds."""
    import re
    from pathlib import Path
    seed = (Path(__file__).resolve().parents[2] / "data" / "demo_data_arf.sql").read_text()
    rows = re.findall(r"\('0ff\w+-[^']+',\s*(\d+),\s*'([^']+)',\s*'[^']*',\s*'AuthorityRelation'", seed)
    assert [(int(order), name) for order, name in rows] == [
        (1, "Documented"), (2, "Object-Resolved"), (3, "DNA-Measured"), (4, "N-Functionally-Affirmed"),
    ]
