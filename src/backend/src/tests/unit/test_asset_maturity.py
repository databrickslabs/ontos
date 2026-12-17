"""Maturity levels for table and view assets (#1316).

The asset entity dict combines the asset's Ontos fields with the column fields
of the Unity Catalog table it points to (one ``tables.get`` per evaluation).
When the table can't be read the UC fields stay absent and the gates that use
them say why with a code.
"""
import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from databricks.sdk.errors import NotFound, PermissionDenied, Unauthenticated
from databricks.sdk.service.catalog import (
    ColumnInfo, ForeignKeyConstraint, PrimaryKeyConstraint, TableConstraint, TableInfo,
)

from src.common.compliance_dsl import evaluate_rule_on_object
from src.controller.entity_dict_builder import (
    SNAPSHOT_UC_TABLE_UNKNOWN,
    UC_TABLE_FIELDS,
    UnsupportedMaturityAssetTypeError,
    build_asset_dict,
    snapshot_uc_table,
    uc_table_name,
    uc_table_readable,
)
from src.controller.maturity_evaluator import (
    MaturityEvaluator,
    _change_log_details,
    evaluate_asset_maturity_on_change,
)
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.data_domains import DataDomain
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.db_models.entity_relationships import EntityRelationshipDb
from src.db_models.maturity import MaturitySnapshotDb
from src.db_models.quality import QualityItemDb
from src.db_models.semantic_links import EntitySemanticLinkDb
from src.db_models.tags import EntityTagAssociationDb, TagDb, TagNamespaceDb
from src.models.process_workflows import EntityType
from src.repositories.maturity_repository import maturity_repo

FQN = 'main.sales.orders'


def _type(db, name):
    existing = db.query(AssetTypeDb).filter_by(name=name).first()
    if existing:
        return existing
    asset_type = AssetTypeDb(id=uuid.uuid4(), name=name)
    db.add(asset_type)
    db.flush()
    return asset_type


def _asset(db, type_name='Table', *, platform='databricks', location=FQN, **fields):
    asset = AssetDb(
        id=uuid.uuid4(), name=fields.pop('name', 'orders'),
        asset_type_id=_type(db, type_name).id, platform=platform, location=location,
        status='active', **fields,
    )
    db.add(asset)
    db.flush()
    return asset


def _table(columns):
    return TableInfo(full_name=FQN, columns=[
        ColumnInfo(name=name, comment=comment, type_text='string') for name, comment in columns
    ])


def _ws(table=None, error=None):
    ws = MagicMock()
    if error is not None:
        ws.tables.get.side_effect = error
    else:
        ws.tables.get.return_value = table
    return ws


def _level(db, order, name, rules, entity_type='Asset'):
    level = maturity_repo.create(db, name=name, level_order=order, entity_type=entity_type)
    for idx, rule in enumerate(rules):
        policy = CompliancePolicyDb(
            id=str(uuid.uuid4()), name=f'{name} gate {idx}', rule=rule, is_active=True,
        )
        db.add(policy)
        db.flush()
        maturity_repo.add_gate(db, maturity_level_id=level.id,
                               compliance_policy_id=policy.id, display_order=idx)
    db.flush()
    db.refresh(level)
    return level


# --- uc_table_name -----------------------------------------------------------

@pytest.mark.parametrize('platform,location,expected', [
    ('databricks', 'main.sales.orders', 'main.sales.orders'),
    ('Databricks', 'main.sales.orders', 'main.sales.orders'),
    ('Unity Catalog', 'main.sales.orders', 'main.sales.orders'),
    ('Snowflake', 'main.sales.orders', None),
    ('databricks', 'main.sales', None),
    ('databricks', 's3://bucket/path.parquet', None),
    ('databricks', None, None),
    (None, 'main.sales.orders', None),
])
def test_uc_table_name_needs_databricks_and_a_three_part_name(platform, location, expected):
    assert uc_table_name(platform, location) == expected


# --- build_asset_dict --------------------------------------------------------

def test_builder_has_the_asset_ontos_fields(db_session):
    expires = datetime.now(timezone.utc) + timedelta(days=30)
    asset = _asset(
        db_session, description='Orders placed in the shop',
        properties={'tier': 'gold', 'retention days': 30, 'source_path': FQN},
        certification_level=2, certification_expires_at=expires,
        certified_at=datetime.now(timezone.utc),
    )
    asset_id = str(asset.id)
    _assign_tag(db_session, asset_id, 'pii')
    role = BusinessRoleDb(id=uuid.uuid4(), name=f'Owner {uuid.uuid4().hex[:6]}')
    domain = DataDomain(id=str(uuid.uuid4()), name=f'Sales {uuid.uuid4().hex[:6]}',
                        created_by='admin@example.com')
    db_session.add_all([role, domain])
    db_session.flush()
    db_session.add_all([
        BusinessOwnerDb(object_type='asset', object_id=asset_id, user_email='a@example.com',
                        role_id=role.id, is_active=True),
        BusinessOwnerDb(object_type='asset', object_id=asset_id, user_email='gone@example.com',
                        role_id=role.id, is_active=False),
        EntityDomainAssociationDb(domain_id=domain.id, entity_type='asset',
                                  entity_id=asset_id, is_primary=True),
        EntityRelationshipDb(source_type='Table', source_id=asset_id,
                             target_type='BusinessTerm', target_id=str(uuid.uuid4()),
                             relationship_type='hasTerm'),
        EntitySemanticLinkDb(entity_type='asset', entity_id=asset_id,
                             iri='urn:glossary:order'),
        QualityItemDb(entity_type='asset', entity_id=asset_id, dimension='completeness',
                      source='manual', score_percent=99.0),
    ])
    db_session.flush()

    d = build_asset_dict(db_session, asset_id)

    assert d['entity_type'] == 'Asset' and d['asset_type'] == 'Table'
    assert d['id'] == asset_id and d['name'] == 'orders'
    assert d['has_description'] is True and d['status'] == 'active'
    assert d['owners'] == ['a@example.com'] and d['owner_count'] == 1 and d['has_owner']
    assert d['domain_id'] == domain.id and d['domain_name'] == domain.name
    assert d['domain_count'] == 1 and d['has_domain']
    assert d['certification_level'] == 2 and d['is_certified']
    assert d['effective_certification'] == 2
    assert d['certification_expires_at'] is not None and d['certified_at'] is not None
    assert d['is_certification_expired'] is False
    assert d['properties']['tier'] == 'gold' and d['property_count'] == 3
    # One level of property access in rules: obj.prop_tier
    assert d['prop_tier'] == 'gold' and 'prop_retention days' not in d
    # the semantic link (#970 concept) and the legacy hasTerm link each count once
    assert d['business_term_count'] == 2 and d['has_business_terms']
    assert d['semantic_link_count'] == 1 and d['has_semantic_links']
    assert d['tag_count'] == 1 and d['has_tags']
    assert d['quality_check_count'] == 1 and d['has_quality_checks']


