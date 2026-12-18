from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, HTTPException, Request

from src.common import knowledge_adoption as adoption
from src.models.data_products import DataProduct, Description
from src.models.knowledge_publications import SourceRef


@pytest.fixture
def context(monkeypatch):
    state = SimpleNamespace(
        assets_manager=MagicMock(),
        semantic_models_manager=MagicMock(),
        data_products_manager=MagicMock(),
        data_contracts_manager=MagicMock(),
        audit_manager=MagicMock(),
    )
    app = SimpleNamespace(state=state)
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "app": app,
            "headers": [(b"x-force-update", b"true")],
            "query_string": b"",
        }
    )
    user = SimpleNamespace(email="editor@example.org", username="editor", groups=[])
    monkeypatch.setattr(adoption, "user_has_feature", lambda *args: True)
    return request, MagicMock(), user


@pytest.mark.asyncio
async def test_asset_description_uses_manager_history_and_concurrency_path(context):
    request, db, user = context
    manager = request.app.state.assets_manager
    timestamp = datetime.now(UTC)
    manager.get_asset.return_value = SimpleNamespace(updated_at=timestamp)
    identifier = uuid4()
    result = await adoption.adopt_source_field(
        request,
        db,
        user,
        SourceRef(entity_type="asset", entity_id=str(identifier)),
        "description",
        "Reviewed text",
    )
    assert result is manager.update_asset.return_value
    kwargs = manager.update_asset.call_args.kwargs
    assert kwargs["asset_id"] == identifier
    assert kwargs["current_user_id"] == user.email
    assert kwargs["asset_in"].description == "Reviewed text"
    assert kwargs["asset_in"].expected_updated_at == timestamp
    assert kwargs["asset_in"].model_fields_set == {"description", "expected_updated_at"}
    db.execute.assert_not_called()


@pytest.mark.asyncio
async def test_denied_permission_does_not_call_any_writer(context, monkeypatch):
    request, db, user = context
    monkeypatch.setattr(adoption, "user_has_feature", lambda *args: False)
    with pytest.raises(HTTPException) as exc:
        await adoption.adopt_source_field(
            request,
            db,
            user,
            SourceRef(entity_type="asset", entity_id=str(uuid4())),
            "description",
            "Text",
        )
    assert exc.value.status_code == 403
    request.app.state.assets_manager.update_asset.assert_not_called()


@pytest.mark.parametrize(
    "kind,field",
    [
        ("asset", "status"),
        ("asset", "properties.secret"),
        ("ontology_concept", "body"),
        ("data_domain", "description"),
        ("data_product", "description"),
        ("data_contract", "owner_ids"),
    ],
)
@pytest.mark.asyncio
async def test_unsupported_or_nonreversible_mapping_fails_before_writes(context, kind, field):
    request, db, user = context
    with pytest.raises(HTTPException) as exc:
        await adoption.adopt_source_field(
            request, db, user, SourceRef(entity_type=kind, entity_id="id"), field, "Text"
        )
    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "unsupported_adoption_target"
    db.execute.assert_not_called()


@pytest.mark.asyncio
async def test_concept_route_preserves_real_published_lifecycle_refusal(context):
    from src.controller.semantic_models_manager import SemanticModelsManager

    request, db, user = context
    # Execute the real manager's pre-mutation collection/status guards.
    manager = request.app.state.semantic_models_manager
    manager.get_concept.return_value = {"source_context": "urn:collection", "status": "published"}
    manager.get_collection.return_value = {"is_editable": True}
    manager.update_concept.side_effect = lambda **kw: SemanticModelsManager.update_concept(
        manager, **kw
    )
    with pytest.raises(HTTPException) as exc:
        await adoption.adopt_source_field(
            request,
            db,
            user,
            SourceRef(entity_type="ontology_concept", entity_id="urn:concept"),
            "definition",
            "Text",
        )
    assert exc.value.status_code == 400
    assert "create new version" in exc.value.detail
    db.execute.assert_not_called()


@pytest.mark.asyncio
async def test_concept_draft_update_returns_normal_result_and_only_definition(context):
    request, db, user = context
    manager = request.app.state.semantic_models_manager
    manager.update_concept.return_value = {"iri": "urn:c", "comment": "Definition", "version": "2"}
    result = await adoption.adopt_source_field(
        request,
        db,
        user,
        SourceRef(entity_type="ontology_concept", entity_id="urn:c"),
        "definition",
        "Definition",
    )
    assert result == manager.update_concept.return_value
    assert manager.update_concept.call_args.kwargs["definition"] == "Definition"
    assert manager.update_concept.call_args.kwargs["updated_by"] == user.email
    assert manager.update_concept.call_args.kwargs["label"] is None


