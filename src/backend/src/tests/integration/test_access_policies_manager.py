"""DB-backed tests for AccessPoliciesManager: lifecycle, versioning, references, evaluation."""
import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from src.common.features import FeatureAccessLevel
from src.db_models.tags import TagDb
from src.models.users import UserInfo
from src.controller.access_policies_manager import (
    KIND_ASSET_COLLECTION,
    KIND_AUDIENCE,
    KIND_POLICY,
    AccessPoliciesManager,
    AccessPolicyError,
    PrincipalAttributeSource,
)
from src.models.access_policies import (
    AccessPolicyCreate,
    AccessPolicyUpdate,
    CheckAccessRequest,
    CollectionCreate,
    CollectionUpdate,
    PolicyImportRequest,
)
from src.controller.access_policy_releases_manager import PolicyReleaseManager
from src.repositories.tags_repository import tag_namespace_repo
from src.tools import caller as tool_caller
from src.tools.access_policies import CheckAccessTool, GetAccessPolicyTool, ListAccessPoliciesTool
from src.tools.base import ToolCaller, ToolContext
from src.tools.caller import resolve_tool_caller

USER = "steward@example.com"
APPROVER = "approver@example.com"


class StaticRoles(PrincipalAttributeSource):
    name = "static"

    def __init__(self, roles):
        self.roles = roles

    def attributes(self, db, principal):
        return {"ontos:businessRole": self.roles.get(principal, [])}


@pytest.fixture
def mgr():
    return AccessPoliciesManager(attribute_sources=[StaticRoles({"ana@example.com": ["Analyst"]})])


def _activate(mgr, db, kind, row):
    row = mgr.change_status(db, kind, row.id, "under_review", USER)
    row = mgr.change_status(db, kind, row.id, "approved", APPROVER)
    return mgr.change_status(db, kind, row.id, "active", APPROVER)  # the author can't activate (#1776 rule)


def _approve(mgr, db, kind, row):
    mgr.change_status(db, kind, row.id, "under_review", USER)
    return mgr.change_status(db, kind, row.id, "approved", APPROVER)


def _timeline(mgr, db, entity_id):
    from src.controller.comments_manager import CommentsManager
    entity_type = mgr.spec(KIND_POLICY).entity_type
    return CommentsManager().list_comments(db, entity_type=entity_type, entity_id=entity_id).comments


def _audience(mgr, db, **kw):
    data = {"name": "Analysts", "members": [], "refinement": [
        {"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Analyst"}]}
    data.update(kw)
    return mgr.create(db, KIND_AUDIENCE, CollectionCreate(**data), USER)


def _policy(mgr, db, rules, **kw):
    return mgr.create(db, KIND_POLICY, AccessPolicyCreate(name=kw.pop("name", "Sales read"), rules=rules, **kw), USER)


def test_create_assigns_family_uid_and_defaults(mgr, db_session: Session):
    p = _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "read"}]})
    assert p.status == "draft" and p.version == "1.0.0"
    assert p.uid == f"urn:ontos:policy:{p.version_family_id}"
    assert p.conflict == "prohibit"  # Ontos-authored default (spec default would be invalid)
    d = mgr.to_read_dict(db_session, KIND_POLICY, p)
    assert d["rule_counts"]["permission"] == 1 and d["allowed_transitions"] == ["under_review"]


def test_status_transitions_and_edit_lock(mgr, db_session: Session):
    p = _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "read"}]})
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, p.id, "active", APPROVER)
    assert e.value.status_code == 409
    p = _activate(mgr, db_session, KIND_POLICY, p)
    assert p.status == "active"
    with pytest.raises(AccessPolicyError):
        mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(rules={}), USER)
    # Metadata edits remain possible.
    p = mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(description="clarified"), USER)
    assert p.description == "clarified"
    with pytest.raises(AccessPolicyError):
        mgr.delete(db_session, KIND_POLICY, p.id, USER)


def test_activation_requires_valid_body_and_active_references(mgr, db_session: Session):
    aud = _audience(mgr, db_session)
    p = _policy(mgr, db_session, {"permission": [{"target": "uc:main.sales", "action": "read", "assignee": aud.uid}]})
    _approve(mgr, db_session, KIND_POLICY, p)
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, p.id, "active", APPROVER)
    assert "has no active version" in str(e.value)
    _activate(mgr, db_session, KIND_AUDIENCE, aud)
    assert mgr.change_status(db_session, KIND_POLICY, p.id, "active", APPROVER).status == "active"

    bad = _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:x", "action": "teleport"}]}, name="Bad")
    _approve(mgr, db_session, KIND_POLICY, bad)
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, bad.id, "active", APPROVER)
    assert "Unknown action" in str(e.value)


def test_new_version_and_single_active_per_family(mgr, db_session: Session):
    p1 = _activate(mgr, db_session, KIND_POLICY,
                   _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "read"}]}))
    p2 = mgr.create_new_version(db_session, KIND_POLICY, p1.id, "1.1.0", "add modify", USER)
    assert p2.uid == p1.uid and p2.parent_id == p1.id and p2.status == "draft"
    with pytest.raises(AccessPolicyError):
        mgr.create_new_version(db_session, KIND_POLICY, p1.id, "1.1.0", None, USER)
    mgr.update(db_session, KIND_POLICY, p2.id, AccessPolicyUpdate(
        rules={"permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": ["read", "modify"]}]}), USER)
    _activate(mgr, db_session, KIND_POLICY, p2)
    db_session.refresh(p1)
    assert p1.status == "deprecated"
    listed = mgr.list(db_session, KIND_POLICY)
    assert [r.id for r in listed] == [p2.id] and listed[0]._version_count == 2


def test_check_access_with_dynamic_audience_and_business_roles(mgr, db_session: Session):
    aud = _activate(mgr, db_session, KIND_AUDIENCE, _audience(mgr, db_session))
    col = _activate(mgr, db_session, KIND_ASSET_COLLECTION, mgr.create(db_session, KIND_ASSET_COLLECTION, CollectionCreate(
        name="Restricted", members=["uc:main"],
        refinement=[{"leftOperand": "ontos:classification", "operator": "eq", "rightOperand": "restricted"}]), USER))
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, {
        "permission": [{"target": "uc:main.sales", "action": "read", "assignee": aud.uid}],
        "prohibition": [{"target": col.uid, "action": "use", "assignee": aud.uid}],
    }))
    ok = mgr.check_access(db_session, CheckAccessRequest(principal="ana@example.com", action="read", asset="uc:main.sales.orders",
                                                         asset_attributes={"ontos:classification": "public"}))
    assert ok["verdict"] == "allow" and ok["resolved_principal_attributes"] == {"ontos:businessRole": ["Analyst"]}
    unclassified = mgr.check_access(db_session, CheckAccessRequest(principal="ana@example.com", action="read", asset="uc:main.sales.orders"))
    assert unclassified["verdict"] == "deny" and unclassified["missing_operands"] == ["ontos:classification"]
    # A role-less user is inside the refined audience, so its prohibition applies (rule 7); the grant still doesn't.
    other = mgr.check_access(db_session, CheckAccessRequest(principal="bob@example.com", action="read", asset="uc:main.sales.orders"))
    assert other["verdict"] == "deny" and "ontos:businessRole" in other["missing_operands"]
    restricted = mgr.check_access(db_session, CheckAccessRequest(
        principal="ana@example.com", action="read", asset="uc:main.sales.orders",
        asset_attributes={"ontos:classification": "restricted"}))
    assert restricted["verdict"] == "deny"


