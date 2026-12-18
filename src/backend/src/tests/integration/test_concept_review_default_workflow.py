"""The default "Concept Reviewer Approval (Default)" workflow governs concept submits.

Before it shipped, ``submit_concept_for_review`` fired
``on_request_status_change`` for ``ontology_concept`` but no default workflow
matched, so submits were ungoverned and the reviewer was never notified.

Covers:
  * default_workflows.yaml seeds the workflow by name and skips it on reload
    (existing installs pick it up on the next startup, no duplicates);
  * the seeded definition passes ``WorkflowsManager.validate_workflow``;
  * submit with a reviewer -> governed=True + an actionable approval
    notification addressed to that reviewer;
  * submit without a reviewer -> still governed, approval goes to the Data
    Stewards and admins (#1783).
"""
import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.app import app
from src.common.app_state import set_app_state_manager
from src.controller.semantic_models_manager import SemanticModelsManager
from src.controller.workflows_manager import WorkflowsManager
from src.db_models.notifications import NotificationDb
from src.models.process_workflows import ProcessWorkflowCreate

WORKFLOW_NAME = "Concept Reviewer Approval (Default)"


@pytest.fixture
def smm(db_session: Session, tmp_path: Path, mock_workspace_client):
    data_dir = tmp_path / "sm_data"
    (data_dir / "cache").mkdir(parents=True, exist_ok=True)
    (data_dir / "taxonomies").mkdir(parents=True, exist_ok=True)

    manager = SemanticModelsManager(db=db_session, data_dir=data_dir)
    app.state.semantic_models_manager = manager
    set_app_state_manager("semantic_models_manager", manager)

    class _Noop:
        def sync_asset_types(self, *a, **k):
            return {"created": 0, "updated": 0}

        def log_action(self, *a, **k):
            return None

        def log_event(self, *a, **k):
            return None

    app.state.ontology_schema_manager = _Noop()
    app.state.audit_manager = _Noop()

    yield manager

    for attr in ("semantic_models_manager", "ontology_schema_manager", "audit_manager"):
        if hasattr(app.state, attr):
            delattr(app.state, attr)


def _seeded_workflow(db_session: Session):
    mgr = WorkflowsManager(db=db_session)
    mgr.load_from_yaml()
    matches = [w for w in mgr.list_workflows() if w.name == WORKFLOW_NAME]
    assert len(matches) == 1, [w.name for w in mgr.list_workflows()]
    return mgr, matches[0]


def _make_draft_concept(client: TestClient, label: str) -> str:
    r = client.post("/api/knowledge/collections", json={
        "label": f"Review WF {uuid.uuid4().hex[:8]}", "collection_type": "glossary",
        "scope_level": "enterprise", "description": "default concept review workflow test",
    })
    assert r.status_code == 200, r.text
    coll = r.json()
    r = client.post("/api/knowledge/concepts", json={
        "collection_iri": coll["iri"], "label": label, "definition": "def",
    })
    assert r.status_code == 200, r.text
    b = r.json()
    return b.get("iri") or (b.get("concept") or {}).get("iri")


def _payload(n) -> dict:
    p = n.action_payload or {}
    return json.loads(p) if isinstance(p, str) else p


def _approval_notifications(db_session: Session, concept_iri: str):
    rows = db_session.query(NotificationDb).filter(
        NotificationDb.action_type == "workflow_approval"
    ).all()
    return [
        n for n in rows
        if _payload(n).get("entity_id") == concept_iri
        and _payload(n).get("workflow_name") == WORKFLOW_NAME
    ]


def test_default_yaml_seeds_concept_review_once_and_validates(db_session):
    mgr, wf = _seeded_workflow(db_session)

    assert wf.is_active is True
    assert wf.is_default is True
    assert wf.trigger.type.value == "on_request_status_change"
    assert [e.value for e in wf.trigger.entity_types] == ["ontology_concept"]
    assert wf.trigger.from_status == "draft"
    assert wf.trigger.to_status == "under_review"

    # Reload (= next startup on an existing install): skipped, not duplicated.
    again = mgr.load_from_yaml()
    assert again["created"] == 0
    assert len([w for w in mgr.list_workflows() if w.name == WORKFLOW_NAME]) == 1

    # The seeded definition passes the workflow validator.
    result = mgr.validate_workflow(ProcessWorkflowCreate.model_validate(wf.model_dump()))
    assert result.valid, result.errors
    assert not result.warnings, result.warnings