def _assign_tag(db, asset_id, name, value=None):
    """An asset tag on the shared tag store (s4_asset_tags_shared_store)."""
    ns = TagNamespaceDb(name=f'gov-{uuid.uuid4().hex[:8]}')
    db.add(ns)
    db.flush()
    tag = TagDb(name=name, namespace_id=ns.id, status='active')
    db.add(tag)
    db.flush()
    db.add(EntityTagAssociationDb(
        tag_id=tag.id, entity_id=asset_id, entity_type='asset', assigned_value=value,
    ))
    db.flush()


def test_builder_reads_assigned_asset_tags(db_session):
    # Asset tags are on the shared store: one without a value, one with
    asset = _asset(db_session)
    _assign_tag(db_session, str(asset.id), 'pii')
    _assign_tag(db_session, str(asset.id), 'tier', 'gold')

    d = build_asset_dict(db_session, str(asset.id))

    assert d['tags']['tier'] == 'gold' and d['tags']['pii'] is True
    assert d['tag_count'] == 2 and d['has_tags']
    assert evaluate_rule_on_object("ASSERT HAS_TAG('tier')", d)[0] is True
    assert evaluate_rule_on_object("ASSERT HAS_TAG('pii')", d)[0] is True
    assert evaluate_rule_on_object("ASSERT HAS_TAG('missing')", d)[0] is False


def test_builder_without_owner_domain_or_certification(db_session):
    asset = _asset(db_session, platform=None, location=None,
                   certification_expires_at=datetime.now(timezone.utc) - timedelta(days=1))

    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=lambda: _ws())

    assert d['has_owner'] is False and d['owner'] == '' and d['owners'] == []
    assert d['has_domain'] is False and d['domain_id'] == '' and d['domain_name'] == ''
    assert d['platform'] == '' and d['location'] == ''
    assert d['certification_level'] == 0 and d['is_certified'] is False
    assert d['is_certification_expired'] is True
    assert d['has_description'] is False and d['property_count'] == 0
    # Not UC-backed: no table read, no UC fields, no status
    assert d['uc_table_name'] is None and d['uc_table_status'] is None
    assert not UC_TABLE_FIELDS & d.keys()


def test_builder_merges_the_uc_table_column_fields(db_session):
    asset = _asset(db_session)
    ws = _ws(_table([('id', 'Order id'), ('amount', None)]))

    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=lambda: ws)

    ws.tables.get.assert_called_once_with(full_name=FQN)
    assert d['uc_table_status'] == 'read' and d['uc_fields_available'] is True
    assert d['column_count'] == 2 and d['columns_without_comment_count'] == 1
    assert d['column_comment_ratio'] == 0.5
    assert [c['name'] for c in d['columns']] == ['id', 'amount']


def test_builder_merges_the_uc_table_key_column_fields(db_session):
    asset = _asset(db_session)
    table = _table([('id', None), ('customer_id', 'Customer id')])
    table.table_constraints = [
        TableConstraint(
            primary_key_constraint=PrimaryKeyConstraint(name='pk', child_columns=['id'])),
        TableConstraint(foreign_key_constraint=ForeignKeyConstraint(
            name='fk', child_columns=['customer_id'],
            parent_table='main.sales.customers', parent_columns=['id'])),
    ]
    ws = _ws(table)

    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=lambda: ws)

    ws.tables.get.assert_called_once_with(full_name=FQN)
    assert d['primary_key_columns'] == ['id']
    assert d['foreign_key_columns'] == ['customer_id']
    assert d['primary_key_columns_without_comment_count'] == 1
    assert d['foreign_key_columns_without_comment_count'] == 0
    # A maturity gate reads one of the key fields
    assert evaluate_rule_on_object(
        'ASSERT obj.primary_key_columns_without_comment_count = 0', d)[0] is False


@pytest.mark.parametrize('error,status', [
    (NotFound('Table does not exist: main.sales.orders'), 'unreadable'),
    (PermissionDenied('User does not have SELECT on secret_catalog'), 'unreadable'),
    (Unauthenticated('Token expired'), 'unauthenticated'),
    (RuntimeError('connection reset by 10.0.0.12'), 'read_failed'),
])
def test_unreadable_table_leaves_uc_fields_absent(db_session, error, status):
    asset = _asset(db_session)

    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=lambda: _ws(error=error))

    assert d['uc_table_status'] == status and d['uc_fields_available'] is False
    assert not UC_TABLE_FIELDS & d.keys()
    # The exception text isn't kept anywhere in the dict
    assert str(error) not in json.dumps(d, default=str)


@pytest.mark.parametrize('provider', [None, lambda: None])
def test_no_workspace_client_leaves_uc_fields_absent(db_session, provider):
    asset = _asset(db_session)

    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=provider)

    assert d['uc_table_status'] == 'client_unavailable'
    assert not UC_TABLE_FIELDS & d.keys()