def test_what_if_evaluates_drafts(mgr, db_session: Session):
    p = _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:main", "action": "use"}]})
    req = dict(principal="x@example.com", action="modify", asset="uc:main.a.b")
    assert mgr.check_access(db_session, CheckAccessRequest(**req))["verdict"] == "not_applicable"
    assert mgr.check_access(db_session, CheckAccessRequest(**req, policy_ids=[p.id]))["verdict"] == "allow"


def test_referenced_audience_cannot_be_deleted_or_retired(mgr, db_session: Session):
    aud = _audience(mgr, db_session)
    _policy(mgr, db_session, {"permission": [{"target": "uc:main", "action": "read", "assignee": aud.uid}]})
    with pytest.raises(AccessPolicyError) as e:
        mgr.delete(db_session, KIND_AUDIENCE, aud.id, USER)
    assert "Still referenced" in str(e.value)
    used = mgr.to_read_dict(db_session, KIND_AUDIENCE, aud)["used_by"]
    assert len(used) == 1


@pytest.mark.parametrize("kind", [KIND_POLICY, KIND_AUDIENCE, KIND_ASSET_COLLECTION])
def test_delete_cleans_the_entitys_comments_and_subscriptions(mgr, db_session: Session, kind):
    """#1988: a delete runs the shared entity cleanup, so the entity's comments (timeline too) and subscriptions
    go with it, as for the other kinds. The shared note library is untouched (no rows of ours in it)."""
    from src.controller.access_policies_manager import AccessPoliciesManager as M
    from src.db_models.comments import CommentDb
    from src.db_models.entity_subscriptions import EntitySubscriptionDb
    if kind == KIND_POLICY:
        row = _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]})
    elif kind == KIND_AUDIENCE:
        row = _audience(mgr, db_session)
    else:
        row = mgr.create(db_session, KIND_ASSET_COLLECTION,
                         CollectionCreate(name="Orders", members=["uc:main.sales.orders"]), USER)
    entity_type = M.spec(kind).entity_type
    db_session.add(CommentDb(entity_type=entity_type, entity_id=row.id, comment="hello", created_by=USER))
    db_session.add(EntitySubscriptionDb(entity_type=entity_type, entity_id=row.id, subscriber_email=APPROVER))
    db_session.flush()

    mgr.delete(db_session, kind, row.id, USER)

    assert db_session.query(CommentDb).filter(CommentDb.entity_type == entity_type,
                                              CommentDb.entity_id == row.id).count() == 0
    assert db_session.query(EntitySubscriptionDb).filter(EntitySubscriptionDb.entity_type == entity_type,
                                                         EntitySubscriptionDb.entity_id == row.id).count() == 0


def test_draft_policy_and_unreferenced_audience_delete(mgr, db_session: Session):
    # The shared delete cleanup (#1988) runs for the other kinds; access policies still delete cleanly.
    p = _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]})
    aud = _audience(mgr, db_session)
    mgr.delete(db_session, KIND_POLICY, p.id, USER)
    mgr.delete(db_session, KIND_AUDIENCE, aud.id, USER)
    assert mgr.get(db_session, KIND_POLICY, p.id) is None
    assert mgr.get(db_session, KIND_AUDIENCE, aud.id) is None


def test_jsonld_export_import_round_trip(mgr, db_session: Session):
    p = _policy(mgr, db_session, {"permission": [{"assignee": "everyone",
        "target": "uc:main.sales", "action": "read",
        "constraint": [{"leftOperand": "purpose", "operator": "eq", "rightOperand": "analytics"}]}]})
    doc = mgr.to_jsonld(db_session, p)
    assert doc["@type"] == "Set" and doc["uid"] == p.uid and doc["conflict"] == "prohibit"
    imported = mgr.import_jsonld(db_session, PolicyImportRequest(document=doc), USER)
    assert imported.body == p.body and imported.name == p.name and imported.uid != p.uid
    with pytest.raises(AccessPolicyError):
        mgr.import_jsonld(db_session, PolicyImportRequest(document={**doc, "profile": "http://other/profile"}), USER)


# ------------------------------------------------------------ review findings

def test_author_cannot_approve_own_version_but_admin_can(mgr, db_session: Session):
    p = _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]})
    mgr.change_status(db_session, KIND_POLICY, p.id, "under_review", USER)
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, p.id, "approved", USER)
    assert e.value.status_code == 403
    row = mgr.change_status(db_session, KIND_POLICY, p.id, "approved", USER, may_waive_sod=True)
    assert row.status == "approved"


def test_author_cannot_activate_own_version_but_a_waiver_is_logged(mgr, db_session: Session):
    p = _approve(mgr, db_session, KIND_POLICY, _policy(mgr, db_session,
        {"permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]}))
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, p.id, "active", USER)
    assert e.value.status_code == 403
    row = mgr.change_status(db_session, KIND_POLICY, p.id, "active", USER, may_waive_sod=True)
    assert row.status == "active"
    texts = [c.comment for c in _timeline(mgr, db_session, p.id)]
    assert any(t.startswith("Separation of duties waived: active by") for t in texts)


def test_approver_not_the_author_activates_without_a_waiver(mgr, db_session: Session):
    p = _approve(mgr, db_session, KIND_POLICY, _policy(mgr, db_session,
        {"permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]}))
    row = mgr.change_status(db_session, KIND_POLICY, p.id, "active", APPROVER)
    assert row.status == "active"
    assert not any("waived" in c.comment for c in _timeline(mgr, db_session, p.id))


def test_content_only_editable_in_draft(mgr, db_session: Session):
    p = _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]})
    mgr.change_status(db_session, KIND_POLICY, p.id, "under_review", USER)
    with pytest.raises(AccessPolicyError):
        mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(rules={}), USER)
    p = _activate(mgr, db_session, KIND_POLICY, mgr.change_status(db_session, KIND_POLICY, p.id, "draft", USER))
    mgr.change_status(db_session, KIND_POLICY, p.id, "needs_review", USER)
    with pytest.raises(AccessPolicyError):
        mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(rules={}), USER)


