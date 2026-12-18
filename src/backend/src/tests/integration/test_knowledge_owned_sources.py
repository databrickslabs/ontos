"""Real owned Product/Concept publication routes: owner candidates are not Page IDs.

Source loaders, visibility rules, RDF/SQL managers, composition and persistence
are real. Only the integration suite's Databricks transport is mocked.
"""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.app import app
from src.common.features import FeatureAccessLevel
from src.db_models.data_products import (
    DataProductDb,
    DataProductTeamDb,
    DataProductTeamMemberDb,
    DescriptionDb,
)
from src.db_models.settings import AppRoleDb
from src.db_models.teams import TeamDb, TeamMemberDb

BASE = "/api/knowledge-publications"
ACCOUNT = "998020d2-ef6f-4f43-abd7-781f4c3da4cb"
DOMAIN = "domains/system-general-domain-" + ACCOUNT


@pytest.fixture(params=["data_product", "ontology_concept"])
def owned_source(request, client, db_session, mock_test_user, mock_workspace_client, monkeypatch):
    group = "owned-source-reviewers"
    role = AppRoleDb(
        name="Owned source reviewer " + str(uuid4()),
        assigned_groups=json.dumps([group]),
        feature_permissions=json.dumps(
            {
                "knowledge-publisher": FeatureAccessLevel.READ_WRITE.value,
                "data-products": FeatureAccessLevel.READ_ONLY.value,
                "semantic-models": FeatureAccessLevel.READ_ONLY.value,
            }
        ),
    )
    db_session.add(role)
    # Exercise actual source visibility as a non-admin publication writer.
    monkeypatch.setattr(mock_test_user, "groups", [group])
    mock_test_user.username = mock_test_user.email
    mock_workspace_client.users.list.return_value = [SimpleNamespace(id="subject-id")]
    mock_workspace_client.users.get.return_value = SimpleNamespace(
        id="subject-id", user_name=mock_test_user.email, active=True,
        emails=[SimpleNamespace(value=mock_test_user.email, primary=True)],
        groups=[SimpleNamespace(display=group)],
    )
    member = None
    if request.param == "data_product":
        team = TeamDb(
            name="Publication ownership " + str(uuid4()),
            created_by=mock_test_user.email,
            updated_by=mock_test_user.email,
        )
        db_session.add(team)
        db_session.flush()
        member = TeamMemberDb(
            team_id=team.id,
            member_type="user",
            member_identifier=mock_test_user.email,
            added_by=mock_test_user.email,
        )
        product = DataProductDb(
            name="Owned inventory " + str(uuid4()),
            status="draft",
            owner_team_id=team.id,
            draft_owner_id="another-author@example.invalid",
            description=DescriptionDb(purpose="Inventory availability."),
            team=DataProductTeamDb(
                name="Catalog owners",
                members=[
                    DataProductTeamMemberDb(username="first@example.invalid", role="owner"),
                    DataProductTeamMemberDb(username="second@example.invalid", role="owner"),
                ],
            ),
        )
        db_session.add_all([member, product])
        db_session.commit()
        ref = {"entity_type": request.param, "entity_id": product.id}
    else:
        db_session.commit()
        manager = app.state.semantic_models_manager
        collection = manager.create_collection(
            label="Publication owners " + str(uuid4()), created_by=mock_test_user.email
        )
        concept = manager.create_concept(
            collection_iri=collection["iri"],
            label="Inventory ownership " + str(uuid4()),
            definition="Inventory availability.",
            owners=[
                {"user_uri": "first@example.invalid", "role": "business_owner"},
                {"user_uri": "second@example.invalid", "role": "data_steward"},
            ],
            created_by=mock_test_user.email,
        )
        ref = {"entity_type": request.param, "entity_id": concept["iri"]}
        assert len(manager.get_concept(concept["iri"])["owners"]) == 2
    return SimpleNamespace(
        client=client,
        db=db_session,
        role=role,
        ref=ref,
        member=member,
        preset="product" if request.param == "data_product" else "concept",
    )