def test_uc_table_readable_is_true_only_when_the_table_reads(db_session):
    asset = _asset(db_session)

    assert uc_table_readable(asset, lambda: _ws(_table([]))) is True
    assert uc_table_readable(asset, lambda: _ws(error=PermissionDenied('no grant'))) is False
    assert uc_table_readable(asset, lambda: _ws(error=NotFound('gone'))) is False
    assert uc_table_readable(asset, lambda: _ws(error=RuntimeError('timeout'))) is False
    assert uc_table_readable(asset, None) is False

    def no_token():
        raise RuntimeError('no user token')

    assert uc_table_readable(asset, no_token) is False


def test_uc_table_readable_without_a_uc_table_needs_no_client(db_session):
    asset = _asset(db_session, platform='Snowflake')
    ws = _ws(error=PermissionDenied('no grant'))

    assert uc_table_readable(asset, lambda: ws) is True
    ws.tables.get.assert_not_called()


def test_snapshot_uc_table_reads_the_table_its_gates_recorded():
    recorded = json.dumps([{'gate_id': 'g1', 'uc_table_name': 'main.sales.orders'}])
    no_table = json.dumps([{'gate_id': 'g1', 'uc_table_name': None}])

    assert snapshot_uc_table(recorded, None) == 'main.sales.orders'
    assert snapshot_uc_table(recorded, 'main.sales.refunds') == 'main.sales.orders'
    assert snapshot_uc_table(no_table, 'main.sales.orders') is None
    # Nothing recorded (no gates): the table the asset points to now
    assert snapshot_uc_table('[]', 'main.sales.orders') == 'main.sales.orders'
    assert snapshot_uc_table(None, None) is None
    # Fails closed on what it can't read
    for bad in ('not json', '{}', json.dumps([{'uc_table_name': 3}])):
        assert snapshot_uc_table(bad, None) is SNAPSHOT_UC_TABLE_UNKNOWN


def test_an_asset_change_row_records_no_level():
    assert _change_log_details('Asset', 1, 2) is None
    assert _change_log_details('DataProduct', 1, 2) == {
        'from_maturity_level': 1, 'to_maturity_level': 2,
    }


def test_workspace_client_that_fails_to_build_is_unavailable(db_session):
    asset = _asset(db_session)

    def broken():
        raise RuntimeError('no credentials')

    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=broken)

    assert d['uc_table_status'] == 'client_unavailable'


@pytest.mark.parametrize('type_name', ['Dashboard', 'Column', 'Business Term'])
def test_other_asset_types_are_refused_with_a_code(db_session, type_name):
    asset = _asset(db_session, type_name)

    with pytest.raises(UnsupportedMaturityAssetTypeError) as exc:
        build_asset_dict(db_session, str(asset.id))

    assert exc.value.code == 'maturity_asset_type_unsupported'
    assert exc.value.params == {'assetType': type_name}


def test_unknown_or_malformed_asset_id_is_not_found(db_session):
    assert build_asset_dict(db_session, str(uuid.uuid4())) is None
    assert build_asset_dict(db_session, 'not-a-uuid') is None


# --- evaluation --------------------------------------------------------------

def test_gates_are_evaluated_on_a_view_asset(db_session):
    asset = _asset(db_session, 'View', description='All orders')
    _level(db_session, 1, 'Described', ['ASSERT obj.has_description = True'])
    _level(db_session, 2, 'Documented columns', ['ASSERT obj.column_comment_ratio >= 0.8'])
    _level(db_session, 3, 'Certified', ['ASSERT obj.is_certified = True'])
    ws = _ws(_table([('id', 'Order id'), ('amount', 'Amount')]))

    report = MaturityEvaluator(ws).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=False,
    )

    assert report.achieved_level_order == 2 and report.achieved_level_name == 'Documented columns'
    assert [lv.achieved for lv in report.levels] == [True, True, False]
    assert report.notices == []
    assert report.levels[2].gates[0].message_code is None


def test_shared_all_levels_do_not_apply_to_assets(db_session):
    asset = _asset(db_session)
    _level(db_session, 1, 'Has contract', ['ASSERT obj.has_contract = True'], entity_type='all')
    _level(db_session, 1, 'Described', ['ASSERT obj.name != \'\''])

    report = MaturityEvaluator(_ws(_table([]))).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=False,
    )

    assert [lv.level_name for lv in report.levels] == ['Described']
    assert report.total_levels == 1 and report.achieved_level_order == 1
    # Products keep seeing the shared levels
    names = [lv.name for lv in maturity_repo.get_all_ordered(db_session, entity_type='DataProduct')]
    assert names == ['Has contract']


def test_gate_on_uc_fields_says_the_table_could_not_be_read(db_session):
    asset = _asset(db_session)
    _level(db_session, 1, 'Owned', ['ASSERT obj.name != \'\''])
    _level(db_session, 2, 'Documented', [
        'ASSERT obj.column_count > 0',
        'ASSERT obj.has_owner = True',
    ])
    error = PermissionDenied('User lacks USE CATALOG on main')

    report = MaturityEvaluator(_ws(error=error)).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=False,
    )

    # Owned (no UC field) passes; the level with the UC gate and the failing owner gate
    # is a certain failure, so the result is kept, with the UC gate's code
    assert report.achieved_level_order == 1
    uc_gate, owner_gate = report.levels[1].gates
    assert uc_gate.message_code == 'maturity_uc_table_unreadable'
    assert owner_gate.passed is False and owner_gate.message_code is None
    assert [n.code for n in report.notices] == ['maturity_uc_table_unreadable']
    assert report.notices[0].params == {'tableName': FQN}
    assert str(error) not in report.model_dump_json()
    # Nothing is stored from a read that failed (see the tests below)
    assert db_session.query(MaturitySnapshotDb).filter_by(entity_id=str(asset.id)).count() == 0


# --- a UC read failure never lowers the stored level -------------------------