def test_referenced_audience_cannot_be_deprecated(mgr, db_session: Session):
    aud = _activate(mgr, db_session, KIND_AUDIENCE, _audience(mgr, db_session))
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, {
        "prohibition": [{"target": "uc:hr", "action": "read", "assignee": aud.uid}]}))
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_AUDIENCE, aud.id, "deprecated", USER)
    assert "Still used by active policies" in str(e.value)


def test_personal_drafts_hidden_from_other_users(mgr, db_session: Session):
    p = mgr.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Mine", personal_draft=True, rules={"permission": [{"assignee": "everyone", "target": "uc:main", "action": "use"}]}), USER)
    assert mgr.require_visible(db_session, KIND_POLICY, p.id, USER, False).id == p.id
    with pytest.raises(AccessPolicyError) as e:
        mgr.require_visible(db_session, KIND_POLICY, p.id, "other@example.com", False)
    assert e.value.status_code == 404
    req = CheckAccessRequest(principal="x@example.com", action="read", asset="uc:main.a", policy_ids=[p.id])
    assert mgr.check_access(db_session, req, viewer="other@example.com", is_admin=False)["evaluated_policies"] == []


def test_stored_logical_constraints_and_refinements_survive_resave(mgr, db_session: Session):
    doc = {"@type": "Set", "uid": "http://example.com/p:1", "conflict": "prohibit", "permission": [{
        "target": "uc:main", "assignee": "group:analysts",
        "action": [{"rdf:value": {"@id": "odrl:read"}, "refinement": [
            {"leftOperand": "purpose", "operator": "eq", "rightOperand": "analytics"}]}],
        "constraint": [{"or": {"@list": [
            {"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"},
            {"leftOperand": "spatial", "operator": "eq", "rightOperand": "UK"}]}}]}]}
    p = mgr.import_jsonld(db_session, PolicyImportRequest(document=doc), USER)
    rule = p.body["permission"][0]
    assert rule["constraint"][0]["logical"] == "or" and len(rule["constraint"][0]["constraints"]) == 2
    assert rule["action_refinement"][0]["leftOperand"] == "purpose"
    p = mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(rules=p.body), USER)  # JSON-tab round trip
    assert p.body["permission"][0] == rule


def test_the_author_cannot_activate_or_approve_their_own_version_unless_waived(mgr, db_session: Session):
    """#1776 rule on policy activation: the author or submitter can't approve or activate. A waiver (workspace
    admin or direct Ontos Admin, decided by the route) lets them, and the waiver is on the timeline."""
    from src.db_models.comments import CommentDb
    p = _policy(mgr, db_session, {"permission": [{"target": "uc:main.sales", "action": "read", "assignee": "everyone"}]})
    mgr.change_status(db_session, KIND_POLICY, p.id, "under_review", USER)
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, p.id, "approved", USER)
    assert e.value.status_code == 403 and e.value.code == "separation_of_duties"
    mgr.change_status(db_session, KIND_POLICY, p.id, "approved", APPROVER)
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, p.id, "active", USER)
    assert e.value.status_code == 403 and e.value.code == "separation_of_duties"
    assert mgr.change_status(db_session, KIND_POLICY, p.id, "active", USER, may_waive_sod=True).status == "active"
    timeline = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == p.id).all()]
    assert any("Separation of duties waived" in (c or "") and "active" in (c or "") for c in timeline), timeline


def test_activation_refuses_an_inherited_parent_that_is_not_active(mgr, db_session: Session):
    """#1084 review: a parent that exists but isn't active is never applied, so activation refuses it."""
    parent = _policy(mgr, db_session, {"permission": [{"target": "uc:main.sales", "action": "read"}]}, name="Parent")
    child = _policy(mgr, db_session, {"permission": [{"target": "uc:main.sales.orders", "action": "read"}]},
                    name="Child", inherit_from=[parent.uid])
    mgr.change_status(db_session, KIND_POLICY, child.id, "under_review", USER)
    mgr.change_status(db_session, KIND_POLICY, child.id, "approved", APPROVER)
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, child.id, "active", APPROVER)
    assert e.value.status_code == 409 and "parent_not_active" in [p.code for p in e.value.details]


def test_a_new_version_keeps_the_recorded_fulfilments_and_an_editor_cannot_approve_their_edit(mgr, db_session: Session):
    """Isaac review: a new version must not lose recorded duty fulfilments (its duties would gate again), and an
    approver who edited the version isn't a separate, clean approver."""
    p = _policy(mgr, db_session, {"permission": [{"target": "uc:main.sales", "action": "read"}]})
    p.fulfilled_duties = [{"action": "ontos:recertify", "fulfilled_by": APPROVER, "fulfilled_at": "2026-01-01T00:00:00Z"}]
    db_session.flush()
    newer = mgr.create_new_version(db_session, KIND_POLICY, p.id, "2.0.0", None, USER)
    assert [d["action"] for d in newer.fulfilled_duties or []] == ["ontos:recertify"]
    mgr.change_status(db_session, KIND_POLICY, p.id, "under_review", USER)
    p = mgr.require(db_session, KIND_POLICY, p.id)
    p.content_updated_by = APPROVER  # the approver edited the draft's content
    db_session.flush()
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, p.id, "approved", APPROVER)
    assert e.value.status_code == 403 and e.value.code == "separation_of_duties"


@pytest.mark.parametrize("edit", ["description", "name", "tags"])
def test_a_metadata_edit_does_not_make_the_approver_an_author(mgr, db_session: Session, sensitivity_tag, edit):
    """#1904 review: tagging, renaming or describing a submitted version isn't a content edit, so the steward
    who did it can still approve it (separation of duties counts content editors only)."""
    p = _policy(mgr, db_session, {"permission": [{"target": "uc:main.sales", "action": "read"}]})
    mgr.change_status(db_session, KIND_POLICY, p.id, "under_review", USER)
    fqn = f"{sensitivity_tag.namespace.name}/{sensitivity_tag.name}"
    change = {"description": "Who may read sales", "name": "Sales read (EU)", "tags": [fqn]}[edit]
    mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(**{edit: change}), APPROVER)
    assert mgr.require(db_session, KIND_POLICY, p.id).content_updated_by is None
    assert mgr.change_status(db_session, KIND_POLICY, p.id, "approved", APPROVER).status == "approved"


