from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from src.common import knowledge_sources as sources
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.data_products import DataProductDb, DescriptionDb, OutputPortDb
from src.models.knowledge_publications import (
    Destination,
    FieldRule,
    PublicationConfig,
    RelationRule,
    SourceRef,
)


@pytest.fixture
def context(monkeypatch):
    state = SimpleNamespace(
        data_products_manager=MagicMock(),
        assets_manager=MagicMock(),
        semantic_models_manager=MagicMock(),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    db = MagicMock()
    db.query.return_value.filter_by.return_value.all.return_value = []
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.return_value = []
    monkeypatch.setattr(sources, "user_has_feature", lambda *args: True)
    return request, db, SimpleNamespace(email="reader@example.org", groups=[])


@pytest.mark.asyncio
async def test_real_product_shape_string_id_allowlist_and_version(context):
    request, db, user = context
    product = DataProductDb(
        id="product-key",
        name="Operations",
        status="active",
        version="2",
        description=DescriptionDb(purpose="Purpose", usage="Usage", limitations="Limits"),
    )
    product.output_ports = [
        OutputPortDb(name="Output", version="1", server="SECRET", contains_pii=False)
    ]
    db.get.return_value = product
    ref = SourceRef(entity_type="data_product", entity_id="product-key")
    result = await sources.load_source(request, db, user, ref)
    db.get.assert_called_once_with(DataProductDb, "product-key")
    assert result.attributes["description"] == "Purpose"
    assert result.attributes["usage"] == "Usage"
    assert result.attributes["output_ports"] == [{"name": "Output", "version": "1"}]
    assert "SECRET" not in result.model_dump_json()
    product.description.purpose = "Changed"
    assert result.version != (await sources.load_source(request, db, user, ref)).version


@pytest.mark.asyncio
async def test_real_concept_comment_and_owner_shape(context):
    request, db, user = context
    request.app.state.semantic_models_manager.get_concept.return_value = {
        "iri": "urn:concept",
        "label": "Meaning",
        "comment": "Real definition",
        "version": "3",
        "synonyms": ["Alias"],
        "owners": [{"user_uri": "urn:user", "role": "business_owner", "assigned_by": "SECRET"}],
        "parent_concepts": [],
        "child_concepts": [],
        "related_concepts": [],
        "review_comment": "SECRET",
    }
    result = await sources.load_source(
        request, db, user, SourceRef(entity_type="ontology_concept", entity_id="urn:concept")
    )
    assert result.attributes["definition"] == "Real definition"
    assert result.attributes["owners"] == [{"user_uri": "urn:user", "role": "business_owner"}]
    assert "SECRET" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_feature_denial_before_manager_read(context, monkeypatch):
    request, db, user = context
    monkeypatch.setattr(sources, "user_has_feature", lambda *args: False)
    with pytest.raises(HTTPException) as exc:
        await sources.load_source(
            request, db, user, SourceRef(entity_type="ontology_concept", entity_id="urn:hidden")
        )
    assert exc.value.status_code == 404
    request.app.state.semantic_models_manager.get_concept.assert_not_called()


@pytest.mark.asyncio
async def test_real_asset_product_visibility_guard(context, monkeypatch):
    from src.common import asset_access

    request, db, user = context
    identifier = uuid4()
    db.get.return_value = AssetDb(
        id=identifier,
        name="Table",
        description="Metadata",
        tags=[],
        properties={},
        asset_type=AssetTypeDb(name="Table"),
    )
    monkeypatch.setattr(asset_access, "user_has_assets_feature", lambda *args: False)
    ref = SourceRef(entity_type="asset", entity_id=str(identifier))
    request.app.state.assets_manager.is_asset_accessible.return_value = False
    with pytest.raises(HTTPException) as exc:
        await sources.load_source(request, db, user, ref)
    assert exc.value.status_code == 403
    request.app.state.assets_manager.is_asset_accessible.return_value = True
    assert (await sources.load_source(request, db, user, ref)).name == "Table"
    request.app.state.assets_manager.is_asset_accessible.assert_called_with(
        db,
        asset_id=identifier,
        data_products_manager=request.app.state.data_products_manager,
        is_admin=False,
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"classification": "restricted"},
        {"classification": "internal"},
        {"classification": "unknown"},
        {"nested": {"sensitivity": "confidential"}},
        {"contains_pii": True},
        {"tags": ["pii"]},
        {"tags": '["restricted"]'},
        {"securityClassification": "confidential"},
    ],
)
def test_metadata_classifications_fail_closed(payload):
    with pytest.raises(HTTPException) as exc:
        sources._eligible(payload)
    assert exc.value.status_code == 422
    sources._eligible({"classification": "public", "contains_pii": False})


