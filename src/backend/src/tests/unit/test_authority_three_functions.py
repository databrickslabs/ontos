"""ARF 1.2.0 beta, author feedback A3: three functions before activation (#1294).

By default activation needs an affirmation of the current definition from each function
(business, technical, governance), on top of every required approver. The app setting
``authority_require_three_functions`` relaxes it to the approvals alone. Every resolve reports
``tri_functional``: whether each function has affirmed the current definition.

The approvers are the affirmations: each one's role_category is its function.
"""
import pytest

from src.common import authority_resolution_dna as authority_dna
from src.controller import authority_settings as asettings
from src.controller.authority_resolution_manager import (
    AuthorityResolutionManager,
    AuthorityStatusError,
)
from src.models.authority_resolution import (
    AffirmationInput,
    AuthorityRelationCreate,
    AuthorityRelationUpdate,
    CriterionInput,
    EvidenceSlice,
)

ALL = list(authority_dna.AFFIRMATION_FUNCTIONS)


def _ar(mgr, db, slug, approver_functions):
    """A complete, measured definition with one required approver per listed function."""
    affirmations = [AffirmationInput(role=f"{f} owner", principal=f"{f}@x.com", role_category=f)
                    for f in approver_functions]
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name=f"Functions {slug}", slug=slug, object_id="dp-1",
        justification_chain={"policy_id": "pol-1"},
        evidence_slice=EvidenceSlice(action_codes=["approve"]),
        criteria=[CriterionInput(name="Not blocked", rule="ASSERT TRUE")],
        affirmations=affirmations,
    ), current_user="author@x.com", caller_is_admin=True)
    db.commit()
    mgr.compute_dnaco(db, rel.id, rows=[{"actor_identity": "a"}])
    db.commit()
    return rel


def _affirm(mgr, db, rel, only=None):
    """Affirm the current definition: every approver, or only those whose function is in ``only``."""
    current = mgr.definition_hash(db, rel)
    for a in rel.affirmations:
        a.affirmed = only is None or a.role_category in only
        a.definition_hash = current
    db.commit()


def _activation_error(mgr, db, rel):
    with pytest.raises(AuthorityStatusError) as exc:
        mgr._check_activation(db, mgr.get_relation(db, rel.id))
    return exc.value


def test_the_default_requires_every_function(db_session):
    assert asettings.require_three_functions(db_session) is True
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "tf-default", ["business", "technical"])
    _affirm(mgr, db_session, rel)
    err = _activation_error(mgr, db_session, rel)
    assert err.params["reason"] == "functions_missing"
    assert err.params["missing_functions"] == ["governance"]


def test_activation_passes_once_each_function_has_affirmed(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "tf-complete", ALL)
    _affirm(mgr, db_session, rel)
    mgr._check_activation(db_session, mgr.get_relation(db_session, rel.id))  # does not raise


def test_an_affirmation_of_an_earlier_draft_does_not_count_as_a_function(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "tf-stale", ALL)
    _affirm(mgr, db_session, rel)
    # The definition moves on: the affirmations no longer count against the current hash.
    mgr.update_relation(db_session, rel.id, AuthorityRelationUpdate(
        criteria=[CriterionInput(name="Changed", rule="ASSERT TRUE")]))
    db_session.commit()
    assert mgr.affirmed_functions(db_session, rel.id) == []


def test_relaxing_the_setting_restores_the_approvals_only_gate(db_session):
    asettings.update(db_session, caller_is_admin=True, three_functions=False)
    assert asettings.require_three_functions(db_session) is False
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "tf-relaxed", ["business"])
    _affirm(mgr, db_session, rel)
    mgr._check_activation(db_session, mgr.get_relation(db_session, rel.id))  # approvals only: passes


def test_only_an_admin_can_relax_the_setting(db_session):
    with pytest.raises(asettings.AuthoritySettingPermissionError):
        asettings.update(db_session, caller_is_admin=False, three_functions=False)
    assert asettings.require_three_functions(db_session) is True


def test_the_missing_functions_are_named_in_the_coded_error(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "tf-named", ["business"])
    _affirm(mgr, db_session, rel)
    err = _activation_error(mgr, db_session, rel)
    assert err.params["reason"] == "functions_missing"
    assert err.params["missing_functions"] == ["technical", "governance"]
    assert "technical, governance" in str(err)


def test_a_resolve_reports_whether_every_function_has_affirmed(db_session):
    mgr = AuthorityResolutionManager()
    rel = _ar(mgr, db_session, "tf-resolve", ALL)
    _affirm(mgr, db_session, rel, only=["business", "technical"])
    partial = mgr.resolve(db_session, rel.slug, {"value": 1}, record=False, require_active=False)
    assert partial["tri_functional"] is False
    _affirm(mgr, db_session, rel)
    full = mgr.resolve(db_session, rel.slug, {"value": 1}, record=False, require_active=False)
    assert full["tri_functional"] is True