def test_submit_with_reviewer_is_governed_and_notifies_reviewer(client, smm, db_session):
    _seeded_workflow(db_session)
    iri = _make_draft_concept(client, "Customer")

    out = smm.submit_concept_for_review(
        concept_iri=iri,
        reviewer_email="reviewer@example.com",
        submitted_by="author@example.com",
    )

    assert out["governed"] is True
    assert smm.get_concept(iri)["status"] == "under_review"
    notes = _approval_notifications(db_session, iri)
    assert [n.recipient for n in notes] == ["reviewer@example.com"]
    assert _payload(notes[0])["requester_email"] == "author@example.com"


def test_submit_without_reviewer_falls_back_to_the_stewards_and_admins(client, smm, db_session):
    """No reviewer picked (#1783): the term has no domain association, so the
    approval goes to the Data Stewards and the admins, who all get a bell entry."""
    _seeded_workflow(db_session)
    iri = _make_draft_concept(client, "Revenue")

    out = smm.submit_concept_for_review(
        concept_iri=iri,
        reviewer_email=None,
        submitted_by="author@example.com",
    )

    assert out["governed"] is True
    notes = _approval_notifications(db_session, iri)
    assert sorted(n.recipient for n in notes) == ["Admin", "Data Steward"]
    assert all(n.recipient_role_id for n in notes)


def test_governed_submit_skips_parallel_data_asset_review(client, smm, db_session):
    """With a reviewer, a governed submit must not also open a DataAssetReview
    (that fires a second approval to DataSteward via the default review workflow)."""
    _seeded_workflow(db_session)
    iri = _make_draft_concept(client, "Margin")

    out = smm.submit_concept_for_review(
        concept_iri=iri,
        reviewer_email="reviewer@example.com",
        submitted_by="author@example.com",
    )

    assert out["governed"] is True
    assert out["review_request_id"] is None


def test_unresolvable_approver_falls_back_to_admin(client, smm, db_session):
    """An approver spec that resolves to nobody (e.g. a business role or owner not
    assigned on the entity) used to dead-end the
    approval ("Could not resolve any approvers") with nobody notified."""
    mgr, _ = _seeded_workflow(db_session)
    name = f"Unresolvable approver review {uuid.uuid4().hex[:6]}"
    mgr.create_workflow(ProcessWorkflowCreate.model_validate({
        "name": name,
        "trigger": {
            "type": "on_request_status_change",
            "entity_types": ["ontology_concept"],
            "from_status": "draft",
            "to_status": "under_review",
        },
        "scope": {"type": "all"},
        "is_active": True,
        "steps": [
            {"step_id": "approve", "name": "Approve", "step_type": "approval",
             "config": {"approvers": "owner"}, "on_pass": "done"},
            {"step_id": "done", "name": "Done", "step_type": "pass"},
        ],
    }))
    iri = _make_draft_concept(client, "Churn")

    smm.submit_concept_for_review(
        concept_iri=iri, reviewer_email=None, submitted_by="author@example.com",
    )

    rows = db_session.query(NotificationDb).filter(
        NotificationDb.action_type == "workflow_approval"
    ).all()
    notes = [
        n for n in rows
        if _payload(n).get("entity_id") == iri and _payload(n).get("workflow_name") == name
    ]
    assert [n.recipient for n in notes] == ["Admin"]


@pytest.mark.parametrize("approvers, expected", [
    # A group named like the reviewer token, picked in the designer (#1151 item 5)
    ("group:reviewer", ["group:reviewer"]),
    # The token itself still means the reviewer chosen at submit
    ("reviewer", ["rita@example.com"]),
])
def test_group_named_reviewer_is_not_the_reviewer_token(
    client, smm, db_session, approvers, expected,
):
    mgr, _ = _seeded_workflow(db_session)
    name = f"Group approver review {uuid.uuid4().hex[:6]}"
    mgr.create_workflow(ProcessWorkflowCreate.model_validate({
        "name": name,
        "trigger": {
            "type": "on_request_status_change",
            "entity_types": ["ontology_concept"],
            "from_status": "draft",
            "to_status": "under_review",
        },
        "scope": {"type": "all"},
        "is_active": True,
        "steps": [
            {"step_id": "approve", "name": "Approve", "step_type": "approval",
             "config": {"approvers": approvers}, "on_pass": "done"},
            {"step_id": "done", "name": "Done", "step_type": "pass"},
        ],
    }))
    iri = _make_draft_concept(client, f"Group {uuid.uuid4().hex[:6]}")

    smm.submit_concept_for_review(
        concept_iri=iri, reviewer_email="rita@example.com", submitted_by="author@example.com",
    )

    rows = db_session.query(NotificationDb).filter(
        NotificationDb.action_type == "workflow_approval"
    ).all()
    notes = [
        n for n in rows
        if _payload(n).get("entity_id") == iri and _payload(n).get("workflow_name") == name
    ]
    assert [n.recipient for n in notes] == expected
    assert all(n.recipient_role_id is None for n in notes)