def configuration(source, owner_rule=None):
    result = {
        "preset": source.preset,
        "destination": {"account_id": ACCOUNT, "domain": DOMAIN},
        "sources": [source.ref],
        "fields": {},
    }
    if owner_rule is not None:
        result["fields"]["owner_ids"] = owner_rule
    return result


def preview(source, config):
    response = source.client.post(BASE + "/preview", json=config)
    assert response.status_code == 200, response.text
    return response.json()


def draft_and_confirm(source, config):
    created = source.client.post(BASE + "/publications", json=config)
    assert created.status_code == 201, created.text
    record = created.json()
    confirmed = source.client.post(
        BASE + "/publications/" + record["id"] + "/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
        },
    )
    return record, confirmed


def test_owned_sources_accept_explicit_reviewed_page_principal(owned_source):
    source = owned_source
    config = configuration(source, {"value": ["123"]})
    plan = preview(source, config)
    diagnostics = [i for i in plan["issues"] if i["code"] == "owner_principal_resolution_required"]
    assert diagnostics and all(not i["blocking"] for i in diagnostics)
    assert not [i for i in plan["issues"] if i["blocking"]]
    assert plan["page"]["owner_ids"] == ["123"]
    assert plan["provenance"]["owner_ids"]["origin"] == "override"
    record, confirmed = draft_and_confirm(source, config)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert record["plan"] == plan


def test_default_owner_candidates_never_pick_first_or_become_page_ids(owned_source):
    plan = preview(owned_source, configuration(owned_source))
    assert "owner_ids" not in plan["page"]
    assert any(
        i["code"] == "owner_principal_resolution_required" and not i["blocking"]
        for i in plan["issues"]
    )
    assert any(
        i["code"] == "unresolved_mapping" and i["field"] == "owner_ids" for i in plan["issues"]
    )
    assert not plan["provenance"]["owner_ids"]["selected"]


def test_optional_owner_can_be_explicitly_omitted(owned_source):
    config = configuration(owned_source, {"mode": "omit"})
    plan = preview(owned_source, config)
    assert "owner_ids" not in plan["page"]
    assert not [i for i in plan["issues"] if i["blocking"]]
    _, confirmed = draft_and_confirm(owned_source, config)
    assert confirmed.status_code == 200, confirmed.text


@pytest.mark.parametrize("owners", [["123", "456"], ["first@example.invalid"]])
def test_ambiguous_or_unresolved_principal_override_refuses_confirmation(owned_source, owners):
    config = configuration(owned_source, {"value": owners})
    plan = preview(owned_source, config)
    assert any(i["code"] == "invalid_owner" and i["blocking"] for i in plan["issues"])
    _, confirmed = draft_and_confirm(owned_source, config)
    assert confirmed.status_code == 422, confirmed.text


def test_owner_override_does_not_waive_required_mapping(owned_source):
    config = configuration(owned_source, {"value": ["123"]})
    config["fields"]["display_name"] = {"mode": "omit"}
    plan = preview(owned_source, config)
    assert any(
        i["code"] == "required_field" and i["field"] == "display_name" and i["blocking"]
        for i in plan["issues"]
    )
    _, confirmed = draft_and_confirm(owned_source, config)
    assert confirmed.status_code == 422, confirmed.text


def test_owner_override_cannot_bypass_actual_source_visibility(owned_source):
    source = owned_source
    config = configuration(source, {"value": ["123"]})
    assert preview(source, config)["page"]["owner_ids"] == ["123"]
    if source.member is not None:
        source.db.delete(source.member)
    else:
        source.role.feature_permissions = json.dumps(
            {
                "knowledge-publisher": FeatureAccessLevel.READ_WRITE.value,
                "data-products": FeatureAccessLevel.READ_ONLY.value,
            }
        )
    source.db.commit()
    for path in ["/preview", "/publications"]:
        denied = source.client.post(BASE + path, json=config)
        assert denied.status_code == 404, denied.text