def test_a_content_edit_makes_the_editor_an_author_and_resending_the_same_rules_does_not(mgr, db_session: Session):
    """The content editor is whoever changed the terms; a save that sends the rules back unchanged (the
    editor's form does) changes nothing and records no one."""
    rules = {"permission": [{"target": "uc:main.sales", "action": "read"}]}
    p = _policy(mgr, db_session, rules)
    mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(rules=p.body, description="Same rules"), APPROVER)
    assert mgr.require(db_session, KIND_POLICY, p.id).content_updated_by is None
    mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(
        rules={"permission": [{"target": "uc:main.sales", "action": "modify"}]}), APPROVER)
    assert mgr.require(db_session, KIND_POLICY, p.id).content_updated_by == APPROVER
    mgr.change_status(db_session, KIND_POLICY, p.id, "under_review", USER)
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_POLICY, p.id, "approved", APPROVER)
    assert e.value.code == "separation_of_duties"


def test_a_collection_member_edit_records_the_content_editor_and_a_rename_does_not(mgr, db_session: Session):
    row = mgr.create(db_session, KIND_ASSET_COLLECTION, CollectionCreate(name="Sales", members=["uc:main.sales"]), USER)
    mgr.update(db_session, KIND_ASSET_COLLECTION, row.id, CollectionUpdate(name="Sales EU"), APPROVER)
    assert mgr.require(db_session, KIND_ASSET_COLLECTION, row.id).content_updated_by is None
    mgr.update(db_session, KIND_ASSET_COLLECTION, row.id, CollectionUpdate(members=["uc:main.sales", "uc:main.hr"]),
               APPROVER)
    assert mgr.require(db_session, KIND_ASSET_COLLECTION, row.id).content_updated_by == APPROVER


def test_separation_of_duties_is_one_rule_for_versions_and_releases():
    """#1776: the shared helper policy versions and releases both call."""
    from src.controller.access_policies_manager import separation_of_duties

    kw = dict(message="no", code="separation_of_duties")
    assert separation_of_duties("bob@x.com", ("Ana@X.com", None), may_waive=False, **kw) is False  # not an author
    assert separation_of_duties(" ANA@x.com ", ("ana@x.com",), may_waive=True, **kw) is True  # waived, on the record
    with pytest.raises(AccessPolicyError) as e:
        separation_of_duties("ana@x.com", ("", "ana@x.com"), may_waive=False, **kw)
    assert e.value.status_code == 403 and e.value.code == "separation_of_duties"
    assert separation_of_duties(None, ("ana@x.com",), may_waive=False, **kw) is False  # releases: no user, no check
    with pytest.raises(AccessPolicyError):
        separation_of_duties("", ("ana@x.com",), may_waive=True, no_user_message="sign in", **kw)


def test_deleting_a_draft_removes_its_notes_and_links(mgr, db_session: Session):
    """The Access Policies pages show the metadata panel (access-policies feature): a deleted version's notes
    and links go with it, another version's stay (#1431)."""
    from src.db_models.metadata import LinkMetadataDb, RichTextMetadataDb

    keep = _policy(mgr, db_session, {"permission": [{"target": "uc:main", "action": "read"}]})
    gone = _policy(mgr, db_session, {"permission": [{"target": "uc:main.x", "action": "read"}]})
    for row in (keep, gone):
        db_session.add(RichTextMetadataDb(entity_id=row.id, entity_type="access_policy", title="Note", content_markdown="n"))
        db_session.add(LinkMetadataDb(entity_id=row.id, entity_type="access_policy", title="Wiki", url="https://example.com"))
    db_session.flush()
    mgr.delete(db_session, KIND_POLICY, gone.id, USER)
    db_session.flush()
    for model in (RichTextMetadataDb, LinkMetadataDb):
        assert [r.entity_id for r in db_session.query(model).filter(model.entity_type == "access_policy").all()] == [keep.id]

def test_metadata_only_edit_does_not_rebuild_the_term_index(mgr, db_session: Session, monkeypatch):
    p = _policy(mgr, db_session, {"permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]})
    rebuilt = []
    real = AccessPoliciesManager._rebuild_index
    monkeypatch.setattr(AccessPoliciesManager, "_rebuild_index",
                        lambda self, db, row: (rebuilt.append(row.id), real(self, db, row)))
    mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(name="Renamed"), USER)
    assert rebuilt == []
    mgr.update(db_session, KIND_POLICY, p.id, AccessPolicyUpdate(
        rules={"permission": [{"assignee": "everyone", "target": "uc:main.hr", "action": "read"}]}), USER)
    assert rebuilt == [p.id]


def test_mcp_policy_tools_hide_other_users_drafts(mgr, db_session: Session):
    p = mgr.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Mine", personal_draft=True, rules={"permission": [{"assignee": "everyone", "target": "uc:main", "action": "use"}]}), USER)

    def run(tool, caller, **kw):
        ctx = ToolContext(db=db_session, settings=MagicMock(), caller=caller)
        return asyncio.run(tool.execute(ctx, **kw))

    def listed(caller):
        return {x["id"] for x in run(ListAccessPoliciesTool(), caller).data["policies"]}

    owner = ToolCaller(email=USER, auth_path="test")
    other = ToolCaller(email="other@example.com", auth_path="test")
    admin = ToolCaller(email="admin@example.com", auth_path="test",
                       permissions={"access-policies": FeatureAccessLevel.ADMIN})
    assert run(GetAccessPolicyTool(), owner, policy_id=p.id).success is True
    hidden = run(GetAccessPolicyTool(), other, policy_id=p.id)
    assert hidden.success is False and "not found" in hidden.error
    assert run(GetAccessPolicyTool(), None, policy_id=p.id).success is False
    assert run(GetAccessPolicyTool(), admin, policy_id=p.id).success is True
    assert p.id in listed(owner) and p.id in listed(admin)
    assert p.id not in listed(other) and p.id not in listed(None)


def test_mcp_workspace_admin_acting_as_a_lower_role_cannot_see_another_users_draft(mgr, db_session: Session, monkeypatch):
    p = mgr.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Mine", personal_draft=True, rules={"permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "read"}]}), USER)

    async def _levels(email, groups, request):
        return {"access-policies": FeatureAccessLevel.READ_ONLY}

    async def _not_feature_admin(**kwargs):
        return False

    monkeypatch.setattr(tool_caller, "resolve_effective_permissions", _levels)
    monkeypatch.setattr(tool_caller, "is_product_read_admin", lambda request, user: False)
    monkeypatch.setattr(tool_caller, "is_user_feature_admin", _not_feature_admin)

    def caller_acting_as(applied_role_id):
        # A workspace admin (group "admins") who may or may not have applied a lower role.
        request = MagicMock()
        settings_manager = request.app.state.settings_manager
        settings_manager.get_applied_role_override_for_user.return_value = applied_role_id
        settings_manager.get_app_role.return_value = SimpleNamespace(is_admin=False)
        user = UserInfo(email="admin@example.com", username="admin", user="Admin", ip=None, groups=["admins"])
        return asyncio.run(resolve_tool_caller(user, request, "mcp_forwarded_token"))

    def run(tool, caller, **kw):
        ctx = ToolContext(db=db_session, settings=MagicMock(), caller=caller)
        return asyncio.run(tool.execute(ctx, **kw))

    lowered = caller_acting_as("role-viewer")
    assert run(GetAccessPolicyTool(), lowered, policy_id=p.id).success is False
    assert p.id not in {x["id"] for x in run(ListAccessPoliciesTool(), lowered).data["policies"]}
    what_if = run(CheckAccessTool(), lowered, principal="x@example.com", action="read",
                  asset="uc:main.sales", policy_ids=[p.id]).data
    assert what_if["evaluated_policies"] == []

    # Without an applied role the same workspace admin sees the draft, as the REST routes do.
    admin = caller_acting_as(None)
    assert run(GetAccessPolicyTool(), admin, policy_id=p.id).success is True
    assert p.id in {x["id"] for x in run(ListAccessPoliciesTool(), admin).data["policies"]}