def _act_as(email: str, groups):
    from src.common.authorization import get_user_details_from_sdk
    from src.models.users import UserInfo

    user = UserInfo(
        username=email.split("@")[0], email=email, user=email, ip="127.0.0.1",
        groups=list(groups),
    )

    async def _user():
        return user

    app.dependency_overrides[get_user_details_from_sdk] = _user


@pytest.mark.parametrize("email, groups, status", [
    # A member of the group, with no role
    ("gina@example.com", ["Data Steward"], 200),
    # A Data Steward role member outside the group. A refused request rolls back
    # the test's transaction, so each caller gets its own run.
    ("rolf@example.com", ["data-stewards"], 403),
])
def test_a_group_named_like_a_role_decides_not_the_role(
    client, smm, db_session, email, groups, status,
):
    """``group:Data Steward``: its members may decide, the Data Steward role's
    members outside the group may not (#1151 item 5)."""
    from src.db_models.settings import AppRoleDb

    steward = db_session.query(AppRoleDb).filter(AppRoleDb.name == "Data Steward").first()
    assert steward is not None
    steward.assigned_groups = json.dumps(["data-stewards"])
    db_session.commit()
    mgr, _ = _seeded_workflow(db_session)
    name = f"Group named like a role {uuid.uuid4().hex[:6]}"
    mgr.create_workflow(ProcessWorkflowCreate.model_validate({
        "name": name,
        "trigger": {
            "type": "on_request_status_change",
            "entity_types": ["ontology_concept"],
            "from_status": "draft",
            "to_status": "under_review",
        },
        "scope": {"type": "all"},
        "is_active": True,
        "steps": [
            {"step_id": "approve", "name": "Approve", "step_type": "approval",
             "config": {"approvers": "group:Data Steward"}, "on_pass": "done"},
            {"step_id": "done", "name": "Done", "step_type": "pass"},
        ],
    }))
    iri = _make_draft_concept(client, f"Steward {uuid.uuid4().hex[:6]}")
    smm.submit_concept_for_review(
        concept_iri=iri, reviewer_email=None, submitted_by="author@example.com",
    )
    notes = [
        n for n in db_session.query(NotificationDb).filter(
            NotificationDb.action_type == "workflow_approval"
        ).all()
        if _payload(n).get("entity_id") == iri and _payload(n).get("workflow_name") == name
    ]
    assert [(n.recipient, n.recipient_role_id) for n in notes] == [("group:Data Steward", None)]
    body = {"execution_id": _payload(notes[0])["execution_id"], "approved": True, "message": "OK"}

    _act_as(email, groups)
    response = client.post("/api/workflows/handle-approval", json=body)
    assert response.status_code == status, response.text


def _business_owner(db_session: Session, iri: str, email: str, *, active: bool = True):
    from src.db_models.business_owners import BusinessOwnerDb
    from src.db_models.business_roles import BusinessRoleDb

    role = BusinessRoleDb(id=uuid.uuid4(), name=f"Concept Owner {uuid.uuid4().hex[:6]}")
    db_session.add(role)
    db_session.flush()
    db_session.add(BusinessOwnerDb(
        id=uuid.uuid4(), object_type="business_term", object_id=iri, user_email=email,
        role_id=role.id, is_active=active,
    ))
    db_session.flush()


def test_author_is_the_creator_of_a_concept_without_owners(client, smm, db_session):
    """#1783: a read-only user may request the review of a draft they created
    (no Business Owners on it); anyone else may not."""
    iri = _make_draft_concept(client, "Gross Margin")
    creator = smm.get_concept(iri)["created_by"]

    assert creator
    assert smm.is_concept_author(iri, creator) is True
    assert smm.is_concept_author(iri, creator.upper()) is True
    assert smm.is_concept_author(iri, "someone.else@example.com") is False
    assert smm.is_concept_author(iri, None) is False


