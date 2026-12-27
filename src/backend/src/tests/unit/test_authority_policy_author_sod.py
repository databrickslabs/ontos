"""Separation of duties on affirming a relation that cites a policy you wrote (#1294, option b).

The author of the Authority Policy a relation cites can't affirm that relation. A workspace
admin, or an Ontos Admin held directly, may break the rule on the record (the waiver is on
the AR timeline). A team or applied-role override never waives it (ported from #1776).
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.controller.authority_policy_manager import AuthorityPolicyManager
from src.controller.authority_resolution_manager import (
    AuthorityPermissionError,
    AuthorityPolicyAuthorError,
    AuthorityResolutionManager,
)
from src.db_models.comments import CommentDb
from src.models.authority_policy import AuthorityPolicyCreate, PolicyClause
from src.models.authority_resolution import AffirmationInput, AuthorityRelationCreate
from src.routes import authority_resolution_routes as routes

POLICY_AUTHOR = "policy.author@example.com"
AR_AUTHOR = "relation.author@example.com"
APPROVER = "approver@example.com"
OTHER_APPROVER = "other.approver@example.com"


def _user(email, groups=()):
    return SimpleNamespace(email=email, username=email, user=email, groups=list(groups))


def _policy(pm, db, key="POL-SOD"):
    policy = pm.create_policy(db, AuthorityPolicyCreate(
        policy_key=key, title=f"{key} policy", summary="Board-approved.",
        clauses=[PolicyClause(ref="§7.1", title="Award", text="The CPO may award.")],
    ), current_user=POLICY_AUTHOR)
    db.commit()
    return policy


def _relation_citing(mgr, db, policy_id, approvers):
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name="Citing AR", slug=f"citing-{policy_id[:8]}",
        affirmations=[AffirmationInput(role="Approver", principal=p) for p in approvers],
        authority_policy_id=policy_id, policy_clause_refs=["§7.1"],
    ), current_user=AR_AUTHOR)
    db.commit()
    return rel


def _approver_id(mgr, db, rel, principal):
    return next(a["id"] for a in mgr.to_read_dict(db, rel)["affirmations"] if a["principal"] == principal)


def _timeline(db, relation_id):
    return [row.comment for row in db.query(CommentDb).filter(
        CommentDb.entity_type == "authority_relation", CommentDb.entity_id == relation_id).all()]


def test_the_policy_author_cannot_affirm_a_relation_citing_their_policy(db_session):
    mgr, pm = AuthorityResolutionManager(), AuthorityPolicyManager()
    policy = _policy(pm, db_session)
    rel = _relation_citing(mgr, db_session, policy.id, [POLICY_AUTHOR])

    with pytest.raises(AuthorityPolicyAuthorError) as exc:
        mgr.affirm(db_session, _approver_id(mgr, db_session, rel, POLICY_AUTHOR), affirmed_by=POLICY_AUTHOR,
                   user=_user(POLICY_AUTHOR))

    assert exc.value.code == "authority_policy_author_sod"
    assert exc.value.http_status == 403
    assert isinstance(exc.value, AuthorityPermissionError)
    db_session.refresh(rel)
    assert all(not a.affirmed for a in rel.affirmations)


def test_the_policy_author_check_ignores_case(db_session):
    mgr, pm = AuthorityResolutionManager(), AuthorityPolicyManager()
    policy = _policy(pm, db_session, key="POL-CASE")
    rel = _relation_citing(mgr, db_session, policy.id, [POLICY_AUTHOR])
    with pytest.raises(AuthorityPolicyAuthorError):
        mgr.affirm(db_session, _approver_id(mgr, db_session, rel, POLICY_AUTHOR),
                   affirmed_by="Policy.Author@Example.com", user=_user("Policy.Author@Example.com"))


def test_the_policy_author_is_recognised_by_username_when_it_isnt_their_email(db_session):
    """The policy's created_by can be the username (``localdev``) while the email differs."""
    mgr, pm = AuthorityResolutionManager(), AuthorityPolicyManager()
    policy = pm.create_policy(db_session, AuthorityPolicyCreate(
        policy_key="POL-USERNAME", title="Username policy", summary="Board-approved.",
        clauses=[PolicyClause(ref="§7.1", title="Award", text="The CPO may award.")],
    ), current_user="localdev")
    db_session.commit()
    rel = _relation_citing(mgr, db_session, policy.id, ["localdev@example.com"])
    user = SimpleNamespace(email="localdev@example.com", username="localdev", user="localdev", groups=[])
    with pytest.raises(AuthorityPolicyAuthorError):
        mgr.affirm(db_session, _approver_id(mgr, db_session, rel, "localdev@example.com"),
                   affirmed_by="localdev", user=user)