@pytest.mark.asyncio
async def test_product_calls_normal_route_preserves_siblings_and_strips_force(context, monkeypatch):
    from src.routes import data_product_routes

    request, db, user = context
    manager = request.app.state.data_products_manager
    manager.get_product.return_value = DataProduct(
        id="p",
        status="draft",
        description=Description(purpose="Old", usage="Keep usage", limitations="Keep limits"),
    )
    observed = {}

    async def route(**kwargs):
        observed.update(kwargs)
        observed["payload"] = await kwargs["request"].json()
        return {"id": "p", "version": "normal-result"}

    monkeypatch.setattr(data_product_routes, "update_data_product", route)
    tasks = BackgroundTasks()
    result = await adoption.adopt_source_field(
        request,
        db,
        user,
        SourceRef(entity_type="data_product", entity_id="p"),
        "description.purpose",
        "New",
        background_tasks=tasks,
    )
    assert result["version"] == "normal-result"
    assert observed["payload"]["description"]["purpose"] == "New"
    assert observed["payload"]["description"]["usage"] == "Keep usage"
    assert observed["payload"]["description"]["limitations"] == "Keep limits"
    assert observed["request"].headers.get("X-Force-Update") is None
    assert observed["background_tasks"] is tasks
    assert observed["current_user"] is user


@pytest.mark.asyncio
async def test_contract_real_route_refuses_failed_workflow_without_update(context, monkeypatch):
    from src.routes import data_contracts_routes

    request, db, user = context
    row = SimpleNamespace(status="draft", project_id=None)
    monkeypatch.setattr(data_contracts_routes.data_contract_repo, "get", lambda *a, **kw: row)
    request.app.state.data_contracts_manager.run_update_gates.return_value = (False, [])
    with pytest.raises(HTTPException) as exc:
        await adoption.adopt_source_field(
            request,
            db,
            user,
            SourceRef(entity_type="data_contract", entity_id="c"),
            "description_purpose",
            "New",
            background_tasks=BackgroundTasks(),
        )
    assert exc.value.status_code == 400
    request.app.state.data_contracts_manager.update_contract_with_relations.assert_not_called()
    args = request.app.state.data_contracts_manager.run_update_gates.call_args.args
    assert args[2] == {"descriptionPurpose": "New"}


@pytest.mark.asyncio
async def test_product_requires_caller_owned_post_update_tasks(context):
    request, db, user = context
    with pytest.raises(HTTPException) as exc:
        await adoption.adopt_source_field(
            request,
            db,
            user,
            SourceRef(entity_type="data_product", entity_id="p"),
            "description.purpose",
            "New",
        )
    assert exc.value.detail["code"] == "adoption_background_tasks_required"
    request.app.state.data_products_manager.update_product_with_auth.assert_not_called()


@pytest.mark.parametrize("value", [None, {"text": "paragraph"}, ["one", "two"], 1])
@pytest.mark.asyncio
async def test_adoption_accepts_text_only(context, value):
    request, db, user = context
    with pytest.raises(HTTPException) as exc:
        await adoption.adopt_source_field(
            request,
            db,
            user,
            SourceRef(entity_type="asset", entity_id=str(uuid4())),
            "description",
            value,
        )
    assert exc.value.detail["code"] == "adoption_requires_text"


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["permission", "versioning"])
async def test_real_product_route_keeps_authorization_and_versioning_refusals(
    context, monkeypatch, refusal
):
    from src.common import authorization
    from src.common.api_errors import VersioningRequiredError
    from src.controller.teams_manager import teams_manager

    request, db, user = context
    manager = request.app.state.data_products_manager
    manager.get_product.return_value = DataProduct(
        id="p", status="active", description=Description(purpose="Old")
    )
    monkeypatch.setattr(teams_manager, "get_teams_for_user", lambda *a, **kw: [])
    monkeypatch.setattr(authorization, "is_user_admin", lambda *a, **kw: False)
    error = (
        PermissionError("Denied")
        if refusal == "permission"
        else VersioningRequiredError(
            "Version required", change_analysis={}, user_can_override=False
        )
    )
    manager.update_product_with_auth.side_effect = error
    with pytest.raises(HTTPException) as exc:
        await adoption.adopt_source_field(
            request,
            db,
            user,
            SourceRef(entity_type="data_product", entity_id="p"),
            "description.purpose",
            "New",
            background_tasks=BackgroundTasks(),
        )
    assert exc.value.status_code == (403 if refusal == "permission" else 409)
    kwargs = manager.update_product_with_auth.call_args.kwargs
    assert kwargs["force_update"] is False
    assert kwargs["user_email"] == user.email
    if refusal == "versioning":
        assert exc.value.detail["requires_versioning"] is True