def test_business_owners_are_the_authors_once_a_concept_has_them(client, smm, db_session):
    """#1783: with active Business Owners on the term, they author it, not its creator."""
    iri = _make_draft_concept(client, "Net Revenue")
    creator = smm.get_concept(iri)["created_by"]
    _business_owner(db_session, iri, "owner@example.com")

    assert smm.is_concept_author(iri, "owner@example.com") is True
    assert smm.is_concept_author(iri, creator) is False


def test_a_removed_business_owner_does_not_author_the_concept(client, smm, db_session):
    iri = _make_draft_concept(client, "Churn Rate")
    creator = smm.get_concept(iri)["created_by"]
    _business_owner(db_session, iri, "former@example.com", active=False)

    # an inactive owner doesn't count, so the creator is the author again
    assert smm.is_concept_author(iri, "former@example.com") is False
    assert smm.is_concept_author(iri, creator) is True


def test_an_owner_stored_as_a_user_urn_authors_the_concept(client, smm, db_session):
    """#1895 review: owner identifiers compare without ``urn:user:``, like the caller's."""
    iri = _make_draft_concept(client, "Urn Owner")
    _business_owner(db_session, iri, "urn:user:Owner@Example.com")

    assert smm.is_concept_author(iri, "owner@example.com") is True
    assert smm.is_concept_author(iri, "urn:user:owner@example.com") is True
    assert smm.is_concept_author(iri, "other@example.com") is False


def test_the_author_check_reuses_the_loaded_concept(client, smm, db_session, monkeypatch):
    """#1895 review: the detail GET passes its concept, so it isn't loaded twice."""
    iri = _make_draft_concept(client, "Loaded Once")
    concept = smm.get_concept(iri)

    def _no_reload(*_a, **_k):
        raise AssertionError("get_concept called again")

    monkeypatch.setattr(smm, "get_concept", _no_reload)
    assert smm.is_concept_author(iri, concept["created_by"], concept=concept) is True


def test_a_failing_author_check_does_not_cost_the_concept_page(client, smm, monkeypatch):
    """#1895 review: the flag defaults to False; the detail GET still answers."""
    iri = _make_draft_concept(client, "Still Shown")

    def _boom(*_a, **_k):
        raise RuntimeError("owners table unavailable")

    monkeypatch.setattr(smm, "is_concept_author", _boom)
    r = client.get("/api/semantic-models/concepts/by-iri", params={"iri": iri})
    assert r.status_code == 200, r.text
    assert r.json()["concept"]["viewer_is_author"] is False


@pytest.mark.parametrize("editable, status", [(True, 200), (False, 403)])
def test_a_read_only_author_submits_only_in_an_editable_collection(
    client, smm, db_session, monkeypatch, editable, status,
):
    """#1895 review: the API refuses what the page hides (a non-editable collection)."""
    from src.routes import semantic_models_routes

    iri = _make_draft_concept(client, f"Editable {editable}")
    concept = smm.get_concept(iri)
    if not editable:
        smm.update_collection(concept["source_context"], is_editable=False)

    async def _read_only(*_a, **_k):
        return False

    monkeypatch.setattr(semantic_models_routes, "has_feature_permission", _read_only)
    r = client.post(
        "/api/knowledge/concepts/by-iri/submit-review", params={"iri": iri}, json={},
    )
    assert r.status_code == status, r.text
    assert (smm.get_concept(iri)["status"] == "draft") is (not editable)


def _read_only(monkeypatch):
    from src.routes import semantic_models_routes

    async def _no_write(*_a, **_k):
        return False

    monkeypatch.setattr(semantic_models_routes, "has_feature_permission", _no_write)


@pytest.mark.parametrize("reviewer", [
    "test@example.com",        # the author's email
    "test_user",               # the author's username
    "  Test@Example.COM ",     # padded, other case
    "user:test_user",          # a picker principal
])
def test_a_read_only_author_cannot_pick_themselves_as_the_reviewer(
    client, smm, db_session, monkeypatch, reviewer,
):
    """#1895 review (P1): with the read-only-author submit path, an author who
    picked themselves would receive the approval and approve their own concept.
    The submit is refused and the concept stays a draft with no approval."""
    _seeded_workflow(db_session)
    iri = _make_draft_concept(client, f"Self Review {uuid.uuid4().hex[:6]}")
    _read_only(monkeypatch)

    r = client.post(
        "/api/knowledge/concepts/by-iri/submit-review", params={"iri": iri},
        json={"reviewer_email": reviewer},
    )
    assert r.status_code == 400, r.text
    # A stable code the UI translates (semantic-models:submitReviewErrors.*).
    detail = r.json()["detail"]
    assert detail["code"] == "self_review_reviewer"
    assert detail["params"] == {"reviewer": reviewer.strip()}
    assert "yourself" in detail["message"]
    assert smm.get_concept(iri)["status"] == "draft"
    assert _approval_notifications(db_session, iri) == []

    # Picking someone else still works, and only they are asked.
    r = client.post(
        "/api/knowledge/concepts/by-iri/submit-review", params={"iri": iri},
        json={"reviewer_email": "reviewer@example.com"},
    )
    assert r.status_code == 200, r.text
    assert smm.get_concept(iri)["status"] == "under_review"
    assert [n.recipient for n in _approval_notifications(db_session, iri)] == ["reviewer@example.com"]


