"""``change-status`` runs the compliance check when it makes a published product active again.

A product deprecated while published keeps its publication scope. Moving it back to
active through ``POST /api/data-products/{id}/change-status`` re-publishes it, so the
mandatory compliance fields must be complete, as on the publish routes (409
``compliance_incomplete``). Other moves, and an unpublished product, are not checked.
"""
import uuid

import pytest

from src.controller.compliance_templates_manager import compliance_templates_manager
from src.db_models.data_products import DataProductDb
from src.models.compliance_templates import ComplianceTemplateCreate, ComplianceValueWrite


@pytest.fixture
def mandatory_template(db_session):
    """An active product template with one mandatory field and no default."""
    template = compliance_templates_manager.create_template(
        db_session,
        payload=ComplianceTemplateCreate(name=f"Gate {uuid.uuid4().hex[:6]}", entity_type="data_product", fields=[
            {"label": "Retention period", "key": "retention", "reference_id": "retention",
             "value_type": "string", "is_mandatory": True},
        ]),
        user_email="admin@example.com",
    )
    compliance_templates_manager.set_active(db_session, template_id=template.id, active=True)
    yield template
    compliance_templates_manager.set_active(db_session, template_id=template.id, active=False)


def _product(db, status, scope):
    product_id = str(uuid.uuid4())
    db.add(DataProductDb(
        id=product_id, name=f'Product {product_id[:8]}', version='1.0.0', status=status,
        api_version='v1.0.0', kind='DataProduct', publication_scope=scope,
    ))
    db.commit()
    return product_id


def _change(client, product_id, new_status):
    return client.post(f'/api/data-products/{product_id}/change-status', json={'new_status': new_status})


def _status(db, product_id):
    db.expire_all()
    return db.get(DataProductDb, product_id).status


def test_reactivating_a_published_product_with_missing_fields_is_refused(client, db_session, mandatory_template):
    product_id = _product(db_session, 'deprecated', 'organization')

    res = _change(client, product_id, 'active')

    assert res.status_code == 409, res.text
    detail = res.json()['detail']
    assert detail['code'] == 'compliance_incomplete'
    assert 'Retention period' in detail['params']['missing']
    assert detail['params']['action'] == 'reactivate'
    assert detail['message'].startswith('Cannot reactivate the product:')
    assert _status(db_session, product_id) == 'deprecated'


def test_an_approved_reactivation_is_refused_with_409(client, db_session, monkeypatch):
    # handle-status-change applies an approved request through transition_status
    from src.controller.compliance_templates_manager import ComplianceIncompleteError
    from src.controller.data_products_manager import DataProductsManager

    product_id = _product(db_session, 'deprecated', 'organization')

    def refuse(self, *args, **kwargs):
        raise ComplianceIncompleteError('Cannot reactivate the product: x', missing='Retention period',
                                        action='reactivate')

    from src.controller import certified_deprecation_guard as guard

    # A pending, decidable request (the decision rules have their own tests)
    monkeypatch.setattr(guard, 'handle_decision_refusal', lambda *a, **k: None)
    monkeypatch.setattr(guard, 'pending_request', lambda *a, **k: None)
    monkeypatch.setattr(DataProductsManager, 'handle_status_change_response', refuse)
    res = client.post(f'/api/data-products/{product_id}/handle-status-change',
                      json={'decision': 'approve', 'target_status': 'active'})

    assert res.status_code == 409, res.text
    assert res.json()['detail']['code'] == 'compliance_incomplete'


def test_reactivating_a_published_product_with_the_fields_filled_succeeds(client, db_session, mandatory_template):
    product_id = _product(db_session, 'deprecated', 'organization')
    [field] = mandatory_template.fields
    compliance_templates_manager.replace_values(
        db_session, entity_type='data_product', entity_id=product_id,
        writes=[ComplianceValueWrite(field_id=field.id, value='7 years')], user_email='owner@example.com',
    )

    res = _change(client, product_id, 'active')

    assert res.status_code == 200, res.text
    assert _status(db_session, product_id) == 'active'


def test_reactivating_an_unpublished_product_is_not_checked(client, db_session, mandatory_template):
    # Not published, so becoming active publishes nothing; the publish routes check it later
    product_id = _product(db_session, 'deprecated', 'none')

    res = _change(client, product_id, 'active')

    assert res.status_code == 200, res.text


def test_retiring_a_published_product_is_not_checked(client, db_session, mandatory_template):
    product_id = _product(db_session, 'deprecated', 'organization')

    res = _change(client, product_id, 'retired')

    assert res.status_code == 200, res.text


def test_without_an_active_template_reactivation_is_not_blocked(client, db_session):
    product_id = _product(db_session, 'deprecated', 'organization')

    res = _change(client, product_id, 'active')

    assert res.status_code == 200, res.text
