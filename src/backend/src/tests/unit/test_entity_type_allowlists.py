"""
Entity-type allowlists for the polymorphic metadata and costs panels.

The asset detail view renders metadata for assets. Costs remain a dedicated
data-domain/product/contract capability according to the panel matrix.
"""

from datetime import date

import pytest
from pydantic import ValidationError

from src.common.entity_metadata_access import ENTITY_TYPES
from src.models.costs import CostItemCreate
from src.models.metadata import DocumentCreate, LinkCreate, RichTextCreate

METADATA_ENTITY_TYPES = [
    "data_domain", "data_product", "data_contract", "dataset", "asset", "authority_relation",
]
COST_ENTITY_TYPES = ["data_domain", "data_product", "data_contract"]


def _rich_text(entity_type: str) -> RichTextCreate:
    return RichTextCreate(
        entity_id="e-1", entity_type=entity_type, title="Note", content_markdown="Body"
    )


def _link(entity_type: str) -> LinkCreate:
    return LinkCreate(
        entity_id="e-1", entity_type=entity_type, title="Link", url="https://example.com"
    )


def _document(entity_type: str) -> DocumentCreate:
    return DocumentCreate(entity_id="e-1", entity_type=entity_type, title="Doc")


def _cost_item(entity_type: str) -> CostItemCreate:
    return CostItemCreate(
        entity_id="e-1",
        entity_type=entity_type,
        cost_center="OTHER",
        amount_cents=100,
        currency="USD",
        start_month=date(2026, 1, 1),
    )


@pytest.mark.parametrize("build", [_rich_text, _link, _document])
@pytest.mark.parametrize("entity_type", METADATA_ENTITY_TYPES)
def test_metadata_models_accept_supported_entity_types(build, entity_type):
    assert build(entity_type).entity_type == entity_type


@pytest.mark.parametrize("build", [_rich_text, _link, _document])
def test_metadata_models_reject_unknown_entity_type(build):
    with pytest.raises(ValidationError):
        build("not_an_entity")


@pytest.mark.parametrize("entity_type", COST_ENTITY_TYPES)
def test_cost_item_accepts_supported_entity_types(entity_type):
    assert _cost_item(entity_type).entity_type == entity_type


@pytest.mark.parametrize("entity_type", ["asset", "not_an_entity"])
def test_cost_item_rejects_unsupported_entity_type(entity_type):
    with pytest.raises(ValidationError):
        _cost_item(entity_type)


def test_route_allowlist_serves_authority_relation_metadata():
    # The Authority Relation detail page's metadata panel calls the entity routes
    # with this type; the route allowlist used to 422 it (#1773).
    assert "authority_relation" in ENTITY_TYPES