def test_a_different_user_may_affirm_a_relation_citing_someone_elses_policy(db_session):
    mgr, pm = AuthorityResolutionManager(), AuthorityPolicyManager()
    policy = _policy(pm, db_session, key="POL-OTHER")
    rel = _relation_citing(mgr, db_session, policy.id, [OTHER_APPROVER])

    aff = mgr.affirm(db_session, _approver_id(mgr, db_session, rel, OTHER_APPROVER), affirmed_by=OTHER_APPROVER,
                     user=_user(OTHER_APPROVER))

    assert aff.affirmed is True


def test_a_direct_ontos_admin_waives_the_rule_and_the_waiver_is_on_the_timeline(db_session):
    mgr, pm = AuthorityResolutionManager(), AuthorityPolicyManager()
    policy = _policy(pm, db_session, key="POL-WAIVE")
    rel = _relation_citing(mgr, db_session, policy.id, [POLICY_AUTHOR])

    aff = mgr.affirm(db_session, _approver_id(mgr, db_session, rel, POLICY_AUTHOR),
                     affirmed_by=POLICY_AUTHOR, user=_user(POLICY_AUTHOR), sod_waiver=True)

    assert aff.affirmed is True
    entries = _timeline(db_session, rel.id)
    assert any("Separation of duties waived" in text and POLICY_AUTHOR in text and "break-glass" in text
               for text in entries)


def test_a_team_override_admin_cannot_waive_the_rule(db_session, monkeypatch):
    """A team or applied-role override makes the caller Admin on the feature, never a waiver."""
    mgr, pm = AuthorityResolutionManager(), AuthorityPolicyManager()
    policy = _policy(pm, db_session, key="POL-TEAM")
    rel = _relation_citing(mgr, db_session, policy.id, [POLICY_AUTHOR])
    manager = MagicMock()
    manager.is_user_ontos_admin.return_value = False
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(authorization_manager=manager)))
    monkeypatch.setattr("src.common.authorization.is_user_admin", lambda groups, settings, user_email=None: False)

    waiver = routes.is_sod_waiver(request, _user(POLICY_AUTHOR, groups=["team-with-override"]))
    assert waiver is False
    with pytest.raises(AuthorityPolicyAuthorError):
        mgr.affirm(db_session, _approver_id(mgr, db_session, rel, POLICY_AUTHOR), affirmed_by=POLICY_AUTHOR,
                   user=_user(POLICY_AUTHOR), sod_waiver=waiver)


def test_a_workspace_admin_waiver_is_recognised_by_the_route_helper(monkeypatch):
    manager = MagicMock()
    manager.is_user_ontos_admin.return_value = False
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(authorization_manager=manager)))
    monkeypatch.setattr("src.common.authorization.is_user_admin", lambda groups, settings, user_email=None: "admins" in groups)

    assert routes.is_sod_waiver(request, _user(POLICY_AUTHOR, groups=["admins"])) is True
    assert routes.is_sod_waiver(request, _user(POLICY_AUTHOR, groups=["data-stewards"])) is False


def test_a_direct_ontos_admin_passes_the_route_helper(monkeypatch):
    manager = MagicMock()
    manager.is_user_ontos_admin.return_value = True
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(authorization_manager=manager)))
    monkeypatch.setattr("src.common.authorization.is_user_admin", lambda groups, settings, user_email=None: False)

    assert routes.is_sod_waiver(request, _user(POLICY_AUTHOR, groups=["ontos-admins"])) is True
    manager.is_user_ontos_admin.assert_called_once_with(["ontos-admins"], POLICY_AUTHOR, POLICY_AUTHOR)