# ------------------------------------------------------------------ tags

@pytest.fixture
def sensitivity_tag(db_session: Session):
    namespace = tag_namespace_repo.get_or_create_default_namespace(db_session, user_email="admin@example.com")
    tag = TagDb(name=f"sensitivity_{uuid.uuid4().hex[:8]}", namespace_id=namespace.id, status="active")
    db_session.add(tag)
    db_session.flush()
    return tag


@pytest.mark.parametrize("kind", [KIND_POLICY, KIND_AUDIENCE, KIND_ASSET_COLLECTION])
def test_tags_are_saved_on_create_and_update(mgr, db_session: Session, sensitivity_tag, kind):
    fqn = f"{sensitivity_tag.namespace.name}/{sensitivity_tag.name}"
    if kind == KIND_POLICY:
        row = mgr.create(db_session, kind, AccessPolicyCreate(name="Tagged", rules={"permission": [
            {"assignee": "everyone", "target": "uc:main", "action": "read"}]},
            tags=[{"tag_fqn": fqn, "assigned_value": "confidential"}]), USER)
        update = AccessPolicyUpdate(tags=[fqn])
    else:
        members = [] if kind == KIND_AUDIENCE else ["uc:main.sales"]
        row = mgr.create(db_session, kind, CollectionCreate(name="Tagged", members=members,
            tags=[{"tag_fqn": fqn, "assigned_value": "confidential"}]), USER)
        update = CollectionUpdate(tags=[fqn])

    created = mgr.to_read_dict(db_session, kind, row)["tags"]
    assert [(t["tag_id"], t["assigned_value"]) for t in created] == [(str(sensitivity_tag.id), "confidential")]

    row = mgr.update(db_session, kind, row.id, update, USER)
    updated = mgr.to_read_dict(db_session, kind, row)["tags"]
    assert [(t["tag_id"], t["assigned_value"]) for t in updated] == [(str(sensitivity_tag.id), "confidential")]


# ------------------------------------------------- deny lifecycle (rule 3)

PERMIT_READ = {"permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "read"}]}
DENY_READ = {"prohibition": [{"assignee": "everyone", "target": "uc:main.sales", "action": "read"}]}


def _check(mgr, db, **kw):
    return mgr.check_access(db, CheckAccessRequest(principal="x@example.com", action="read",
                                                   asset="uc:main.sales", **kw))


def _set_status(mgr, db, row, status):
    return mgr.change_status(db, KIND_POLICY, row.id, status, USER)


def test_active_deny_beats_active_permission(mgr, db_session: Session):
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="Allow"))
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, DENY_READ, name="Deny"))
    assert _check(mgr, db_session)["verdict"] == "deny"


def test_deny_in_needs_review_still_denies(mgr, db_session: Session):
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="Allow"))
    deny = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, DENY_READ, name="Deny"))
    _set_status(mgr, db_session, deny, "needs_review")
    assert _check(mgr, db_session)["verdict"] == "deny"


def test_deny_in_deprecated_no_longer_applies(mgr, db_session: Session):
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="Allow"))
    deny = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, DENY_READ, name="Deny"))
    _set_status(mgr, db_session, deny, "deprecated")
    assert _check(mgr, db_session)["verdict"] == "allow"


def test_needs_review_policy_grants_nothing(mgr, db_session: Session):
    permit = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="Allow"))
    _set_status(mgr, db_session, permit, "needs_review")
    assert _check(mgr, db_session)["verdict"] == "not_applicable"


def test_child_keeps_parent_deny_while_parent_is_active_review_or_deprecated(mgr, db_session: Session):
    parent = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, DENY_READ, name="Parent deny"))
    child = _policy(mgr, db_session, PERMIT_READ, name="Child allow", inherit_from=[parent.uid])
    _activate(mgr, db_session, KIND_POLICY, child)
    assert _check(mgr, db_session)["verdict"] == "deny"
    _set_status(mgr, db_session, parent, "needs_review")
    assert _check(mgr, db_session)["verdict"] == "deny"
    _set_status(mgr, db_session, parent, "deprecated")
    decision = _check(mgr, db_session)
    assert decision["verdict"] == "deny"
    assert decision["unresolved_inheritance"] == []


def test_child_loses_inherited_permission_when_parent_is_deprecated(mgr, db_session: Session):
    parent = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="Parent allow"))
    child = _policy(mgr, db_session, {"prohibition": [{"assignee": "everyone", "target": "uc:hr", "action": "read"}]},
                    name="Child", inherit_from=[parent.uid])
    _activate(mgr, db_session, KIND_POLICY, child)
    assert _check(mgr, db_session)["verdict"] == "allow"
    _set_status(mgr, db_session, parent, "deprecated")
    assert _check(mgr, db_session)["verdict"] == "not_applicable"


def test_child_fails_closed_when_parent_is_retired(mgr, db_session: Session):
    parent = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, DENY_READ, name="Parent deny"))
    child = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="Child allow",
                                                            inherit_from=[parent.uid]))
    _set_status(mgr, db_session, parent, "deprecated")
    _set_status(mgr, db_session, parent, "retired")
    decision = _check(mgr, db_session)
    assert decision["verdict"] == "deny" and decision["allowed"] is False
    assert len(decision["unresolved_inheritance"]) == 1
    assert parent.uid in decision["unresolved_inheritance"][0]
    assert any("fails closed" in line for line in decision["explanation"])
    what_if = mgr.check_access(db_session, CheckAccessRequest(principal="x@example.com", action="read",
                                                              asset="uc:main.sales", policy_ids=[child.id]))
    assert what_if["verdict"] == "deny"