def _ladder_with_a_uc_gate(db):
    _level(db, 1, 'Named', ["ASSERT obj.name != ''"])
    _level(db, 2, 'Has columns', ['ASSERT obj.column_count > 0'])


@pytest.mark.parametrize('error', [
    PermissionDenied('User does not have SELECT on main.sales.orders'),
    NotFound('Table does not exist'),
    RuntimeError('connection reset by 10.0.0.12'),
])
def test_uc_read_failure_keeps_the_stored_level(db_session, error):
    asset = _asset(db_session)
    _ladder_with_a_uc_gate(db_session)
    eid = str(asset.id)

    with patch('src.common.workflow_triggers.TriggerRegistry') as registry:
        MaturityEvaluator(_ws(_table([('id', 'Order id')]))).evaluate(
            db_session, entity_type='Asset', entity_id=eid, persist=True,
        )
        events_before = registry.return_value.on_maturity_change.call_count

        report = MaturityEvaluator(_ws(error=error)).evaluate(
            db_session, entity_type='Asset', entity_id=eid, persist=True,
        )

        assert registry.return_value.on_maturity_change.call_count == events_before

    # The response holds only the certain level (the stored level 2 came from another UC
    # read) and says why the fields are missing and that the level may be higher
    assert report.achieved_level_order == 1 and report.achieved_level_name == 'Named'
    assert [lv.level_order for lv in report.levels] == [1] and report.stored is False
    assert report.notices[0].code.startswith('maturity_uc_table_')
    assert report.notices[1].code == 'maturity_level_partial'
    assert report.notices[1].params == {'tableName': FQN}
    # No snapshot, no event: the history still ends at level 2
    snapshots = db_session.query(MaturitySnapshotDb).filter_by(entity_id=eid).all()
    assert [s.achieved_level_order for s in snapshots] == [2]


def test_uc_read_failure_before_any_level_stores_only_the_certain_part(db_session):
    asset = _asset(db_session)
    _ladder_with_a_uc_gate(db_session)

    with patch('src.common.workflow_triggers.TriggerRegistry') as registry:
        report = MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
        )

    # Level 1 doesn't use UC fields: a certain rise from nothing, so it is stored and fires
    assert report.achieved_level_order == 1
    snapshots = db_session.query(MaturitySnapshotDb).filter_by(entity_id=str(asset.id)).all()
    assert [s.achieved_level_order for s in snapshots] == [1]
    assert registry.return_value.on_maturity_change.called


def test_level_is_stored_again_once_the_table_reads(db_session):
    asset = _asset(db_session)
    _ladder_with_a_uc_gate(db_session)
    eid = str(asset.id)
    MaturityEvaluator(_ws(_table([('id', 'Order id')]))).evaluate(
        db_session, entity_type='Asset', entity_id=eid, persist=True,
    )
    MaturityEvaluator(_ws(error=RuntimeError('timeout'))).evaluate(
        db_session, entity_type='Asset', entity_id=eid, persist=True,
    )

    report = MaturityEvaluator(_ws(_table([('id', 'Order id')]))).evaluate(
        db_session, entity_type='Asset', entity_id=eid, persist=True,
    )

    assert report.achieved_level_order == 2 and report.notices == []
    snapshots = db_session.query(MaturitySnapshotDb).filter_by(entity_id=eid).all()
    assert [s.achieved_level_order for s in snapshots] == [2, 2]


def test_uc_read_failure_still_stores_a_drop_that_needs_no_uc_field(db_session):
    asset = _asset(db_session, description='Orders placed in the store')
    _level(db_session, 1, 'Named', ["ASSERT obj.name != ''"])
    _level(db_session, 2, 'Described', [
        'ASSERT obj.column_count > 0',
        'ASSERT obj.has_description = True',
    ])
    eid = str(asset.id)

    with patch('src.common.workflow_triggers.TriggerRegistry') as registry:
        MaturityEvaluator(_ws(_table([('id', 'Order id')]))).evaluate(
            db_session, entity_type='Asset', entity_id=eid, persist=True,
        )
        events_before = registry.return_value.on_maturity_change.call_count
        asset.description = None
        db_session.flush()

        report = MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
            db_session, entity_type='Asset', entity_id=eid, persist=True,
        )

        # Level 2 fails without a description, whatever the table holds
        assert registry.return_value.on_maturity_change.call_count == events_before + 1

    assert report.achieved_level_order == 1 and report.achieved_level_name == 'Named'
    snapshots = db_session.query(MaturitySnapshotDb).filter_by(entity_id=eid).all()
    assert sorted(s.achieved_level_order for s in snapshots) == [1, 2]


def test_optional_uc_gate_does_not_hold_the_level(db_session):
    asset = _asset(db_session)
    level = _level(db_session, 1, 'Named', ["ASSERT obj.name != ''"])
    policy = CompliancePolicyDb(
        id=str(uuid.uuid4()), name='Has columns', rule='ASSERT obj.column_count > 0',
        is_active=True,
    )
    db_session.add(policy)
    db_session.flush()
    maturity_repo.add_gate(db_session, maturity_level_id=level.id,
                           compliance_policy_id=policy.id, required=False, display_order=1)
    db_session.flush()
    db_session.refresh(level)

    report = MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
    )

    # An optional gate doesn't decide the level, so the read failure changes nothing
    assert report.achieved_level_order == 1
    assert report.levels[0].gates[1].message_code == 'maturity_uc_table_unreadable'
    snapshots = db_session.query(MaturitySnapshotDb).filter_by(entity_id=str(asset.id)).all()
    assert [s.achieved_level_order for s in snapshots] == [1]


def test_asset_level_change_fires_on_maturity_change_as_table(db_session):
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ['ASSERT obj.name != \'\''])

    with patch('src.common.workflow_triggers.TriggerRegistry') as registry:
        MaturityEvaluator(_ws(_table([]))).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
            evaluated_by='owner@example.com',
        )

    kwargs = registry.return_value.on_maturity_change.call_args.kwargs
    assert kwargs['entity_type'] == EntityType.TABLE
    # Same convention as the self-service table events: the UC full name
    assert kwargs['entity_id'] == FQN
    assert kwargs['entity_data']['asset_id'] == str(asset.id)
    assert kwargs['from_level'] is None and kwargs['to_level'] == 1
    assert kwargs['entity_data']['uc_table_name'] == FQN
    assert kwargs['user_email'] == 'owner@example.com'


