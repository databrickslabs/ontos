"""DB-backed tests for AccessPoliciesManager: lifecycle, versioning, references, evaluation."""
import asyncio
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from src.common.features import FeatureAccessLevel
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
    PolicyImportRequest,
)
from src.tools.access_policies import GetAccessPolicyTool, ListAccessPoliciesTool
from src.tools.base import ToolCaller, ToolContext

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
    ok = mgr.check_access(db_session, CheckAccessRequest(principal="ana@example.com", action="read", asset="uc:main.sales.orders"))
    assert ok["verdict"] == "allow" and ok["resolved_principal_attributes"] == {"ontos:businessRole": ["Analyst"]}
    other = mgr.check_access(db_session, CheckAccessRequest(principal="bob@example.com", action="read", asset="uc:main.sales.orders"))
    assert other["verdict"] == "not_applicable"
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
    row = mgr.change_status(db_session, KIND_POLICY, p.id, "approved", USER, is_admin=True)
    assert row.status == "approved"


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
    assert mgr.change_status(db_session, KIND_POLICY, p.id, "active", USER, is_admin=True).status == "active"
    timeline = [c.comment for c in db_session.query(CommentDb).filter(CommentDb.entity_id == p.id).all()]
    assert any("break-glass" in (c or "") and "active" in (c or "") for c in timeline), timeline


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
