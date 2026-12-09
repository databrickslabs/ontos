"""Compliance rules can select data products by their type.

``build_data_product_dicts`` gives the type's key as ``product_type`` and the id
as text, so ``WHERE p.product_type = 'business-aligned'`` selects them.
"""
import uuid

import pytest
from sqlalchemy.orm import Session

from src.common.compliance_dsl import Evaluator, parse_rule
from src.controller.entity_dict_builder import build_data_product_dicts
from src.db_models.data_product_types import DataProductTypeDb
from src.db_models.data_products import DataProductDb


@pytest.mark.usefixtures("seeded_product_types")
def test_a_rule_selects_products_by_type_key(db_session: Session):
    source = db_session.query(DataProductTypeDb).filter(DataProductTypeDb.key == "source-aligned").one()
    typed = DataProductDb(id=str(uuid.uuid4()), api_version="v1.0.0", kind="DataProduct", status="draft",
                          name="SAP ECC Billing", version="1.0.0", version_family_id=str(uuid.uuid4()),
                          product_type_id=source.id)
    untyped = DataProductDb(id=str(uuid.uuid4()), api_version="v1.0.0", kind="DataProduct", status="draft",
                            name="Loose", version="1.0.0", version_family_id=str(uuid.uuid4()))
    db_session.add_all([typed, untyped])
    db_session.flush()

    dicts = build_data_product_dicts(db_session, [typed.id, untyped.id])
    where = parse_rule("MATCH (p:data_product) WHERE p.product_type = 'source-aligned' ASSERT p.name != ''")["where_clause"]

    assert dicts[typed.id]["product_type"] == "source-aligned"
    assert dicts[typed.id]["product_type_id"] == str(source.id)
    assert Evaluator(dicts[typed.id]).evaluate(where) and not Evaluator(dicts[untyped.id]).evaluate(where)
