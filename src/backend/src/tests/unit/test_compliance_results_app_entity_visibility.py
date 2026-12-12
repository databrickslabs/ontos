"""#1528 / #1639: run results on app entities are shown only to who may open them.

A row for a data product, data contract, domain or review is checked with the
read rule of the entity's own by-id route; compliance admins see every row. The
run's counts and score are over the rows shown.
"""
import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.common.compliance_result_visibility import AppEntityReadChecks, ViewerReadChecks
from src.common.features import FeatureAccessLevel
from src.db_models.compliance import CompliancePolicyDb, ComplianceResultDb, ComplianceRunDb
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_products import DataProductDb

ME = 'me@example.com'
OTHER = 'other@example.com'


def _user(email=ME):
    return SimpleNamespace(email=email, username=email, groups=[])


def _contracts_manager():
    from src.controller.data_contracts_manager import DataContractsManager

    return DataContractsManager(data_dir=Path('/tmp'))


def _entities(db):
    """Products and contracts: published, mine, another user's draft."""
    ids = {k: str(uuid.uuid4()) for k in (
        'p_active', 'p_my_draft', 'p_other_draft', 'c_active', 'c_my_draft', 'c_other_draft',
    )}
    db.add_all([
        DataProductDb(id=ids['p_active'], name='Orders', status='active'),
        DataProductDb(id=ids['p_my_draft'], name='Mine', status='draft', draft_owner_id=ME),
        DataProductDb(id=ids['p_other_draft'], name='Secret', status='draft',
                      draft_owner_id=OTHER),
        DataContractDb(id=ids['c_active'], name='Orders contract', version='1.0.0',
                       status='active', created_by=OTHER),
        DataContractDb(id=ids['c_my_draft'], name='My contract', version='0.1.0',
                       status='draft', created_by=ME, draft_owner_id=ME),
        DataContractDb(id=ids['c_other_draft'], name='Secret contract', version='0.1.0',
                       status='draft', created_by=OTHER, draft_owner_id=OTHER),
    ])
    db.flush()
    return ids


def _checks(db, *, sees_all=False, readable=('data-products', 'data-contracts', 'data-domains',
                                             'data-asset-reviews'), admin=(), user=None):
    return AppEntityReadChecks(
        db, user or _user(), sees_all=sees_all, readable_features=set(readable),
        admin_features=set(admin), contracts_manager=_contracts_manager(),
    )


def test_products_and_contracts_follow_their_by_id_read_rule(db_session):
    ids = _entities(db_session)
    checks = _checks(db_session)

    assert checks.can_read('data_product', ids['p_active'])
    assert checks.can_read('data_product', ids['p_my_draft'])
    assert not checks.can_read('data_product', ids['p_other_draft'])
    assert checks.can_read('data_contract', ids['c_active'])
    assert checks.can_read('data_contract', ids['c_my_draft'])
    assert not checks.can_read('data_contract', ids['c_other_draft'])


def test_a_feature_admin_reads_every_product_but_not_every_contract(db_session):
    ids = _entities(db_session)
    checks = _checks(db_session, admin=('data-products',))

    assert checks.can_read('data_product', ids['p_other_draft'])
    assert not checks.can_read('data_contract', ids['c_other_draft'])


def test_a_compliance_admin_reads_every_app_entity_result(db_session):
    ids = _entities(db_session)
    checks = _checks(db_session, sees_all=True, readable=())

    assert checks.can_read('data_product', ids['p_other_draft'])
    assert checks.can_read('data_contract', ids['c_other_draft'])
    assert checks.can_read('object', 'anything')


@pytest.mark.parametrize('object_type, feature', [
    ('data_product', 'data-products'), ('data_contract', 'data-contracts'),
    ('domain', 'data-domains'), ('review', 'data-asset-reviews'),
])
def test_without_read_access_to_the_feature_no_result_of_it_is_shown(
    db_session, object_type, feature,
):
    ids = _entities(db_session)
    entity_id = {'data_product': ids['p_active'], 'data_contract': ids['c_active']}.get(
        object_type, 'x')
    others = {'data-products', 'data-contracts', 'data-domains', 'data-asset-reviews'} - {feature}

    assert not _checks(db_session, readable=others).can_read(object_type, entity_id)
    assert _checks(db_session, readable=others | {feature}).can_read(object_type, entity_id)