def test_asset_without_uc_name_fires_with_the_asset_id(db_session):
    asset = _asset(db_session, 'View', platform=None, location=None)
    _level(db_session, 1, 'Named', ['ASSERT obj.name != \'\''])

    with patch('src.common.workflow_triggers.TriggerRegistry') as registry:
        MaturityEvaluator(_ws()).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
        )

    kwargs = registry.return_value.on_maturity_change.call_args.kwargs
    assert kwargs['entity_type'] == EntityType.VIEW
    assert kwargs['entity_id'] == str(asset.id)
    assert kwargs['entity_data']['asset_id'] == str(asset.id)
    assert kwargs['entity_data']['uc_table_name'] is None


def test_unreadable_table_still_fires_with_its_uc_name(db_session):
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ['ASSERT obj.name != \'\''])

    with patch('src.common.workflow_triggers.TriggerRegistry') as registry:
        MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
        )

    assert registry.return_value.on_maturity_change.call_args.kwargs['entity_id'] == FQN


# --- gate errors -------------------------------------------------------------

SECRET = 'LENGTH expects 1 argument'


@pytest.mark.parametrize('rule', [
    'ASSERT LENGTH(obj.name, obj.status) > 0',  # raises while it is evaluated
    'ASSERT obj.name ==== (',  # can't be parsed
    'obj.name != ""',  # no ASSERT
])
def test_gate_error_is_coded_and_keeps_the_exception_out(db_session, rule, caplog):
    asset = _asset(db_session)
    _level(db_session, 1, 'Broken', [rule])

    with caplog.at_level('ERROR', logger='src.controller.maturity_evaluator'):
        report = MaturityEvaluator(_ws(_table([]))).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
        )

    gate = report.levels[0].gates[0]
    assert gate.passed is False
    assert gate.message_code == 'maturity_gate_error'
    assert gate.message_params == {'gateName': 'Broken gate 0'}
    assert gate.message == 'Gate Broken gate 0 could not be evaluated.'
    assert report.achieved_level_order is None
    snapshot = db_session.query(MaturitySnapshotDb).filter_by(entity_id=str(asset.id)).one()
    stored = json.loads(snapshot.gate_results_json)[0]
    assert stored['message_code'] == 'maturity_gate_error'
    assert stored['message_params'] == {'gateName': 'Broken gate 0'}
    for text in (snapshot.gate_results_json, report.model_dump_json()):
        assert SECRET not in text and 'DSL evaluation error' not in text
        assert 'Evaluation error' not in text and 'Unexpected token' not in text
    # The error is in the server log
    assert any('could not be evaluated: ' in r.getMessage() for r in caplog.records)


def test_gate_error_on_a_product_is_coded_too(db_session):
    from src.db_models.data_products import DataProductDb

    product_id = str(uuid.uuid4())
    db_session.add(DataProductDb(id=product_id, name='p', status='draft',
                                 version_family_id=product_id))
    db_session.flush()
    _level(db_session, 1, 'Broken', ['ASSERT LENGTH(obj.name, obj.status) > 0'],
           entity_type='DataProduct')

    report = MaturityEvaluator(_ws()).evaluate(
        db_session, entity_type='DataProduct', entity_id=product_id, persist=False,
    )

    gate = report.levels[0].gates[0]
    assert gate.message_code == 'maturity_gate_error' and SECRET not in (gate.message or '')


def test_a_failed_assertion_keeps_its_message(db_session):
    asset = _asset(db_session)
    _level(db_session, 1, 'Certified', ['ASSERT obj.is_certified = True'])

    report = MaturityEvaluator(_ws(_table([]))).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=False,
    )

    gate = report.levels[0].gates[0]
    assert gate.message == 'Assertion failed: obj.is_certified = True'
    assert gate.message_code is None


def test_a_failed_gate_carries_its_policy_failure_message(db_session):
    asset = _asset(db_session, description='x' * 60)
    level = _level(db_session, 1, 'Documented', [
        'ASSERT LENGTH(obj.description) >= 50', 'ASSERT obj.is_certified = True',
    ])
    for gate in level.gates:
        gate.compliance_policy.failure_message = f'Missing: {gate.compliance_policy.name}'
    db_session.flush()

    report = MaturityEvaluator(_ws(_table([]))).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=False,
    )

    passed, failed = report.levels[0].gates
    assert passed.passed and passed.failure_message is None
    assert not failed.passed
    assert failed.failure_message == 'Missing: Documented gate 1'
    assert failed.message == 'Assertion failed: obj.is_certified = True'


# --- snapshot counts per entity type -------------------------------------------

def _snapshot(db, entity_type, order):
    maturity_repo.create_snapshot(
        db, entity_type=entity_type, entity_id=str(uuid.uuid4()),
        achieved_level_order=order, achieved_level_name='x',
    )


def test_asset_snapshots_do_not_count_for_product_or_shared_levels(db_session):
    _snapshot(db_session, 'Asset', 2)

    assert maturity_repo.count_snapshots_for_level(db_session, 2, 'Asset') == 1
    assert maturity_repo.count_snapshots_for_level(db_session, 2, 'DataProduct') == 0
    assert maturity_repo.count_snapshots_for_level(db_session, 2, 'DataContract') == 0
    assert maturity_repo.count_snapshots_for_level(db_session, 2, 'all') == 0


