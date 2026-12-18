"""Inbound edits of one reviewed source field through ordinary Ontos update gates.

The publication manager owns exact-plan confirmation, remote-read comparison,
optional adopt approval and creation of the next publication revision. This
module neither reverse-composes paragraphs nor creates versions or overrides
lifecycle refusals. Product/Contract routes require caller-owned BackgroundTasks
attached to the eventual response. No Knowledge/UC remote API is called here.
"""

import copy

from fastapi import BackgroundTasks, HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from src.common.asset_access import user_has_feature
from src.common.features import FeatureAccessLevel
from src.models.knowledge_publications import SourceRef

SUPPORTED_FIELDS = {
    "asset": ("description",),
    "ontology_concept": ("definition",),
    "data_product": ("description.purpose", "description.usage", "description.limitations"),
    "data_contract": ("description_purpose", "description_usage", "description_limitations"),
}
FEATURES = {
    "asset": "assets",
    "ontology_concept": "semantic-models",
    "data_product": "data-products",
    "data_contract": "data-contracts",
}


class AdoptionTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: SourceRef
    field: str

    @model_validator(mode="after")
    def reversible_mapping(self):
        if self.field not in SUPPORTED_FIELDS.get(self.source.entity_type, ()):
            raise ValueError("Unsupported adoption source-field mapping")
        return self


class _UpdateRequest(Request):
    """Supply only the reviewed field payload; never inherit force-update headers."""

    def __init__(self, original, payload):
        scope = dict(original.scope)
        scope["headers"] = [
            (key, value)
            for key, value in scope.get("headers", [])
            if key.lower() != b"x-force-update"
        ]
        super().__init__(scope, receive=original.receive)
        self._payload = copy.deepcopy(payload)

    async def json(self):
        return copy.deepcopy(self._payload)


def _service(request, name):
    service = getattr(request.app.state, name, None)
    if service is None:
        raise HTTPException(503, {"code": "adoption_service_unavailable"})
    return service


async def adopt_source_field(
    request,
    db,
    user,
    target: SourceRef,
    field: str,
    value: str,
    *,
    background_tasks: BackgroundTasks | None = None,
):
    """Apply a reviewed string replacement and return the normal update result.

    Empty text is an explicit clear; null, containers, lifecycle/owner/placement
    changes and composed multi-source targets are not reversible string edits.
    Asset edits use the ordinary manager's history/concurrency path locally,
    without the route's optional UC writeback. Concept edits use the canonical
    route helper, retaining its draft/collection and concept-version checks.
    """
    if user is None:
        raise HTTPException(401, "Authentication required")
    try:
        mapping = AdoptionTarget(source=target, field=field)
    except ValidationError:
        raise HTTPException(
            422, {"code": "unsupported_adoption_target", "supported_fields": SUPPORTED_FIELDS}
        ) from None
    target = mapping.source
    if not isinstance(value, str):
        raise HTTPException(422, {"code": "adoption_requires_text"})
    if not user_has_feature(
        request, user, FEATURES[target.entity_type], FeatureAccessLevel.READ_WRITE
    ):
        raise HTTPException(403, "Source edit permission required")

    if target.entity_type == "asset":
        from uuid import UUID

        from src.models.assets import AssetUpdate

        try:
            identifier = UUID(target.entity_id)
        except ValueError:
            raise HTTPException(404, "Source not found") from None
        manager = _service(request, "assets_manager")
        existing = manager.get_asset(db=db, asset_id=identifier)
        if existing is None:
            raise HTTPException(404, "Source not found")
        update = AssetUpdate(description=value, expected_updated_at=existing.updated_at)
        # update_asset records the description snapshot and change log, validates
        # optimistic concurrency and reindexes. UC writeback is a separate route
        # concern and is intentionally not an inbound-adoption side effect.
        return manager.update_asset(
            db=db, asset_id=identifier, asset_in=update, current_user_id=user.email
        )

    if target.entity_type == "ontology_concept":
        from src.routes.semantic_models_routes import update_concept_by_iri

        return await update_concept_by_iri(
            request=_UpdateRequest(request, {"definition": value}),
            current_user=user,
            concept_iri=target.entity_id,
            manager=_service(request, "semantic_models_manager"),
            _=True,
        )

    if background_tasks is None:
        raise HTTPException(503, {"code": "adoption_background_tasks_required"})
    audit = _service(request, "audit_manager")
    if target.entity_type == "data_product":
        from src.routes.data_product_routes import update_data_product

        manager = _service(request, "data_products_manager")
        existing = manager.get_product(target.entity_id)
        if existing is None:
            raise HTTPException(404, "Source not found")
        # The ordinary route requires id/status. Preserve the complete structured
        # description so replacing its purpose cannot clear usage or limitations.
        description = existing.description.model_dump(mode="json") if existing.description else {}
        description[mapping.field.split(".")[1]] = value
        payload = {"id": target.entity_id, "status": existing.status, "description": description}
        return await update_data_product(
            product_id=target.entity_id,
            request=_UpdateRequest(request, payload),
            db=db,
            audit_manager=audit,
            current_user=user,
            background_tasks=background_tasks,
            manager=manager,
            _=True,
        )

    from src.models.data_contracts_api import DataContractUpdate
    from src.routes.data_contracts_routes import update_contract

    return await update_contract(
        contract_id=target.entity_id,
        request=_UpdateRequest(request, {}),
        db=db,
        background_tasks=background_tasks,
        audit_manager=audit,
        current_user=user,
        contract_data=DataContractUpdate(**{mapping.field: value}),
        manager=_service(request, "data_contracts_manager"),
        _=True,
    )