@pytest.mark.asyncio
async def test_product_pii_port_is_blocked(context):
    request, db, user = context
    product = DataProductDb(id="one", name="Operations", status="active")
    product.output_ports = [OutputPortDb(name="Sensitive", contains_pii=True)]
    db.get.return_value = product
    with pytest.raises(HTTPException) as exc:
        await sources.load_source(
            request, db, user, SourceRef(entity_type="data_product", entity_id="one")
        )
    assert exc.value.detail == {"code": "source_metadata_ineligible"}


@pytest.mark.asyncio
async def test_concept_search_actual_value_shape_and_pagination(context):
    request, db, user = context
    manager = request.app.state.semantic_models_manager
    manager.search_concepts.return_value = [
        {"value": f"urn:{i}", "label": str(i), "type": "class"} for i in range(3)
    ]
    manager.get_concept.side_effect = lambda iri: {"iri": iri, "label": iri, "comment": "Meaning"}
    result = await sources.search_sources_page(request, db, user, "Mean", limit=1, offset=1)
    assert result["items"][0]["ref"]["entity_id"] == "urn:1"
    assert result["next_offset"] == 2
    manager.search_concepts.assert_called_once_with(text_filter="Mean", limit=sources.MAX_SCAN)


@pytest.mark.asyncio
async def test_rdf_graph_wired_and_issues_hashed(context):
    request, db, user = context
    manager = request.app.state.semantic_models_manager
    manager.get_concept.side_effect = lambda iri: {
        "iri": iri,
        "label": iri,
        "comment": "Meaning",
        "related_concepts": ["urn:b"] if iri == "urn:a" else [],
    }
    config = PublicationConfig(
        destination=Destination(account_id="a", domain="domains/d"),
        sources=[SourceRef(entity_type="ontology_concept", entity_id="urn:a")],
        fields={"display_name": FieldRule(value="Meaning")},
        relation_rules=[RelationRule(predicates=["skos:related"], missing="review_candidate")],
    )
    result = await sources.compose_authorized_sources(request, db, user, config)
    assert result["provenance"]["relation_rules.0"]["visited"] == ["ontology_concept:urn:b"]
    assert result["ignored_candidates"]["relation_rules.0"][0]["ref"]["entity_id"] == "urn:b"
    assert any(i["code"] == "audience_eligibility_requires_review" for i in result["issues"])
    assert result["plan_hash"] == sources.canonical_hash(
        {k: v for k, v in result.items() if k != "plan_hash"}
    )


@pytest.mark.asyncio
async def test_real_rdf_triple_shape_equivalence_and_classification(context):
    request, db, user = context
    manager = request.app.state.semantic_models_manager
    manager.get_concept.side_effect = lambda iri: {"label": iri, "comment": "Meaning"}
    manager.get_resource_description.side_effect = lambda iri, **kwargs: {
        "iri": iri,
        "triples": [
            {
                "predicate": "http://www.w3.org/2002/07/owl#equivalentClass",
                "object": "urn:b",
                "objectType": "uri",
            }
        ]
        if iri == "urn:a"
        else [],
    }
    config = PublicationConfig(
        destination=Destination(account_id="a", domain="domains/d"),
        sources=[SourceRef(entity_type="ontology_concept", entity_id="urn:a")],
        fields={"display_name": FieldRule(value="Meaning")},
        relation_rules=[
            RelationRule(predicates=["owl:equivalentClass"], missing="review_candidate")
        ],
    )
    plan = await sources.compose_authorized_sources(request, db, user, config)
    assert plan["provenance"]["relation_rules.0"]["visited"] == ["ontology_concept:urn:b"]
    manager.get_resource_description.side_effect = None
    manager.get_resource_description.return_value = {
        "triples": [
            {
                "predicate": "http://ontos.app/ontology#classification",
                "object": "restricted",
                "objectType": "literal",
            }
        ]
    }
    with pytest.raises(HTTPException) as exc:
        await sources.load_source(request, db, user, config.sources[0])
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_contract_scope_and_real_purpose_column(context, monkeypatch):
    from unittest.mock import AsyncMock

    from src.db_models.data_contracts import DataContractDb
    from src.routes import data_contracts_routes

    request, db, user = context
    manager = MagicMock()
    request.app.state.data_contracts_manager = manager
    scope = {"is_admin": False, "user_email": user.email}
    monkeypatch.setattr(data_contracts_routes, "contract_read_scope", AsyncMock(return_value=scope))
    row = DataContractDb(id="contract-key", name="Contract", description_purpose="Purpose")
    db.get.return_value = row
    ref = SourceRef(entity_type="data_contract", entity_id="contract-key")
    manager.can_read_contract.return_value = False
    with pytest.raises(HTTPException) as exc:
        await sources.load_source(request, db, user, ref)
    assert exc.value.status_code == 404
    manager.can_read_contract.return_value = True
    result = await sources.load_source(request, db, user, ref)
    assert result.attributes["description"] == "Purpose"
    manager.can_read_contract.assert_called_with(db, row, **scope)