def test_product_and_contract_snapshots_do_not_count_for_asset_levels(db_session):
    _snapshot(db_session, 'DataProduct', 3)
    _snapshot(db_session, 'DataContract', 3)

    assert maturity_repo.count_snapshots_for_level(db_session, 3, 'Asset') == 0
    assert maturity_repo.count_snapshots_for_level(db_session, 3, 'DataProduct') == 1
    assert maturity_repo.count_snapshots_for_level(db_session, 3, 'DataContract') == 1
    # A shared level covers products and contracts
    assert maturity_repo.count_snapshots_for_level(db_session, 3, 'all') == 2
    assert maturity_repo.count_snapshots_for_level(db_session, 4, 'all') == 0


def test_unsupported_asset_type_propagates_from_the_evaluator(db_session):
    asset = _asset(db_session, 'Dashboard', platform=None, location=None)

    with pytest.raises(UnsupportedMaturityAssetTypeError):
        MaturityEvaluator(_ws()).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id),
        )


# --- on change -----------------------------------------------------------------

@pytest.fixture
def same_session(db_session):
    """``get_db_session`` yields the test session (the on-change task opens its own)."""
    from contextlib import contextmanager

    @contextmanager
    def _session():
        yield db_session

    with patch('src.common.database.get_db_session', _session):
        yield db_session


def test_on_change_skips_without_asset_levels(same_session):
    asset = _asset(same_session)
    ws = _ws(_table([]))

    assert evaluate_asset_maturity_on_change(str(asset.id), workspace_client=ws) is None
    ws.tables.get.assert_not_called()


def test_on_change_skips_other_asset_types(same_session):
    asset = _asset(same_session, 'Dashboard')
    _level(same_session, 1, 'Named', ['ASSERT obj.name != \'\''])

    assert evaluate_asset_maturity_on_change(str(asset.id), workspace_client=_ws()) is None


def test_on_change_evaluates_and_stores_a_snapshot(same_session):
    asset = _asset(same_session)
    _level(same_session, 1, 'Named', ['ASSERT obj.name != \'\''])

    report = evaluate_asset_maturity_on_change(
        str(asset.id), evaluated_by='me@example.com', workspace_client=_ws(_table([])),
    )

    assert report.achieved_level_order == 1
    snapshot = same_session.query(MaturitySnapshotDb).filter_by(entity_id=str(asset.id)).one()
    assert snapshot.entity_type == 'Asset' and snapshot.evaluated_by == 'me@example.com'


def test_on_change_never_raises(same_session):
    with patch('src.controller.maturity_evaluator.maturity_repo.get_all_ordered',
               side_effect=RuntimeError('db down')):
        assert evaluate_asset_maturity_on_change(str(uuid.uuid4())) is None


# --- review fixes (#1352 review) ----------------------------------------------

def test_asset_without_owner_fails_an_owner_not_empty_gate(db_session):
    # A missing owner must read as '' so ``!= ''`` fails (None != '' is true in the DSL)
    asset = _asset(db_session)
    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=lambda: _ws())

    assert evaluate_rule_on_object("ASSERT obj.owner != ''", d)[0] is False
    assert evaluate_rule_on_object("ASSERT obj.domain_name != ''", d)[0] is False
    assert evaluate_rule_on_object("ASSERT obj.location != ''", d)[0] is True


def test_asset_without_description_fails_a_description_not_empty_gate(db_session):
    # Every nullable text column reads as '' (None != '' is true in the DSL)
    asset = _asset(db_session)
    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=lambda: _ws())

    for key in ('description', 'certified_by', 'certification_notes', 'created_by'):
        assert d[key] == '', key
        assert evaluate_rule_on_object(f"ASSERT obj.{key} != ''", d)[0] is False, key
    assert d['has_certified_at'] is False and d['has_certification_expires_at'] is False
    assert evaluate_rule_on_object('ASSERT obj.has_certified_at = True', d)[0] is False


def test_certification_dates_are_tested_with_has_fields(db_session):
    now = datetime.now(timezone.utc)
    asset = _asset(db_session, description='Orders', certified_by='a@example.com',
                   certified_at=now, certification_expires_at=now + timedelta(days=1))
    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=lambda: _ws())

    assert d['description'] == 'Orders' and d['certified_by'] == 'a@example.com'
    assert d['has_certified_at'] is True and d['has_certification_expires_at'] is True
    assert evaluate_rule_on_object("ASSERT obj.description != ''", d)[0] is True


def test_custom_property_presence_is_has_prop(db_session):
    asset = _asset(db_session, properties={'tier': 'gold', 'empty': ''})
    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=lambda: _ws())

    assert d['has_prop_tier'] is True and d['prop_tier'] == 'gold'
    assert d['has_prop_empty'] is False
    assert evaluate_rule_on_object("ASSERT obj.has_prop_tier = True", d)[0] is True
    assert evaluate_rule_on_object("ASSERT obj.has_prop_missing = True", d)[0] is False


def test_metric_view_assets_are_evaluated_like_tables(db_session):
    asset = _asset(db_session, 'Metric View')
    d = build_asset_dict(db_session, str(asset.id), get_workspace_client=lambda: _ws())

    assert d['entity_type'] == 'Asset' and d['asset_type'] == 'Metric View'


def test_unreadable_table_keeps_the_certain_part_of_the_ladder(db_session):
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ["ASSERT obj.name != ''"])
    _level(db_session, 2, 'Documented', ['ASSERT obj.column_count > 0'])

    report = MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=False,
    )

    # Level 1 doesn't use UC fields and rises above nothing stored: a certain rise.
    # Level 2 needs the table, so only level 1 is reported.
    assert report.achieved_level_order == 1 and len(report.levels) == 1
    assert report.gates_total == 1 and report.gates_passed == 1
    assert [n.code for n in report.notices] == [
        'maturity_uc_table_unreadable', 'maturity_level_partial',
    ]