def test_deleted_entities_and_types_without_a_read_rule_are_hidden(db_session):
    checks = _checks(db_session)

    assert not checks.can_read('data_product', str(uuid.uuid4()))
    assert not checks.can_read('data_contract', str(uuid.uuid4()))
    assert not checks.can_read('object', 'x')
    assert not checks.can_read('glossary_term', 'x')
    assert not checks.can_read('data_product', None)


def test_prepare_checks_each_type_in_one_batch(db_session):
    ids = _entities(db_session)
    checks = _checks(db_session)
    with patch('src.common.search_entity_visibility.readable_product_ids',
               return_value={ids['p_active']}) as products:
        checks.prepare([
            ('data_product', ids['p_active']), ('data_product', ids['p_other_draft']),
            ('domain', 'd1'), ('table', 'main.sales.orders'),
        ])
        assert checks.can_read('data_product', ids['p_active'])
        assert not checks.can_read('data_product', ids['p_other_draft'])

    assert products.call_count == 1
    assert sorted(products.call_args.args[1]) == sorted([ids['p_active'], ids['p_other_draft']])


def test_a_failing_read_check_hides_the_results_it_covers(db_session):
    ids = _entities(db_session)
    checks = _checks(db_session)
    with patch('src.common.search_entity_visibility.readable_product_ids',
               side_effect=RuntimeError('db down')):
        assert not checks.can_read('data_product', ids['p_active'])


def test_without_app_checks_no_app_entity_result_is_shown():
    assert not ViewerReadChecks(lambda: None).can_read('domain', 'd1')


# --- through the results route: rows, counts and score per viewer ---

def _run(db, ids):
    policy = CompliancePolicyDb(id=str(uuid.uuid4()), name='p', is_active=True, rule='x')
    run = ComplianceRunDb(id=str(uuid.uuid4()), policy_id=policy.id, status='succeeded',
                          success_count=2, failure_count=3, score=40.0, not_evaluated_count=0)
    db.add_all([policy, run])
    for object_type, object_id, name, passed in (
        ('data_product', ids['p_active'], 'Orders', True),
        ('data_product', ids['p_other_draft'], 'Secret', False),
        ('data_contract', ids['c_active'], 'Orders contract', True),
        ('data_contract', ids['c_other_draft'], 'Secret contract', False),
        ('domain', 'd1', 'Sales', False),
    ):
        db.add(ComplianceResultDb(
            id=str(uuid.uuid4()), run_id=run.id, object_type=object_type, object_id=object_id,
            object_name=name, passed=passed, message=f'about {name}',
            details_json=json.dumps({'note': f'details of {name}'}),
        ))
    db.flush()
    return run


def _auth(levels):
    auth = MagicMock()
    order = [FeatureAccessLevel.READ_ONLY, FeatureAccessLevel.READ_WRITE, FeatureAccessLevel.ADMIN]
    auth.has_permission.side_effect = lambda perms, feature, level: (
        feature in levels and order.index(levels[feature]) >= order.index(level)
    )
    return auth


def _results(db, run, levels, *, only_failed=False):
    from src.routes import compliance_routes

    request = SimpleNamespace(headers={}, app=SimpleNamespace(state=SimpleNamespace(
        data_contracts_manager=_contracts_manager(), notifications_manager=None,
    )))
    with patch('src.common.authorization.effective_permissions_for_request',
               return_value={'any': 'level'}):
        return asyncio.run(compliance_routes.get_run_results(
            run.id, request=request, db=db, current_user=_user(), only_failed=only_failed,
            offset=0, limit=500, auth_manager=_auth(levels), _=True,
        ))


READER = {'compliance': FeatureAccessLevel.READ_ONLY,
          'data-products': FeatureAccessLevel.READ_ONLY,
          'data-contracts': FeatureAccessLevel.READ_ONLY,
          'data-domains': FeatureAccessLevel.READ_ONLY}