# ------------------------------------ an Offer grants nothing, also through inheritance (#1085 review)

OFFER_READ = {"permission": [{"assigner": "user:owner@example.com", "target": "uc:main.sales", "action": "read",
                              "assignee": "group:analysts"}]}
OFFER_BLOCK_ORDERS = {"prohibition": [{"assigner": "user:owner@example.com", "target": "uc:main.sales.orders",
                                       "action": "read", "assignee": "group:analysts"}]}
SET_OWN_RULE = {"prohibition": [{"target": "uc:main.hr", "action": "read", "assignee": "group:hr"}]}


def _analysts(mgr, db, **kw):
    return mgr.check_access(db, CheckAccessRequest(principal="ana@example.com", action="read",
                                                   asset="uc:main.sales.orders", principal_groups=["analysts"], **kw))


def test_active_offer_permission_does_not_reach_a_set_that_inherits_it(mgr, db_session: Session):
    offer = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, OFFER_READ, name="Offer",
                                                            policy_type="Offer"))
    child = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, SET_OWN_RULE, name="Child",
                                                           inherit_from=[offer.uid]))
    plan = PolicyReleaseManager(mgr).compile(db_session, "uc")
    assert plan["plan"]["entitlements"] == [] and not plan["has_errors"]
    # The Offer's own live document may report the pending Agreement (conditional); no permit may come through.
    decision = _analysts(mgr, db_session)
    assert decision["verdict"] != "allow" and not [m for m in decision["matches"] if m["effect"] == "permit"]
    assert _analysts(mgr, db_session, policy_ids=[child.id])["verdict"] == "not_applicable"


def test_offer_permission_does_not_reach_a_set_through_a_chain_of_sets(mgr, db_session: Session):
    offer = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, OFFER_READ, name="Offer",
                                                            policy_type="Offer"))
    middle = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, SET_OWN_RULE, name="Middle",
                                                             inherit_from=[offer.uid]))
    child = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, {"prohibition": [
        {"target": "uc:main.finance", "action": "read", "assignee": "group:finance"}]}, name="Child",
        inherit_from=[middle.uid]))
    plan = PolicyReleaseManager(mgr).compile(db_session, "uc")
    assert plan["plan"]["entitlements"] == [] and not plan["has_errors"]
    decision = _analysts(mgr, db_session)
    assert decision["verdict"] != "allow" and not [m for m in decision["matches"] if m["effect"] == "permit"]
    what_if = _analysts(mgr, db_session, policy_ids=[child.id])
    assert what_if["verdict"] == "not_applicable"


def test_offer_prohibition_still_denies_through_an_inheriting_set(mgr, db_session: Session):
    offer = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, OFFER_BLOCK_ORDERS, name="Offer block",
                                                            policy_type="Offer"))
    grant = {"permission": [{"target": "uc:main.sales.orders", "action": "read", "assignee": "group:analysts"}]}
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, grant, name="Child", inherit_from=[offer.uid]))
    plan = PolicyReleaseManager(mgr).compile(db_session, "uc")
    assert plan["plan"]["entitlements"] == [] and not plan["has_errors"]
    assert _analysts(mgr, db_session)["verdict"] == "deny"


def test_check_access_reports_the_missing_operand_of_a_prohibition(mgr, db_session: Session):
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, {"prohibition": [{
        "assignee": "everyone", "target": "uc:main.sales", "action": "read",
        "constraint": [{"leftOperand": "purpose", "operator": "eq", "rightOperand": "analytics"}]}]}))
    decision = _check(mgr, db_session)
    assert decision["verdict"] == "deny"
    assert decision["missing_operands"] == ["purpose"]
    assert decision["matches"][0]["missing_operands"] == ["purpose"]


def test_missing_operand_deny_says_what_is_required_in_rest_and_mcp(mgr, db_session: Session):
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, {"prohibition": [{
        "assignee": "everyone", "target": "uc:main.sales", "action": "read",
        "constraint": [{"leftOperand": "purpose", "operator": "eq", "rightOperand": "analytics"}]}]}))
    decision = _check(mgr, db_session)
    assert decision["verdict"] == "deny"
    assert any("purpose required" in line for line in decision["explanation"])
    ctx = ToolContext(db=db_session, settings=MagicMock(), caller=ToolCaller(email=USER, auth_path="test"))
    result = asyncio.run(CheckAccessTool().execute(ctx, principal="x@example.com", action="read", asset="uc:main.sales"))
    assert result.success is True and result.data["verdict"] == "deny"
    assert any("purpose required" in line for line in result.data["explanation"])


def test_what_if_resolves_a_draft_parent_so_its_prohibition_applies(mgr, db_session: Session):
    parent = _policy(mgr, db_session, DENY_READ, name="Draft parent")
    child = _policy(mgr, db_session, PERMIT_READ, name="Draft child", inherit_from=[parent.uid])
    decision = mgr.check_access(db_session, CheckAccessRequest(principal="x@example.com", action="read",
                                                               asset="uc:main.sales", policy_ids=[child.id]))
    assert decision["verdict"] == "deny"
    assert decision["unresolved_inheritance"] == []


def test_active_check_still_fails_closed_on_a_retired_parent(mgr, db_session: Session):
    """Rule 3: a child keeps its parent's prohibitions while the parent is live. Activation refuses a draft
    parent (above), so the fail-closed case is a parent that is retired after the child went live."""
    parent = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, DENY_READ, name="Parent"))
    _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="Child allow",
                                                    inherit_from=[parent.uid]))
    mgr.change_status(db_session, KIND_POLICY, parent.id, "deprecated", USER)
    mgr.change_status(db_session, KIND_POLICY, parent.id, "retired", USER)
    decision = _check(mgr, db_session)
    assert decision["verdict"] == "deny"
    assert len(decision["unresolved_inheritance"]) == 1