def test_unreadable_table_still_stores_a_certain_rise(db_session):
    asset = _asset(db_session, description=None)
    _level(db_session, 1, 'Named', ["ASSERT obj.name != ''"])
    _level(db_session, 2, 'Described', ['ASSERT obj.has_description = True'])
    _level(db_session, 3, 'Documented columns', ['ASSERT obj.column_count > 0'])
    evaluator_ok = MaturityEvaluator(_ws(_table([('id', 'Order id')])))
    first = evaluator_ok.evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
    )
    assert first.achieved_level_order == 1

    # The description is added, and the table can no longer be read
    asset.description = 'Orders'
    db_session.flush()
    report = MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
    )

    # Level 2 passes on a field the table doesn't provide: a certain rise, stored
    assert report.achieved_level_order == 2
    assert [lv.level_order for lv in report.levels] == [1, 2]
    snapshots = db_session.query(MaturitySnapshotDb).filter_by(entity_id=str(asset.id)).all()
    assert sorted(s.achieved_level_order for s in snapshots) == [1, 2]


def test_uc_read_failure_stores_a_certain_drop_to_no_level(db_session):
    asset = _asset(db_session, description='Orders')
    _level(db_session, 1, 'Described', [
        'ASSERT obj.has_description = True',
        'ASSERT obj.column_count > 0',
    ])
    _level(db_session, 2, 'Trusted', ['ASSERT obj.column_count > 0'])
    eid = str(asset.id)
    MaturityEvaluator(_ws(_table([('id', 'Order id')]))).evaluate(
        db_session, entity_type='Asset', entity_id=eid, persist=True,
    )
    asset.description = None
    db_session.flush()

    with patch('src.common.workflow_triggers.TriggerRegistry') as registry:
        report = MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
            db_session, entity_type='Asset', entity_id=eid, persist=True,
        )

    # Level 1 certainly fails on has_description, so the level is none, whatever the table holds
    assert report.achieved_level_order is None
    assert len(report.levels) == 1
    snapshots = db_session.query(MaturitySnapshotDb).filter_by(entity_id=eid).order_by(
        MaturitySnapshotDb.evaluated_at).all()
    assert [s.achieved_level_order for s in snapshots] == [2, None]
    kwargs = registry.return_value.on_maturity_change.call_args.kwargs
    assert kwargs['from_level'] == 2 and kwargs['to_level'] is None


def test_unreadable_table_reports_the_certain_level_below_the_stored_one(db_session):
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ["ASSERT obj.name != ''"])
    _level(db_session, 2, 'Has columns', ['ASSERT obj.column_count > 0'])
    eid = str(asset.id)
    # Another reader's UC read stored level 2
    MaturityEvaluator(_ws(_table([('id', 'Order id')]))).evaluate(
        db_session, entity_type='Asset', entity_id=eid, persist=True,
    )

    report = MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
        db_session, entity_type='Asset', entity_id=eid, persist=False,
    )

    # A reader who can't read the table doesn't get the stored level 2 or its gates
    assert report.achieved_level_order == 1 and report.achieved_level_name == 'Named'
    assert [lv.level_order for lv in report.levels] == [1]
    assert report.gates_total == 1 and report.gates_passed == 1
    assert 'Has columns' not in report.model_dump_json()
    assert [n.code for n in report.notices] == [
        'maturity_uc_table_unreadable', 'maturity_level_partial',
    ]


def test_unreadable_table_without_a_certain_level_reports_none(db_session):
    asset = _asset(db_session)
    _level(db_session, 1, 'Has columns', ['ASSERT obj.column_count > 0'])
    eid = str(asset.id)
    MaturityEvaluator(_ws(_table([('id', 'Order id')]))).evaluate(
        db_session, entity_type='Asset', entity_id=eid, persist=True,
    )

    report = MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
        db_session, entity_type='Asset', entity_id=eid, persist=True,
    )

    assert report.achieved_level_order is None and report.achieved_level_name is None
    assert report.levels == [] and report.gates_total == 0 and report.gates_passed == 0
    assert report.stored is False
    snapshots = db_session.query(MaturitySnapshotDb).filter_by(entity_id=eid).all()
    assert [s.achieved_level_order for s in snapshots] == [1]


def test_a_computed_report_never_reads_the_stored_snapshot(db_session):
    asset = _asset(db_session)
    _ladder_with_a_uc_gate(db_session)
    MaturityEvaluator(_ws(_table([('id', 'Order id')]))).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
    )

    with patch.object(maturity_repo, 'get_latest_snapshot') as latest:
        MaturityEvaluator(_ws(error=PermissionDenied('no grant'))).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id), persist=False,
        )

    latest.assert_not_called()


def test_row_lock_is_taken_after_the_uc_read_and_before_the_snapshot_read(db_session):
    # The FOR UPDATE must not span the UC round trip, and must cover the previous-level read
    from src.controller import maturity_evaluator as module

    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ["ASSERT obj.name != ''"])
    calls = []
    ws = _ws()
    ws.tables.get.side_effect = lambda **kw: calls.append('uc') or _table([])
    real_lock, real_latest = module._lock_asset_row, maturity_repo.get_latest_snapshot

    def lock(db, asset_id):
        calls.append('lock')
        real_lock(db, asset_id)

    def latest(*args, **kwargs):
        calls.append('snapshot')
        return real_latest(*args, **kwargs)

    with patch.object(module, '_lock_asset_row', lock), \
            patch.object(maturity_repo, 'get_latest_snapshot', latest):
        MaturityEvaluator(ws).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
        )
        assert calls == ['uc', 'lock', 'snapshot']

        calls.clear()
        MaturityEvaluator(ws).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id), persist=False,
        )
        assert 'lock' not in calls