def test_a_compliance_reader_gets_only_the_rows_they_can_open(db_session):
    ids = _entities(db_session)
    run = _run(db_session, ids)

    body = _results(db_session, run, READER)

    assert sorted(r['object_name'] for r in body['results']) == [
        'Orders', 'Orders contract', 'Sales',
    ]
    assert 'Secret' not in json.dumps(body, default=str)
    assert body['hidden_count'] == 2 and body['total'] == 3
    # Over the rows shown: 2 passed, 1 failed (not the stored 2 / 3 and 40.0)
    assert body['run']['success_count'] == 2 and body['run']['failure_count'] == 1
    assert body['run']['score'] == 66.67
    assert body['run']['coverage'] == {'evaluated': 3, 'not_evaluated': 0}
    assert body['run']['hidden_count'] == 2


def test_only_failed_counts_the_hidden_failures(db_session):
    ids = _entities(db_session)
    run = _run(db_session, ids)

    body = _results(db_session, run, READER, only_failed=True)

    assert [r['object_name'] for r in body['results']] == ['Sales']
    assert body['hidden_count'] == 2 and body['total'] == 1


def test_a_reader_without_domain_access_does_not_see_the_domain_row(db_session):
    ids = _entities(db_session)
    run = _run(db_session, ids)
    levels = {k: v for k, v in READER.items() if k != 'data-domains'}

    body = _results(db_session, run, levels)

    assert 'Sales' not in json.dumps(body, default=str)
    assert body['run']['score'] == 100.0  # two passes, no visible failure


def test_a_compliance_admin_gets_every_row_and_the_stored_score(db_session):
    ids = _entities(db_session)
    run = _run(db_session, ids)

    body = _results(db_session, run, {'compliance': FeatureAccessLevel.ADMIN})

    assert len(body['results']) == 5 and body['hidden_count'] == 0
    assert body['run']['score'] == 40.0
    assert (body['run']['success_count'], body['run']['failure_count']) == (2, 3)


def test_the_run_list_counts_match_the_results_page(db_session):
    from src.routes import compliance_routes

    ids = _entities(db_session)
    run = _run(db_session, ids)
    request = SimpleNamespace(headers={}, app=SimpleNamespace(state=SimpleNamespace(
        data_contracts_manager=_contracts_manager(), notifications_manager=None,
    )))
    with patch.object(compliance_routes.manager, 'get_policy', return_value=object()), \
            patch('src.common.authorization.effective_permissions_for_request',
                  return_value={'any': 'level'}):
        runs = asyncio.run(compliance_routes.list_runs(
            run.policy_id, request=request, db=db_session, current_user=_user(),
            auth_manager=_auth(READER), _=True,
        ))

    listed = next(r for r in runs if r['id'] == run.id)
    assert (listed['success_count'], listed['failure_count'], listed['score']) == (2, 1, 66.67)
    assert listed['hidden_count'] == 2


def test_large_batches_are_read_in_chunks(db_session):
    from src.common import compliance_result_visibility as visibility

    checks = _checks(db_session)
    ids = [str(uuid.uuid4()) for _ in range(5)]
    with patch.object(visibility, 'BATCH_SIZE', 2), \
            patch('src.common.search_entity_visibility.readable_product_ids',
                  side_effect=lambda db, chunk, *a: set(chunk[:1])) as products:
        checks.prepare([('data_product', i) for i in ids])

    assert [len(c.args[1]) for c in products.call_args_list] == [2, 2, 1]
    assert sum(checks.can_read('data_product', i) for i in ids) == 3


def test_the_counts_skip_the_rows_of_types_the_viewer_always_sees(db_session):
    ids = _entities(db_session)
    run = _run(db_session, ids)
    checks = ViewerReadChecks(lambda: None, _checks(db_session, admin=('data-products',)))

    only, except_ = checks.hideable_types()
    assert only is None
    assert except_ == ('data_product', 'domain', 'review')

    from src.repositories.compliance_repository import compliance_result_repo

    rows = compliance_result_repo.typed_result_rows(db_session, [run.id], only, except_)
    assert {r[1] for r in rows} == {'data_contract'}
    assert ViewerReadChecks(lambda: None, _checks(db_session, sees_all=True)).hideable_types()[0] \
        == ('catalog', 'schema', 'table', 'view', 'function', 'volume')