def test_mcp_what_if_ignores_another_users_personal_draft(mgr, db_session: Session):
    p = mgr.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Mine draft", personal_draft=True,
        rules={"permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "read"}]}), USER)

    def what_if(caller):
        ctx = ToolContext(db=db_session, settings=MagicMock(), caller=caller)
        result = asyncio.run(CheckAccessTool().execute(ctx, principal="x@example.com", action="read",
                                                       asset="uc:main.sales", policy_ids=[p.id]))
        assert result.success is True
        return result.data

    owner = ToolCaller(email=USER, auth_path="test")
    other = ToolCaller(email="other@example.com", auth_path="test")
    assert what_if(owner)["verdict"] == "allow"
    hidden = what_if(other)
    assert hidden["verdict"] == "not_applicable" and hidden["evaluated_policies"] == []


def test_business_role_lookup_matches_the_principal_exactly(db_session: Session):
    # ilike() read "_" and "%" as wildcards: john_doe@ matched johnxdoe@ and got their roles.
    from src.controller.access_policies_manager import BusinessRoleAttributeSource
    from src.db_models.business_owners import BusinessOwnerDb
    from src.db_models.business_roles import BusinessRoleDb

    role = BusinessRoleDb(name=f"Role {uuid.uuid4()}", status="active", is_system=False, is_approver=False)
    db_session.add(role)
    db_session.flush()
    db_session.add(BusinessOwnerDb(object_type="data_product", object_id=str(uuid.uuid4()),
                                   user_email="johnxdoe@x.com", role_id=role.id, is_active=True))
    db_session.add(BusinessOwnerDb(object_type="data_product", object_id=str(uuid.uuid4()),
                                   user_email="John.Doe@X.com", role_id=role.id, is_active=True))
    db_session.flush()
    source = BusinessRoleAttributeSource()
    assert source.attributes(db_session, "john_doe@x.com") == {"ontos:businessRole": []}
    assert source.attributes(db_session, "%") == {"ontos:businessRole": []}
    assert source.attributes(db_session, "johnxdoe@x.com") == {"ontos:businessRole": [role.name]}
    assert source.attributes(db_session, "john.doe@x.com") == {"ontos:businessRole": [role.name]}


def test_collection_refinements_are_validated_before_activation(mgr, db_session: Session):
    bad_operand = _audience(mgr, db_session, name="Bad operand", refinement=[
        {"leftOperand": "ontos:nope", "operator": "eq", "rightOperand": "Analyst"}])
    _approve(mgr, db_session, KIND_AUDIENCE, bad_operand)
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_AUDIENCE, bad_operand.id, "active", APPROVER)
    assert e.value.status_code == 409 and "Unknown leftOperand 'ontos:nope'" in str(e.value)

    bad_operator = _audience(mgr, db_session, name="Bad operator", refinement=[
        {"leftOperand": "ontos:businessRole", "operator": "bogusop", "rightOperand": "Analyst"}])
    _approve(mgr, db_session, KIND_AUDIENCE, bad_operator)
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_AUDIENCE, bad_operator.id, "active", APPROVER)
    assert "Unknown operator 'bogusop'" in str(e.value)

    bad_asset = mgr.create(db_session, KIND_ASSET_COLLECTION, CollectionCreate(
        name="Bad asset refinement", members=["uc:main"],
        refinement=[{"leftOperand": "ontos:nope", "operator": "eq", "rightOperand": "x"}]), USER)
    _approve(mgr, db_session, KIND_ASSET_COLLECTION, bad_asset)
    with pytest.raises(AccessPolicyError):
        mgr.change_status(db_session, KIND_ASSET_COLLECTION, bad_asset.id, "active", APPROVER)

    good = _activate(mgr, db_session, KIND_AUDIENCE, _audience(mgr, db_session, name="Good"))
    assert good.status == "active"


def test_what_if_ignores_another_users_personal_draft_audience(mgr, db_session: Session):
    # A's personal draft audience must not feed B's what-if decision (the viewer may not see it).
    private = mgr.create(db_session, KIND_AUDIENCE, CollectionCreate(
        name="Private", members=["ana@example.com"], personal_draft=True), USER)
    policy = _policy(mgr, db_session, {"permission": [
        {"target": "uc:main.sales", "action": "read", "assignee": private.uid}]}, name="Uses private")
    req = CheckAccessRequest(principal="ana@example.com", action="read", asset="uc:main.sales", policy_ids=[policy.id])
    other = "other@example.com"
    assert mgr.check_access(db_session, req, viewer=other, is_admin=False)["verdict"] == "not_applicable"
    assert mgr.check_access(db_session, req, viewer=USER, is_admin=False)["verdict"] == "allow"
    assert mgr.check_access(db_session, req, viewer=other, is_admin=True)["verdict"] == "allow"


def test_new_version_of_a_personal_draft_stays_private(mgr, db_session: Session):
    p1 = mgr.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Private v1", personal_draft=True,
        rules={"permission": [{"assignee": "everyone", "target": "uc:main", "action": "use"}]}), USER)
    p2 = mgr.create_new_version(db_session, KIND_POLICY, p1.id, "1.1.0", None, USER)
    assert p2.draft_owner_id == USER
    with pytest.raises(AccessPolicyError) as e:
        mgr.require_visible(db_session, KIND_POLICY, p2.id, "other@example.com", False)
    assert e.value.status_code == 404