def test_uc_gates_of_the_blocker_level_are_marked_not_evaluated(db_session):
    # ``column_count != 5`` passes on a missing field (None != 5): it must not show as passed
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ["ASSERT obj.name != ''"])
    _level(db_session, 2, 'Documented', [
        'ASSERT obj.column_count != 5',
        'ASSERT obj.has_owner = True',
    ])

    report = MaturityEvaluator(_ws(error=NotFound('gone'))).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=True,
    )

    assert report.achieved_level_order == 1
    named_gate = report.levels[0].gates[0]
    uc_gate, owner_gate = report.levels[1].gates
    assert named_gate.evaluated is True and named_gate.passed is True
    assert uc_gate.evaluated is False and uc_gate.passed is False
    assert uc_gate.message_code == 'maturity_uc_table_unreadable'
    assert owner_gate.evaluated is True and owner_gate.passed is False
    assert report.gates_passed == 1 and report.gates_total == 3
    snapshot = db_session.query(MaturitySnapshotDb).filter_by(entity_id=str(asset.id)).one()
    stored = {g['policy_name']: g for g in json.loads(snapshot.gate_results_json)}
    assert stored[uc_gate.policy_name]['evaluated'] is False
    assert 'evaluated' not in stored[owner_gate.policy_name]


def test_report_says_whether_it_was_stored(db_session):
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ["ASSERT obj.name != ''"])
    _level(db_session, 2, 'Has columns', ['ASSERT obj.column_count > 0'])

    def run(ws, persist):
        return MaturityEvaluator(ws).evaluate(
            db_session, entity_type='Asset', entity_id=str(asset.id), persist=persist,
        )

    assert run(_ws(_table([('id', 'Id')])), False).stored is False
    assert run(_ws(_table([('id', 'Id')])), True).stored is True
    # An unreadable table keeps the stored level, stores nothing and reports the certain level
    kept = run(_ws(error=NotFound('gone')), True)
    assert kept.achieved_level_order == 1 and kept.stored is False


def test_evaluator_reads_the_table_with_the_given_run_identity(db_session):
    from src.common.run_identity import RunIdentity

    asset = _asset(db_session)
    _level(db_session, 1, 'Has columns', ['ASSERT obj.column_count > 0'])
    user_ws, app_ws = _ws(_table([('id', 'Id')])), _ws(error=PermissionDenied('no grant'))
    identity = RunIdentity(lambda: user_ws, on_behalf_of_user=True)

    report = MaturityEvaluator(app_ws, run_identity=identity).evaluate(
        db_session, entity_type='Asset', entity_id=str(asset.id), persist=False,
    )

    assert report.achieved_level_order == 1 and report.notices == []
    user_ws.tables.get.assert_called_once_with(full_name=FQN)
    app_ws.tables.get.assert_not_called()


def test_user_without_a_token_gets_the_client_unavailable_code(db_session):
    # The user's identity never falls back to the app's client
    from src.common.api_errors import UserTokenRequiredError
    from src.common.run_identity import RunIdentity

    def no_token():
        raise UserTokenRequiredError('no user token')

    asset = _asset(db_session)
    _level(db_session, 1, 'Has columns', ['ASSERT obj.column_count > 0'])

    report = MaturityEvaluator(
        run_identity=RunIdentity(no_token, on_behalf_of_user=True),
    ).evaluate(db_session, entity_type='Asset', entity_id=str(asset.id), persist=False)

    assert [n.code for n in report.notices] == [
        'maturity_uc_table_client_unavailable', 'maturity_level_partial',
    ]


def _owner_rows(db, asset_id, *rows):
    role = BusinessRoleDb(id=uuid.uuid4(), name=f'Owner {uuid.uuid4().hex[:6]}')
    db.add(role)
    db.flush()
    for row in rows:
        db.add(BusinessOwnerDb(
            **{'object_type': 'asset', 'object_id': asset_id, 'role_id': role.id,
               'is_active': True, **row},
        ))
    db.flush()


def test_a_group_owner_counts_as_an_owner_of_the_asset(db_session):
    asset_id = str(_asset(db_session).id)
    _owner_rows(
        db_session, asset_id,
        dict(user_email='a@example.com'),
        dict(principal_type='group', group_id='ws-1', user_name='Data Platform', user_email=None),
        # The same group twice (two rows, one group): counted once
        dict(principal_type='group', group_id='ws-1', user_name='Data Platform', user_email=None),
    )

    d = build_asset_dict(db_session, asset_id)

    # ``owners`` and ``owner`` stay user emails; a group is a group field
    assert d['owners'] == ['a@example.com'] and d['owner'] == 'a@example.com'
    assert d['owner_group_count'] == 1 and d['owner_groups'] == ['Data Platform']
    assert d['has_group_owner'] is True
    assert d['owner_count'] == 2 and d['has_owner'] is True
    assert evaluate_rule_on_object('ASSERT obj.has_group_owner = True', d)[0] is True


def test_an_asset_whose_only_owner_is_a_group_has_an_owner(db_session):
    asset_id = str(_asset(db_session).id)
    _owner_rows(db_session, asset_id, dict(
        principal_type='group', group_id='ws-1', user_name='Data Platform', user_email=None,
    ))

    d = build_asset_dict(db_session, asset_id)

    assert d['has_owner'] is True and d['owner_count'] == 1
    assert d['owners'] == [] and d['owner'] == ''
    assert d['owner_group_count'] == 1 and d['has_group_owner'] is True
    assert evaluate_rule_on_object('ASSERT obj.has_owner = True', d)[0] is True


def test_an_inactive_group_owner_does_not_count(db_session):
    asset_id = str(_asset(db_session).id)
    _owner_rows(db_session, asset_id, dict(
        principal_type='group', group_id='ws-1', user_name='Data Platform', user_email=None,
        is_active=False,
    ))

    d = build_asset_dict(db_session, asset_id)

    assert d['has_owner'] is False and d['owner_count'] == 0
    assert d['owner_group_count'] == 0 and d['has_group_owner'] is False
    assert d['owner_groups'] == []


def test_a_user_only_asset_reports_no_group_owner(db_session):
    asset_id = str(_asset(db_session).id)
    _owner_rows(db_session, asset_id, dict(user_email='a@example.com'))

    d = build_asset_dict(db_session, asset_id)

    assert d['owner_count'] == 1 and d['has_owner'] is True
    assert d['owner_group_count'] == 0 and d['has_group_owner'] is False