def test_the_requester_cannot_decide_a_review_they_picked_themselves_for(
    client, smm, db_session, monkeypatch,
):
    """#1895 review (P1): a review already addressed to its own requester (made
    before the submit refused it) can't be approved by them: 403, and the
    concept stays under review."""
    _seeded_workflow(db_session)
    iri = _make_draft_concept(client, f"Legacy Self {uuid.uuid4().hex[:6]}")
    smm.submit_concept_for_review(
        concept_iri=iri, reviewer_email="Test@Example.com", submitted_by="test@example.com",
    )
    notes = _approval_notifications(db_session, iri)
    assert [n.recipient for n in notes] == ["Test@Example.com"]
    _read_only(monkeypatch)

    r = client.post("/api/workflows/handle-approval", json={
        "execution_id": _payload(notes[0])["execution_id"], "approved": True, "message": "OK",
    })
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "own_review_approval"
    assert smm.get_concept(iri)["status"] == "under_review"


def test_a_writer_cannot_pick_themselves_as_the_reviewer_either(client, smm, db_session):
    """Independence holds for every submitter, not only read-only authors."""
    _seeded_workflow(db_session)
    iri = _make_draft_concept(client, f"Writer Self {uuid.uuid4().hex[:6]}")

    r = client.post(
        "/api/knowledge/concepts/by-iri/submit-review", params={"iri": iri},
        json={"reviewer_email": "test_user"},
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["code"] == "self_review_reviewer"
    assert smm.get_concept(iri)["status"] == "draft"


def test_the_requester_cannot_decide_a_review_sent_to_their_group(client, smm, db_session, monkeypatch):
    """#1895 Isaac review: a group the author belongs to as the reviewer. Its other
    members may decide; the author may not, and the concept stays under review."""
    _seeded_workflow(db_session)
    iri = _make_draft_concept(client, f"Group Self {uuid.uuid4().hex[:6]}")
    _read_only(monkeypatch)
    _act_as("test@example.com", ["test_admins", "concept-authors"])

    r = client.post(
        "/api/knowledge/concepts/by-iri/submit-review", params={"iri": iri},
        json={"reviewer_email": "group:concept-authors"},
    )
    assert r.status_code == 200, r.text
    notes = _approval_notifications(db_session, iri)
    assert [n.recipient for n in notes] == ["group:concept-authors"]

    r = client.post("/api/workflows/handle-approval", json={
        "execution_id": _payload(notes[0])["execution_id"], "approved": True, "message": "OK",
    })
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "own_review_approval"
    assert smm.get_concept(iri)["status"] == "under_review"


def test_a_read_only_author_cannot_submit_outside_a_known_collection(
    client, smm, db_session, monkeypatch,
):
    """#1895 Isaac review: a collection the API can't find counts as not editable,
    as on the page (fails closed)."""
    iri = _make_draft_concept(client, f"No Collection {uuid.uuid4().hex[:6]}")
    monkeypatch.setattr(smm, "get_collection", lambda *_a, **_k: None)
    _read_only(monkeypatch)

    r = client.post(
        "/api/knowledge/concepts/by-iri/submit-review", params={"iri": iri}, json={},
    )
    assert r.status_code == 403, r.text
    assert smm.get_concept(iri)["status"] == "draft"


def test_the_author_matches_by_username_and_user_prefix(client, smm, db_session):
    """#1895 Isaac review: owners stored as ``user:<name>`` or the username are
    the author's, like the email."""
    iri = _make_draft_concept(client, "Username Owner")
    _business_owner(db_session, iri, "user:Rita")

    assert smm.is_concept_author(iri, "rita@example.com", username="rita") is True
    assert smm.is_concept_author(iri, "rita@example.com") is False
    assert smm.is_concept_author(iri, None, username=" RITA ") is True
    assert smm.is_concept_author(iri, "other@example.com", username="other") is False