def test_check_access_without_a_caller_does_not_see_personal_drafts(mgr, db_session: Session):
    # check_access fails closed: a caller that doesn't say who it is can't evaluate someone's personal draft.
    p = mgr.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Mine", personal_draft=True,
        rules={"permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "read"}]}), USER)
    req = CheckAccessRequest(principal="x@example.com", action="read", asset="uc:main.sales", policy_ids=[p.id])
    assert mgr.check_access(db_session, req)["evaluated_policies"] == []


def test_a_submitted_personal_draft_is_visible_to_its_reviewers(mgr, db_session: Session):
    # Private while it is a draft; once submitted, the reviewers who have to act on it can see it.
    other = "other@example.com"
    p = mgr.create(db_session, KIND_POLICY, AccessPolicyCreate(
        name="Submit me", personal_draft=True,
        rules={"permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "read"}]}), USER)
    with pytest.raises(AccessPolicyError) as e:
        mgr.require_visible(db_session, KIND_POLICY, p.id, other, False)
    assert e.value.status_code == 404
    mgr.change_status(db_session, KIND_POLICY, p.id, "under_review", USER)
    assert mgr.require_visible(db_session, KIND_POLICY, p.id, APPROVER, False).id == p.id
    assert p.id in [r.id for r in mgr.list(db_session, KIND_POLICY, viewer=APPROVER, is_admin=False)]
    mgr.change_status(db_session, KIND_POLICY, p.id, "approved", APPROVER)
    assert mgr.require_visible(db_session, KIND_POLICY, p.id, APPROVER, False).id == p.id
    # Sent back to draft, it is private to its owner again.
    mgr.change_status(db_session, KIND_POLICY, p.id, "draft", APPROVER)
    with pytest.raises(AccessPolicyError):
        mgr.require_visible(db_session, KIND_POLICY, p.id, other, False)
    assert mgr.require_visible(db_session, KIND_POLICY, p.id, USER, False).id == p.id


# ------------------------------------- review states and inheritance cycles (#2098)

@pytest.mark.parametrize("kind", [KIND_AUDIENCE, KIND_ASSET_COLLECTION])
def test_in_use_audience_or_collection_cannot_move_to_needs_review(mgr, db_session: Session, kind):
    if kind == KIND_AUDIENCE:
        ref = _activate(mgr, db_session, kind, _audience(mgr, db_session))
        rule = {"permission": [{"target": "uc:main", "action": "read", "assignee": ref.uid}]}
    else:
        ref = _activate(mgr, db_session, kind, mgr.create(
            db_session, kind, CollectionCreate(name="Sales", members=["uc:main.sales"]), USER))
        rule = {"permission": [{"target": ref.uid, "action": "read", "assignee": "everyone"}]}
    policy = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, rule))
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, kind, ref.id, "needs_review", USER)
    assert e.value.status_code == 409 and "Still used by active policies" in str(e.value)
    assert ref.status == "active"
    # Policies themselves stay free to be flagged; a needs_review policy is still live, so it still
    # guards the collection. Once the policy is out of service the collection can be flagged.
    assert _set_status(mgr, db_session, policy, "needs_review").status == "needs_review"
    with pytest.raises(AccessPolicyError):
        mgr.change_status(db_session, kind, ref.id, "needs_review", USER)
    _set_status(mgr, db_session, policy, "deprecated")
    flagged = mgr.change_status(db_session, kind, ref.id, "needs_review", USER)
    assert flagged.status == "needs_review"


def test_activating_a_version_supersedes_its_needs_review_sibling(mgr, db_session: Session):
    v1 = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, DENY_READ, name="Fam"))
    _set_status(mgr, db_session, v1, "needs_review")
    v2 = mgr.create_new_version(db_session, KIND_POLICY, v1.id, "1.1.0", None, USER)
    mgr.update(db_session, KIND_POLICY, v2.id, AccessPolicyUpdate(rules=PERMIT_READ), USER)
    _activate(mgr, db_session, KIND_POLICY, v2)
    assert v1.status == "deprecated"
    decision = _check(mgr, db_session)
    assert decision["verdict"] == "allow"
    assert [p["version"] for p in decision["evaluated_policies"]] == ["1.1.0"]
    notes = [c.comment for c in _timeline(mgr, db_session, v1.id)]
    assert any("superseded by version 1.1.0" in n for n in notes)


def _cycle_pair(mgr, db):
    b = _policy(mgr, db, PERMIT_READ, name="B")
    a = _policy(mgr, db, DENY_READ, name="A", inherit_from=[b.uid])
    mgr.update(db, KIND_POLICY, b.id, AccessPolicyUpdate(inherit_from=[a.uid]), USER)
    return a, b


def test_inheritance_cycle_is_refused_on_validate_and_activation(mgr, db_session: Session):
    # Here a policy activates only once its parents are active, so a cycle can't go live by activation alone; the way
    # in is a new version of a live parent that inherits back from its child.
    b = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="B"))
    a = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, DENY_READ, name="A", inherit_from=[b.uid]))
    b2 = mgr.create_new_version(db_session, KIND_POLICY, b.id, "1.1.0", None, USER)
    mgr.update(db_session, KIND_POLICY, b2.id, AccessPolicyUpdate(inherit_from=[a.uid]), USER)
    issues = mgr.validate_body(db_session, "Set", "prohibit", b2.inherit_from, b2.body, uid=b2.uid)
    cycle = [i for i in issues if i.get("code") == "inherit_cycle"]
    assert cycle and cycle[0]["severity"] == "error"
    # A string, so the translated message can show it ({{cycle}}).
    assert cycle[0]["params"]["cycle"] == " -> ".join([b.uid, a.uid, b.uid])
    with pytest.raises(AccessPolicyError) as e:
        _activate(mgr, db_session, KIND_POLICY, b2)
    assert e.value.status_code == 409 and "Circular inheritance" in str(e.value)
    assert b2.status == "approved" and b.status == "active"


def test_self_and_three_step_inheritance_cycles_are_refused(mgr, db_session: Session):
    me = _policy(mgr, db_session, PERMIT_READ, name="Me")
    issues = mgr.validate_body(db_session, "Set", "prohibit", [me.uid], PERMIT_READ, uid=me.uid)
    assert any(i.get("code") == "inherit_cycle" for i in issues)
    c = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="C"))
    b = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="B", inherit_from=[c.uid]))
    a = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, PERMIT_READ, name="A", inherit_from=[b.uid]))
    c2 = mgr.create_new_version(db_session, KIND_POLICY, c.id, "1.1.0", None, USER)
    mgr.update(db_session, KIND_POLICY, c2.id, AccessPolicyUpdate(inherit_from=[a.uid]), USER)
    with pytest.raises(AccessPolicyError) as e:
        _activate(mgr, db_session, KIND_POLICY, c2)
    assert "Circular inheritance" in str(e.value)
    # A diamond is not a cycle.
    d = _policy(mgr, db_session, PERMIT_READ, name="D")
    diamond = mgr.validate_body(
        db_session, "Set", "prohibit", [d.uid, d.uid], PERMIT_READ, uid="urn:ontos:policy:new")
    assert not [i for i in diamond if i.get("code") == "inherit_cycle"]


def test_a_stored_inheritance_cycle_keeps_failing_closed(mgr, db_session: Session):
    a, b = _cycle_pair(mgr, db_session)
    from src.db_models.access_policies import AccessPolicyDb
    for p in (a, b):  # as a pre-fix database would hold them
        db_session.query(AccessPolicyDb).filter_by(id=p.id).update({"status": "active"})
    db_session.flush()
    db_session.expire_all()
    decision = _check(mgr, db_session)
    assert decision["verdict"] == "deny" and decision["unresolved_inheritance"]


@pytest.mark.parametrize("target", ["needs_review", "deprecated"])
def test_collection_used_only_by_a_needs_review_policy_is_still_guarded(
        mgr, db_session: Session, target):
    aud = _activate(mgr, db_session, KIND_AUDIENCE, _audience(mgr, db_session))
    policy = _activate(mgr, db_session, KIND_POLICY, _policy(mgr, db_session, {
        "prohibition": [{"target": "uc:hr", "action": "read", "assignee": aud.uid}]}))
    _set_status(mgr, db_session, policy, "needs_review")  # still evaluated live
    with pytest.raises(AccessPolicyError) as e:
        mgr.change_status(db_session, KIND_AUDIENCE, aud.id, target, USER)
    assert e.value.status_code == 409 and "Still used by" in str(e.value)
