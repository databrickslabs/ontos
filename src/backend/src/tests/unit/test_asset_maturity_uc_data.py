"""Tags, column tags and lineage of an asset's UC table in its maturity gates (#2018).

Compliance rules read these from the system tables through the SQL warehouse (#1387,
#2015). An asset's gates read them the same way when ``MATURITY_UC_DATA_ENABLED`` is on:
one statement per group per catalog in a bulk run (its chunk of up to 500 assets), at
most one per group in a single evaluation. The statements are counted at the SDK
boundary (``statement_execution.execute_statement``).
"""
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.errors import NotFound
from databricks.sdk.service.catalog import ColumnInfo, TableInfo

from src.common import uc_table_enrichment as enr
from src.common.compliance_dsl import parse_rule
from src.controller import maturity_bulk_evaluator as bulk
from src.controller import maturity_evaluator as evaluator_module
from src.controller.maturity_evaluator import MaturityEvaluator, uc_data_groups
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.maturity import MaturitySnapshotDb
from src.db_models.maturity import MaturityLevelDb
from src.db_models.tags import EntityTagAssociationDb, TagDb, TagNamespaceDb
from src.repositories.maturity_repository import maturity_repo

CATALOG = 'main'
FQN = 'main.sales.orders'
TAG_COLUMNS = ['schema_name', 'table_name', 'tag_name', 'tag_value']
COLUMN_TAG_COLUMNS = ['schema_name', 'table_name', 'column_name', 'tag_name', 'tag_value']
LINEAGE_COLUMNS = ['direction', 'table_full_name', 'table_count']


def _response(columns, rows):
    """A SUCCEEDED statement response, as the Statement Execution API returns it."""
    return SimpleNamespace(
        statement_id='stmt',
        status=SimpleNamespace(state=SimpleNamespace(value='SUCCEEDED'), error=None),
        manifest=SimpleNamespace(schema=SimpleNamespace(
            columns=[SimpleNamespace(name=c) for c in columns])),
        result=SimpleNamespace(
            data_array=[[row.get(c) for c in columns] for row in rows],
            next_chunk_index=None),
    )


class FakeWorkspace:
    """A workspace client: ``tables.get`` for the asset tables, and a SQL warehouse whose
    system tables hold the given rows. Every statement is recorded as (source, params)."""

    def __init__(self, *, tables=(), tags=(), column_tags=(), lineage=(), fail=None,
                 unreadable=False):
        self.tables = {t.full_name: t for t in tables}
        self.tag_rows = list(tags)
        self.column_tag_rows = list(column_tags)
        self.lineage_rows = list(lineage)
        self.fail = fail or {}
        self.statements = []
        self.ws = MagicMock()
        if unreadable:
            self.ws.tables.get.side_effect = NotFound('gone')
        else:
            self.ws.tables.get.side_effect = self._get_table
        self.ws.statement_execution.execute_statement.side_effect = self._execute

    def _get_table(self, full_name):
        if full_name not in self.tables:
            raise NotFound(full_name)
        return self.tables[full_name]

    def _execute(self, *, statement, warehouse_id, parameters, **_):
        params = {p.name: p.value for p in parameters}
        if enr.COLUMN_TAGS_SOURCE in statement:
            source, columns, rows = enr.COLUMN_TAGS, COLUMN_TAG_COLUMNS, self.column_tag_rows
        elif enr.LINEAGE_SOURCE in statement:
            source, columns, rows = enr.LINEAGE, LINEAGE_COLUMNS, self.lineage_rows
        else:
            source, columns, rows = enr.TAGS, TAG_COLUMNS, self.tag_rows
        self.statements.append((source, params))
        if source in self.fail:
            raise RuntimeError(self.fail[source])
        return _response(columns, rows)

    def statements_of(self, source):
        return [params for src, params in self.statements if src == source]


def _orders(columns=('id', 'email')):
    return TableInfo(
        name='orders', full_name=FQN, catalog_name=CATALOG, schema_name='sales',
        columns=[ColumnInfo(name=c, comment='documented', type_text='string') for c in columns],
    )


def _tag(table, tag, value='', *, schema='sales', catalog=CATALOG):
    return {'schema_name': schema, 'table_name': table, 'tag_name': tag, 'tag_value': value}


def _column_tag(table, column, tag, value='', *, schema='sales'):
    return {'schema_name': schema, 'table_name': table, 'column_name': column,
            'tag_name': tag, 'tag_value': value}


def _lineage(table, upstream, *, schema='sales', catalog=CATALOG):
    return {'direction': 'upstream', 'table_full_name': f'{catalog}.{schema}.{table}',
            'table_count': upstream}


@pytest.fixture
def uc_data_on(monkeypatch):
    """The setting on, with a SQL warehouse (both modules read it)."""
    config = lambda: (True, 'wh-1')  # noqa: E731
    monkeypatch.setattr(evaluator_module, 'uc_data_config', config)
    monkeypatch.setattr(bulk, 'uc_data_config', config)


def _set_config(monkeypatch, enabled, warehouse_id):
    config = lambda: (enabled, warehouse_id)  # noqa: E731
    monkeypatch.setattr(evaluator_module, 'uc_data_config', config)
    monkeypatch.setattr(bulk, 'uc_data_config', config)


def _asset(db, location=FQN, *, tags=None):
    asset = AssetDb(
        id=uuid.uuid4(), name=location.split('.')[-1], asset_type_id=_type(db).id,
        platform='databricks', location=location, status='active',
    )
    db.add(asset)
    db.flush()
    for name in tags or []:
        _assign_tag(db, str(asset.id), name)
    return str(asset.id)


def _assign_tag(db, asset_id, name):
    """An asset's own tag, on the shared tag store."""
    namespace = TagNamespaceDb(name=f'gov-{uuid.uuid4().hex[:8]}')
    db.add(namespace)
    db.flush()
    tag = TagDb(name=name, namespace_id=namespace.id, status='active')
    db.add(tag)
    db.flush()
    db.add(EntityTagAssociationDb(tag_id=tag.id, entity_id=asset_id, entity_type='asset'))
    db.flush()


def _type(db):
    existing = db.query(AssetTypeDb).filter_by(name='Table').first()
    if existing:
        return existing
    asset_type = AssetTypeDb(id=uuid.uuid4(), name='Table')
    db.add(asset_type)
    db.flush()
    return asset_type


def _level(db, order, name, rules):
    level = maturity_repo.create(db, name=name, level_order=order, entity_type='Asset')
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


def _gate(report, policy_name):
    for level in report.levels:
        for gate in level.gates:
            if gate.policy_name == policy_name:
                return gate
    raise AssertionError(f'no gate {policy_name!r} in the report')


def _evaluate(db, asset_id, fake):
    return MaturityEvaluator(fake.ws).evaluate(
        db, entity_type='Asset', entity_id=asset_id, persist=False,
    )


# --- Which groups a level set reads --------------------------------------------------

def _levels(*rules):
    gates = [SimpleNamespace(compliance_policy=SimpleNamespace(rule=r)) for r in rules]
    return [SimpleNamespace(gates=gates)]


@pytest.mark.parametrize('rule,groups', [
    ("ASSERT HAS_TAG('data_classification')", {enr.TAGS}),
    ("ASSERT TAG('stage') = 'gold'", {enr.TAGS}),
    ("ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0", {enr.COLUMN_TAGS}),
    ("ASSERT obj.upstream_count > 0", {enr.LINEAGE}),
    # Counted on the merged tags
    ("ASSERT obj.tag_count >= 2", {enr.TAGS}),
    ("ASSERT obj.has_tags = True", {enr.TAGS}),
    ("ASSERT obj.column_comment_ratio >= 0.5", set()),
    # Key columns stay on the table listing's own read, not a system table
    ("ASSERT obj.primary_key_columns_without_comment_count = 0", set()),
])
def test_a_level_loads_only_the_groups_its_gates_read(rule, groups):
    assert uc_data_groups(_levels(rule)) == groups


def test_the_groups_come_from_the_assert_the_gate_evaluates():
    # parse_rule reads no ASSERT here; the gate's own evaluation reads one
    rule = 'FOR x ASSERT obj.upstream_count > 0'

    assert uc_data_groups(_levels(rule)) == {enr.LINEAGE}


def test_a_gate_without_a_policy_reads_nothing():
    levels = [SimpleNamespace(gates=[SimpleNamespace(compliance_policy=None)])]

    assert uc_data_groups(levels) == set()


# --- Rows applied to each table ----------------------------------------------------------

class _RecordingRunner:
    def __init__(self, rows_by_source, fail=None):
        self.rows_by_source = rows_by_source
        self.fail = fail or {}
        self.calls = []

    def rows(self, statement, parameters):
        if enr.COLUMN_TAGS_SOURCE in statement:
            source = enr.COLUMN_TAGS
        elif enr.LINEAGE_SOURCE in statement:
            source = enr.LINEAGE
        else:
            source = enr.TAGS
        self.calls.append((source, dict(parameters)))
        if source in self.fail:
            raise enr.SourceUnavailable(self.fail[source])
        return self.rows_by_source.get(source, [])


def _table_entity(name, schema='sales', columns=('id',)):
    return {
        'name': name, 'schema': schema, 'catalog': CATALOG,
        'full_name': f'{CATALOG}.{schema}.{name}',
        'columns': [{'name': c, 'comment': 'x'} for c in columns],
    }


def test_catalog_rows_give_each_table_only_its_own_rows():
    orders = _table_entity('orders', columns=('id', 'email'))
    gl = _table_entity('gl', schema='finance', columns=('id',))
    runner = _RecordingRunner({
        enr.TAGS: [_tag('orders', 'data_classification', 'pii'),
                   _tag('gl', 'stage', 'gold', schema='finance')],
        enr.COLUMN_TAGS: [_column_tag('orders', 'email', 'data_classification', 'pii')],
        enr.LINEAGE: [_lineage('orders', 3), _lineage('gl', 1, schema='finance')],
    })

    rows = enr.CatalogRows(CATALOG, {'sales', 'finance'}, {enr.TAGS, enr.COLUMN_TAGS,
                                                          enr.LINEAGE}, runner)
    rows.apply([orders, gl])

    assert orders['tags'] == {'data_classification': 'pii'}
    assert gl['tags'] == {'stage': 'gold'}
    assert orders['column_tags'] == {'id': {}, 'email': {'data_classification': 'pii'}}
    assert (orders['upstream_count'], gl['upstream_count']) == (3, 1)
    # One statement per group, however many tables it applies to
    assert [source for source, _ in runner.calls] == [enr.TAGS, enr.COLUMN_TAGS, enr.LINEAGE]
    assert runner.calls[0][1] == {'catalog': CATALOG, 's0': 'finance', 's1': 'sales'}


def test_a_failed_group_is_unavailable_on_every_table_and_the_others_still_load():
    orders = _table_entity('orders')
    runner = _RecordingRunner({enr.TAGS: [_tag('orders', 'stage', 'gold')]},
                              fail={enr.COLUMN_TAGS: enr.REASON_QUERY_FAILED})

    enr.CatalogRows(CATALOG, {'sales'}, {enr.TAGS, enr.COLUMN_TAGS}, runner).apply([orders])

    assert orders['tags'] == {'stage': 'gold'}
    assert orders[enr.UNAVAILABLE_KEY]['column_tags'] == {
        'source': enr.COLUMN_TAGS_SOURCE, 'reason': enr.REASON_QUERY_FAILED,
    }
    assert 'column_tags' not in orders


def test_catalog_rows_without_a_runner_are_unavailable_with_the_given_reason():
    orders = _table_entity('orders')

    enr.CatalogRows(CATALOG, {'sales'}, {enr.LINEAGE}, None,
                    unavailable_reason=enr.REASON_QUERY_FAILED).apply([orders])

    assert orders[enr.UNAVAILABLE_KEY]['upstream_count']['reason'] == enr.REASON_QUERY_FAILED


# --- Chunks of a bulk run ------------------------------------------------------------------

def test_a_catalog_is_read_in_chunks_of_up_to_500_assets():
    main_ids = [f'a-{i:04d}' for i in range(1201)]
    other_ids = ['b-1', 'b-2', 'b-3']
    uc = {i: f'main.sales.t{i}' for i in main_ids}
    uc.update({i: 'other.x.t' for i in other_ids})

    chunks = bulk._uc_chunks(main_ids + other_ids + ['no-uc-1'], uc)

    assert [catalog for catalog, _, _ in chunks] == ['main', 'main', 'main', 'other', None]
    assert [len(ids) for _, _, ids in chunks] == [500, 500, 201, 3, 1]
    assert chunks[0][1] == {'sales'}
    # An asset without a UC table has no catalog, so no statement is sent for it
    assert chunks[-1][1:] == (set(), ['no-uc-1'])


# --- Gates on one asset -----------------------------------------------------------------

def test_a_column_tag_gate_fails_until_every_column_is_tagged(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Documented', ['ASSERT obj.column_count > 0'])
    _level(db_session, 2, 'Classified',
           ["ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0"])
    partly = FakeWorkspace(tables=[_orders()], column_tags=[
        _column_tag('orders', 'id', 'data_classification', 'pii'),
    ])
    all_tagged = FakeWorkspace(tables=[_orders()], column_tags=[
        _column_tag('orders', 'id', 'data_classification', 'pii'),
        _column_tag('orders', 'email', 'data_classification', 'pii'),
    ])

    failed = _evaluate(db_session, asset, partly)
    passed = _evaluate(db_session, asset, all_tagged)

    gate = _gate(failed, 'Classified gate 0')
    assert (gate.passed, gate.evaluated, gate.message_code) == (False, True, None)
    assert failed.achieved_level_order == 1
    assert _gate(passed, 'Classified gate 0').passed is True
    assert passed.achieved_level_order == 2


def test_a_table_tag_gate_reads_the_uc_tags_and_keeps_the_asset_tags(db_session, uc_data_on):
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Tagged', [
        "ASSERT HAS_TAG('data_classification') AND TAG('data_classification') = 'confidential'",
        "ASSERT HAS_TAG('owned_by_team')",
    ])
    fake = FakeWorkspace(tables=[_orders()], tags=[
        _tag('orders', 'data_classification', 'confidential'),
    ])

    report = _evaluate(db_session, asset, fake)

    assert _gate(report, 'Tagged gate 0').passed is True
    assert _gate(report, 'Tagged gate 1').passed is True
    assert report.achieved_level_order == 1


def test_one_asset_reads_each_group_once(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Documented', ['ASSERT obj.column_count > 0'])
    _level(db_session, 2, 'Governed', [
        "ASSERT HAS_TAG('data_classification') AND "
        "COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0 AND obj.upstream_count > 0",
        "ASSERT TAG('stage') = 'gold'",
    ])
    fake = FakeWorkspace(tables=[_orders()], tags=[_tag('orders', 'data_classification')],
                         column_tags=[_column_tag('orders', 'id', 'data_classification'),
                                      _column_tag('orders', 'email', 'data_classification')],
                         lineage=[_lineage('orders', 2)])

    _evaluate(db_session, asset, fake)

    assert len(fake.statements) == 3
    assert {source for source, _ in fake.statements} == {enr.TAGS, enr.COLUMN_TAGS, enr.LINEAGE}
    # Only the asset's own schema, in its own catalog
    assert all(p == {'catalog': CATALOG, 's0': 'sales'} for _, p in fake.statements)


def test_a_failed_read_is_not_evaluated_with_a_code(db_session, uc_data_on):
    asset = _asset(db_session)
    # The certain failure of the owner gate keeps the level's result (and its gates) in the report
    _level(db_session, 1, 'Tagged', ["ASSERT HAS_TAG('data_classification')",
                                     'ASSERT obj.has_owner = True'])
    fake = FakeWorkspace(tables=[_orders()], fail={enr.TAGS: 'boom'})

    report = _evaluate(db_session, asset, fake)

    gate, owner = report.levels[0].gates
    assert (gate.passed, gate.evaluated) == (False, False)
    assert gate.message_code == 'maturity_uc_data_unavailable'
    assert gate.message_params == {'tableName': FQN}
    assert (owner.passed, owner.evaluated) == (False, True)
    assert report.achieved_level_order is None
    assert [n.code for n in report.notices] == ['maturity_uc_data_unavailable']


def test_the_uncertain_level_is_stored_only_as_far_as_it_is_certain(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Documented', ['ASSERT obj.column_count > 0'])
    _level(db_session, 2, 'Classified',
           ["ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0"])
    fake = FakeWorkspace(tables=[_orders()], fail={enr.COLUMN_TAGS: 'boom'})

    report = MaturityEvaluator(fake.ws).evaluate(
        db_session, entity_type='Asset', entity_id=asset, persist=True,
    )

    # Level 1 is certain, so it is stored; level 2 could be higher, so the report says so
    assert report.stored is True
    assert report.achieved_level_order == 1
    assert [lvl.level_order for lvl in report.levels] == [1]
    assert [n.code for n in report.notices] == ['maturity_uc_data_unavailable',
                                                'maturity_level_partial']


def test_the_setting_off_keeps_the_asset_tags_and_marks_the_rest(db_session, monkeypatch):
    _set_config(monkeypatch, False, 'wh-1')
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Tagged', [
        "ASSERT HAS_TAG('owned_by_team')",
        "ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0",
        'ASSERT obj.upstream_count > 0',
        'ASSERT obj.has_owner = True',
    ])
    fake = FakeWorkspace(tables=[_orders()], tags=[_tag('orders', 'owned_by_team')])

    report = _evaluate(db_session, asset, fake)

    assert _gate(report, 'Tagged gate 0').passed is True
    for name in ('Tagged gate 1', 'Tagged gate 2'):
        gate = _gate(report, name)
        assert (gate.passed, gate.evaluated) == (False, True)
        assert gate.message_code == 'maturity_uc_data_disabled'
    assert fake.statements == []


def test_no_warehouse_is_a_coded_not_evaluated(db_session, monkeypatch):
    _set_config(monkeypatch, True, '')
    asset = _asset(db_session)
    _level(db_session, 1, 'Classified', [
        "ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0",
        'ASSERT obj.has_owner = True',
    ])
    fake = FakeWorkspace(tables=[_orders()])

    report = _evaluate(db_session, asset, fake)

    gate = _gate(report, 'Classified gate 0')
    assert (gate.passed, gate.evaluated) == (False, True)
    assert gate.message_code == 'maturity_uc_data_no_warehouse'
    assert fake.statements == []


def test_an_unreadable_table_keeps_the_table_code(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Tagged', ["ASSERT HAS_TAG('data_classification')",
                                     'ASSERT obj.has_owner = True'])
    fake = FakeWorkspace(unreadable=True)

    report = _evaluate(db_session, asset, fake)

    gate = report.levels[0].gates[0]
    assert gate.message_code == 'maturity_uc_table_unreadable'
    assert gate.evaluated is False
    assert fake.statements == []


# --- Bulk run ----------------------------------------------------------------------------

def test_a_bulk_run_reads_each_catalog_once_per_group(db_session, uc_data_on):
    locations = ['main.sales.orders', 'main.finance.gl', 'main.sales.revenue',
                 'lake.raw.events', 'lake.raw.clicks', 'edge.x.solo']
    for location in locations:
        _asset(db_session, location)
    _level(db_session, 1, 'Documented', ['ASSERT obj.column_count > 0'])
    _level(db_session, 2, 'Governed', [
        "ASSERT HAS_TAG('data_classification') AND "
        "COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0 AND obj.upstream_count >= 0",
    ])
    tables = [TableInfo(name=loc.split('.')[-1], full_name=loc, catalog_name=loc.split('.')[0],
                        schema_name=loc.split('.')[1],
                        columns=[ColumnInfo(name='id', comment='x', type_text='int')])
              for loc in locations]
    fake = FakeWorkspace(tables=tables)
    scope = bulk.normalize_scope(None, None, None)

    snapshot = bulk.start_run(scope, started_by='admin@example.com', max_workers=1)
    final = bulk.execute_run(
        snapshot['id'], scope, evaluated_by='admin@example.com',
        session_factory=lambda: _same_session(db_session),
        evaluator_factory=lambda: MaturityEvaluator(fake.ws),
    )

    # One statement per group (tags, column tags, lineage) for each of the 3 catalogs
    assert final['evaluated'] == len(locations)
    assert len(fake.statements) == 3 * 3
    for source in (enr.TAGS, enr.COLUMN_TAGS, enr.LINEAGE):
        assert sorted(p['catalog'] for p in fake.statements_of(source)) == [
            'edge', 'lake', 'main']


def test_a_bulk_run_with_the_setting_off_reads_no_system_table(db_session, monkeypatch):
    _set_config(monkeypatch, False, 'wh-1')
    _asset(db_session, 'main.sales.orders')
    _level(db_session, 1, 'Classified',
           ["ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0"])
    fake = FakeWorkspace(tables=[_orders()])
    scope = bulk.normalize_scope(None, None, None)

    snapshot = bulk.start_run(scope, started_by='admin@example.com', max_workers=1)
    bulk.execute_run(snapshot['id'], scope, evaluated_by='admin@example.com',
                     session_factory=lambda: _same_session(db_session),
                     evaluator_factory=lambda: MaturityEvaluator(fake.ws))

    assert fake.statements == []


@contextmanager
def _same_session(db):
    yield db


# --- Stored levels: a configuration state is a result, a failed read is not -------------

def _previous_snapshot(db, asset_id, order):
    db.add(MaturitySnapshotDb(
        entity_type='Asset', entity_id=asset_id, achieved_level_order=order,
        achieved_level_name=f'level {order}', total_levels=1,
        evaluated_at=datetime.now(timezone.utc) - timedelta(days=1),
    ))
    db.flush()


def test_a_stored_level_drops_while_the_setting_is_off(db_session, monkeypatch):
    _set_config(monkeypatch, False, 'wh-1')
    asset = _asset(db_session)
    _level(db_session, 1, 'Classified',
           ["ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()])

    report = MaturityEvaluator(fake.ws).evaluate(
        db_session, entity_type='Asset', entity_id=asset, persist=True,
    )

    # The gate is not met for a reason that stays until an admin changes the setting, so
    # the drop is a certain result: stored, with no "may reach a higher level" notice
    assert report.stored is True
    assert report.achieved_level_order is None
    assert report.notices == []
    gate = report.levels[0].gates[0]
    assert (gate.passed, gate.evaluated) == (False, True)
    assert gate.message_code == 'maturity_uc_data_disabled'
    latest = maturity_repo.get_latest_snapshot(db_session, entity_type='Asset', entity_id=asset)
    assert latest.achieved_level_order is None


def test_a_stored_level_drops_without_a_warehouse(db_session, monkeypatch):
    _set_config(monkeypatch, True, '')
    asset = _asset(db_session)
    _level(db_session, 1, 'Classified',
           ["ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()])

    report = MaturityEvaluator(fake.ws).evaluate(
        db_session, entity_type='Asset', entity_id=asset, persist=True,
    )

    assert report.stored is True
    assert report.achieved_level_order is None
    assert report.notices == []
    assert report.levels[0].gates[0].message_code == 'maturity_uc_data_no_warehouse'
    latest = maturity_repo.get_latest_snapshot(db_session, entity_type='Asset', entity_id=asset)
    assert latest.achieved_level_order is None


def test_a_query_error_keeps_the_stored_level(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Classified',
           ["ASSERT COLUMNS_WITHOUT_TAG_COUNT('data_classification') = 0"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()], fail={enr.COLUMN_TAGS: 'boom'})

    report = MaturityEvaluator(fake.ws).evaluate(
        db_session, entity_type='Asset', entity_id=asset, persist=True,
    )

    # A failed read may pass on the next try: not stored, and the report says why
    assert report.stored is False
    assert [n.code for n in report.notices] == ['maturity_uc_data_unavailable',
                                                'maturity_level_partial']
    latest = maturity_repo.get_latest_snapshot(db_session, entity_type='Asset', entity_id=asset)
    assert latest.achieved_level_order == 1


# --- Table tags that can't be read: the asset's own tags still decide what they can ------

def test_no_warehouse_tag_gate_passes_on_the_asset_own_tag(db_session, monkeypatch):
    _set_config(monkeypatch, True, '')
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Owned', ["ASSERT HAS_TAG('owned_by_team')"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()])

    report = MaturityEvaluator(fake.ws).evaluate(
        db_session, entity_type='Asset', entity_id=asset, persist=True,
    )

    gate = report.levels[0].gates[0]
    assert (gate.passed, gate.evaluated) == (True, True)
    assert report.achieved_level_order == 1
    assert report.stored is True
    # The table's tags weren't read: a notice says so, the level is not dropped for it
    assert [n.code for n in report.notices] == ['maturity_uc_data_no_warehouse']
    assert fake.statements == []


def test_no_warehouse_tag_gate_without_the_asset_tag_is_not_met(db_session, monkeypatch):
    _set_config(monkeypatch, True, '')
    asset = _asset(db_session)
    _level(db_session, 1, 'Owned', ["ASSERT HAS_TAG('owned_by_team')"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()])

    report = MaturityEvaluator(fake.ws).evaluate(
        db_session, entity_type='Asset', entity_id=asset, persist=True,
    )

    gate = report.levels[0].gates[0]
    assert (gate.passed, gate.evaluated) == (False, True)
    # The same code a column tag gate carries in this state
    assert gate.message_code == 'maturity_uc_data_no_warehouse'
    assert gate.message_params == {'tableName': FQN}
    assert report.achieved_level_order is None
    assert report.stored is True
    latest = maturity_repo.get_latest_snapshot(db_session, entity_type='Asset', entity_id=asset)
    assert latest.achieved_level_order is None


def test_no_warehouse_tag_count_gate_without_own_tags_carries_the_code(db_session, monkeypatch):
    _set_config(monkeypatch, True, '')
    asset = _asset(db_session)
    _level(db_session, 1, 'Tagged', ['ASSERT obj.tag_count > 0', 'ASSERT obj.has_tags = True'])
    fake = FakeWorkspace(tables=[_orders()])

    report = _evaluate(db_session, asset, fake)

    for name in ('Tagged gate 0', 'Tagged gate 1'):
        gate = _gate(report, name)
        assert (gate.passed, gate.evaluated) == (False, True)
        assert gate.message_code == 'maturity_uc_data_no_warehouse'


def test_no_warehouse_gate_the_asset_own_tag_meets_has_no_code(db_session, monkeypatch):
    _set_config(monkeypatch, True, '')
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Owned', ["ASSERT HAS_TAG('owned_by_team')"])
    fake = FakeWorkspace(tables=[_orders()])

    gate = _gate(_evaluate(db_session, asset, fake), 'Owned gate 0')

    assert gate.passed is True
    assert gate.message_code is None


def test_a_failed_tag_read_passes_a_tag_the_asset_has(db_session, uc_data_on):
    # Table tags only add to the asset's own tags, so a tag the asset has is certainly there
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Owned', ["ASSERT HAS_TAG('owned_by_team')"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()], fail={enr.TAGS: 'boom'})

    report = MaturityEvaluator(fake.ws).evaluate(
        db_session, entity_type='Asset', entity_id=asset, persist=True,
    )

    assert report.levels[0].gates[0].passed is True
    assert report.achieved_level_order == 1
    assert report.stored is True
    assert [n.code for n in report.notices] == []


def test_a_failed_tag_read_without_the_asset_tag_keeps_the_stored_level(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Owned', ["ASSERT HAS_TAG('owned_by_team')"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()], fail={enr.TAGS: 'boom'})

    report = MaturityEvaluator(fake.ws).evaluate(
        db_session, entity_type='Asset', entity_id=asset, persist=True,
    )

    # The table might carry the tag: uncertain, so not stored
    assert report.stored is False
    assert [n.code for n in report.notices] == ['maturity_uc_data_unavailable',
                                                'maturity_level_partial']
    latest = maturity_repo.get_latest_snapshot(db_session, entity_type='Asset', entity_id=asset)
    assert latest.achieved_level_order == 1


def test_a_failed_tag_read_decides_not_has_tag_on_the_asset_tag(db_session, uc_data_on):
    # NOT HAS_TAG is false as soon as the asset has the tag, whatever the table holds
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Unowned', ["ASSERT NOT HAS_TAG('owned_by_team')"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()], fail={enr.TAGS: 'boom'})

    report = MaturityEvaluator(fake.ws).evaluate(
        db_session, entity_type='Asset', entity_id=asset, persist=True,
    )

    assert report.levels[0].gates[0].passed is False
    assert report.levels[0].gates[0].evaluated is True
    assert report.achieved_level_order is None
    assert report.stored is True


# --- A missing field that doesn't decide the gate leaves its result (#2129 review) ------

_ORDERS_OR_LINEAGE = "ASSERT obj.name = 'orders' OR obj.upstream_count > 0"


def _evaluate_stored(db, asset_id, fake):
    return MaturityEvaluator(fake.ws).evaluate(
        db, entity_type='Asset', entity_id=asset_id, persist=True,
    )


@pytest.mark.parametrize('enabled,warehouse,fail', [
    (False, 'wh-1', None),              # the setting off (the default)
    (True, '', None),                   # no SQL warehouse
    (True, 'wh-1', {enr.LINEAGE: 'boom'}),  # a failed read
], ids=['setting-off', 'no-warehouse', 'failed-read'])
def test_a_gate_that_passes_without_the_missing_field_is_met(
        db_session, monkeypatch, enabled, warehouse, fail):
    _set_config(monkeypatch, enabled, warehouse)
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', [_ORDERS_OR_LINEAGE])
    fake = FakeWorkspace(tables=[_orders()], fail=fail)

    report = _evaluate_stored(db_session, asset, fake)

    gate = _gate(report, 'Named gate 0')
    assert (gate.passed, gate.evaluated, gate.message_code) == (True, True, None)
    assert report.achieved_level_order == 1
    assert report.stored is True
    assert report.notices == []


@pytest.mark.parametrize('rule', [
    "ASSERT NOT (obj.name = 'other' AND obj.upstream_count > 0)",
    "ASSERT CASE WHEN obj.name = 'orders' THEN True ELSE obj.upstream_count > 0 END",
    "ASSERT obj.upstream_count > 0 OR obj.name IN ['orders', 'clicks']",
], ids=['not', 'case', 'or-first'])
@pytest.mark.parametrize('enabled,fail', [
    (False, None), (True, {enr.LINEAGE: 'boom'}),
], ids=['setting-off', 'failed-read'])
def test_not_case_and_or_are_met_when_the_missing_field_does_not_decide(
        db_session, monkeypatch, rule, enabled, fail):
    _set_config(monkeypatch, enabled, 'wh-1')
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', [rule])
    fake = FakeWorkspace(tables=[_orders()], fail=fail)

    report = _evaluate_stored(db_session, asset, fake)

    gate = _gate(report, 'Named gate 0')
    assert (gate.passed, gate.evaluated, gate.message_code) == (True, True, None)
    assert report.achieved_level_order == 1


def test_the_setting_off_gives_its_code_only_to_a_gate_that_fails(db_session, monkeypatch):
    _set_config(monkeypatch, False, 'wh-1')
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ["ASSERT obj.name = 'other' OR obj.upstream_count > 0"])
    fake = FakeWorkspace(tables=[_orders()])

    report = _evaluate_stored(db_session, asset, fake)

    gate = _gate(report, 'Named gate 0')
    assert (gate.passed, gate.evaluated) == (False, True)
    assert gate.message_code == 'maturity_uc_data_disabled'
    assert report.stored is True


def test_a_failed_read_that_could_change_the_gate_is_not_evaluated(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ["ASSERT obj.name = 'other' OR obj.upstream_count > 0"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()], fail={enr.LINEAGE: 'boom'})

    report = _evaluate_stored(db_session, asset, fake)

    # The uncertain level isn't in the report, and the stored level stays
    assert report.levels == []
    assert [n.code for n in report.notices] == ['maturity_uc_data_unavailable',
                                                'maturity_level_partial']
    assert report.stored is False


def test_a_failed_read_decides_a_gate_the_missing_field_cannot_save(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Named', ["ASSERT obj.name = 'other' AND obj.upstream_count > 0"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()], fail={enr.LINEAGE: 'boom'})

    report = _evaluate_stored(db_session, asset, fake)

    gate = _gate(report, 'Named gate 0')
    assert (gate.passed, gate.evaluated, gate.message_code) == (False, True, None)
    assert report.achieved_level_order is None
    assert report.stored is True


def test_an_unreadable_table_passes_a_tag_the_asset_has(db_session, uc_data_on):
    # The table's tags only add to the asset's own: its tag decides HAS_TAG, readable or not
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Owned', ["ASSERT HAS_TAG('owned_by_team')"])
    fake = FakeWorkspace(unreadable=True)

    report = _evaluate_stored(db_session, asset, fake)

    gate = _gate(report, 'Owned gate 0')
    assert (gate.passed, gate.evaluated, gate.message_code) == (True, True, None)
    assert report.achieved_level_order == 1
    assert report.stored is True
    assert [n.code for n in report.notices] == ['maturity_uc_table_unreadable']


def test_an_unreadable_table_keeps_a_gate_its_fields_could_change_uncertain(
        db_session, uc_data_on):
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Owned', ["ASSERT HAS_TAG('owned_by_team') AND obj.column_count > 0"])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(unreadable=True)

    report = _evaluate_stored(db_session, asset, fake)

    assert report.levels == []
    assert report.stored is False


def test_a_gate_parsed_only_by_its_evaluation_still_gets_its_code(db_session, monkeypatch):
    _set_config(monkeypatch, False, 'wh-1')
    asset = _asset(db_session)
    _level(db_session, 1, 'Linked', ['FOR x ASSERT obj.upstream_count > 0'])
    fake = FakeWorkspace(tables=[_orders()])

    report = _evaluate_stored(db_session, asset, fake)

    gate = _gate(report, 'Linked gate 0')
    assert (gate.passed, gate.evaluated) == (False, True)
    assert gate.message_code == 'maturity_uc_data_disabled'


def test_the_row_lock_is_taken_after_the_warehouse_statements(db_session, uc_data_on,
                                                              monkeypatch):
    # The FOR UPDATE must not span the statements (a cold warehouse would hold edits)
    asset = _asset(db_session)
    _level(db_session, 1, 'Linked', ['ASSERT obj.upstream_count > 0'])
    fake = FakeWorkspace(tables=[_orders()], lineage=[_lineage('orders', 1)])
    calls = []
    execute = fake.ws.statement_execution.execute_statement.side_effect
    fake.ws.statement_execution.execute_statement.side_effect = (
        lambda **kw: calls.append('statement') or execute(**kw))
    real_lock = evaluator_module._lock_asset_row
    monkeypatch.setattr(evaluator_module, '_lock_asset_row',
                        lambda db, asset_id: calls.append('lock') or real_lock(db, asset_id))

    _evaluate_stored(db_session, asset, fake)

    assert calls == ['statement', 'lock']


def test_the_tag_count_counts_the_tags_has_tag_reads(db_session, uc_data_on):
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Tagged', [
        "ASSERT obj.tag_count = 3 AND HAS_TAG('stage') AND HAS_TAG('owned_by_team')",
    ])
    _level(db_session, 2, 'Has tags', ['ASSERT obj.has_tags = True'])
    fake = FakeWorkspace(tables=[_orders()], tags=[
        _tag('orders', 'stage', 'gold'), _tag('orders', 'data_classification', 'pii'),
        # Both have it: counted once
        _tag('orders', 'owned_by_team'),
    ])

    report = _evaluate(db_session, asset, fake)

    assert _gate(report, 'Tagged gate 0').passed is True
    assert report.achieved_level_order == 2


def test_the_table_tags_alone_give_has_tags(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Has tags', ["ASSERT obj.has_tags = True AND TAG('stage') = 'gold'"])
    fake = FakeWorkspace(tables=[_orders()], tags=[_tag('orders', 'stage', 'gold')])

    report = _evaluate(db_session, asset, fake)

    assert report.achieved_level_order == 1


def test_the_column_tags_merge_into_the_asset_columns():
    # The table's column tags are read on copies, then added to what each column holds
    own_tags = {'reviewed': True}
    entity = {'uc_table_name': FQN, 'columns': [
        {'name': 'id', 'comment': 'key', 'tags': own_tags}, {'name': 'email'},
    ]}
    view = evaluator_module._uc_table_view(entity)
    enr.apply_column_tag_rows([view], [_column_tag('orders', 'id', 'data_classification', 'pii')])

    assert entity['columns'][0]['tags'] is own_tags  # untouched until the merge
    evaluator_module._merge_uc_view(entity, view, {enr.COLUMN_TAGS})

    id_column, email_column = entity['columns']
    assert id_column == {'name': 'id', 'comment': 'key',
                         'tags': {'reviewed': True, 'data_classification': 'pii'}}
    assert email_column == {'name': 'email', 'tags': {}}
    assert entity['column_tags'] == {'id': id_column['tags'], 'email': {}}


# --- Run rows that don't hold the asset's table or groups (#2129 review) ----------------

def test_an_asset_moved_during_a_run_reads_its_own_rows(db_session, uc_data_on):
    # The run read the asset's old schema; it now points to main.sales.orders
    asset = _asset(db_session)
    _level(db_session, 1, 'Linked', ['ASSERT obj.upstream_count > 0'])
    fake = FakeWorkspace(tables=[_orders()], lineage=[_lineage('orders', 2)])
    evaluator = MaturityEvaluator(fake.ws)
    run_rows = evaluator.load_catalog_rows(CATALOG, {'finance'}, {enr.LINEAGE})

    report = evaluator.evaluate(db_session, entity_type='Asset', entity_id=asset,
                                persist=False, uc_rows=run_rows)

    assert _gate(report, 'Linked gate 0').passed is True
    assert fake.statements_of(enr.LINEAGE)[-1] == {'catalog': CATALOG, 's0': 'sales'}


def test_a_gate_added_during_a_run_reads_its_group_for_the_asset(db_session, uc_data_on):
    # The run loaded the tags only; a lineage gate was added after it started
    asset = _asset(db_session)
    _level(db_session, 1, 'Linked', ['ASSERT obj.upstream_count > 0'])
    fake = FakeWorkspace(tables=[_orders()], lineage=[_lineage('orders', 2)])
    evaluator = MaturityEvaluator(fake.ws)
    run_rows = evaluator.load_catalog_rows(CATALOG, {'sales'}, {enr.TAGS})

    report = evaluator.evaluate(db_session, entity_type='Asset', entity_id=asset,
                                persist=False, uc_rows=run_rows)

    assert _gate(report, 'Linked gate 0').passed is True
    assert len(fake.statements_of(enr.LINEAGE)) == 1


def test_run_rows_cover_only_their_catalog_schemas_and_groups():
    rows = enr.CatalogRows('Main', {'Sales'}, {enr.TAGS, enr.LINEAGE}, None)

    assert rows.covers('main', 'sales', {enr.TAGS})
    assert rows.covers('MAIN', 'SALES', {enr.TAGS, enr.LINEAGE})
    assert not rows.covers('main', 'finance', {enr.TAGS})
    assert not rows.covers('lake', 'sales', {enr.TAGS})
    assert not rows.covers('main', 'sales', {enr.COLUMN_TAGS})


def test_a_bulk_run_that_reuses_its_rows_sends_no_statement_per_asset(db_session, uc_data_on):
    for location in ('main.sales.orders', 'main.sales.revenue'):
        _asset(db_session, location)
    _level(db_session, 1, 'Linked', ['ASSERT obj.upstream_count >= 0'])
    tables = [TableInfo(name=loc.split('.')[-1], full_name=loc, catalog_name='main',
                        schema_name='sales', columns=[]) for loc in
              ('main.sales.orders', 'main.sales.revenue')]
    fake = FakeWorkspace(tables=tables)
    scope = bulk.normalize_scope(None, None, None)

    snapshot = bulk.start_run(scope, started_by='admin@example.com', max_workers=1)
    bulk.execute_run(snapshot['id'], scope, evaluated_by='admin@example.com',
                     session_factory=lambda: _same_session(db_session),
                     evaluator_factory=lambda: MaturityEvaluator(fake.ws))

    assert len(fake.statements) == 1


def test_a_failed_prefetch_still_covers_its_chunk():
    # Its assets get the failed read, instead of each sending its own statements
    broken = MagicMock()
    broken.load_catalog_rows.side_effect = RuntimeError('boom')

    rows = bulk._prefetch_uc_rows(lambda: broken, 'main', {'sales'}, {enr.LINEAGE})

    assert rows.covers('main', 'sales', {enr.LINEAGE})
    assert rows.failed == {enr.LINEAGE: enr.REASON_QUERY_FAILED}



def test_a_tag_count_gate_alone_loads_and_counts_the_table_tags(db_session, uc_data_on):
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Tagged', ['ASSERT obj.tag_count = 3'])
    fake = FakeWorkspace(tables=[_orders()], tags=[
        _tag('orders', 'stage', 'gold'), _tag('orders', 'data_classification', 'pii'),
    ])

    report = _evaluate(db_session, asset, fake)

    assert _gate(report, 'Tagged gate 0').passed is True
    assert len(fake.statements_of(enr.TAGS)) == 1


def test_a_failed_tag_read_leaves_a_has_tags_gate_uncertain(db_session, uc_data_on):
    asset = _asset(db_session)
    _level(db_session, 1, 'Tagged', ['ASSERT obj.has_tags = True'])
    _previous_snapshot(db_session, asset, 1)
    fake = FakeWorkspace(tables=[_orders()], fail={enr.TAGS: 'boom'})

    report = _evaluate_stored(db_session, asset, fake)

    # The table may carry tags: not a certain failure, so the stored level stays
    assert report.levels == []
    assert [n.code for n in report.notices] == ['maturity_uc_data_unavailable',
                                                'maturity_level_partial']
    assert report.stored is False
    latest = maturity_repo.get_latest_snapshot(db_session, entity_type='Asset', entity_id=asset)
    assert latest.achieved_level_order == 1



@pytest.mark.parametrize('table_tags,count', [
    ([], 1),
    (['stage', 'data_classification'], 3),
    # The asset has it too: counted once
    (['owned_by_team'], 1),
    (['owned_by_team', 'stage'], 2),
], ids=['own-only', 'own-and-two-table', 'same-name', 'same-name-and-one'])
def test_the_tag_count_counts_each_distinct_tag_once(db_session, uc_data_on, table_tags, count):
    asset = _asset(db_session, tags=['owned_by_team'])
    _level(db_session, 1, 'Counted', [f'ASSERT obj.tag_count = {count}'])
    fake = FakeWorkspace(tables=[_orders()], tags=[_tag('orders', t) for t in table_tags])

    report = _evaluate(db_session, asset, fake)

    assert _gate(report, 'Counted gate 0').passed is True


def test_a_table_tag_matching_an_own_tag_by_its_qualified_name_is_counted_once():
    own = {'gov/owned_by_team': True, 'owned_by_team': True}
    entity = {'tags': dict(own), 'tag_count': 1, 'has_tags': True}

    evaluator_module._merge_uc_view(
        entity, {'tags': {'gov/owned_by_team': True, 'stage': 'gold'}}, {enr.TAGS})

    assert (entity['tag_count'], entity['has_tags']) == (2, True)
    # HAS_TAG reads the union as before
    assert set(entity['tags']) == {'gov/owned_by_team', 'owned_by_team', 'stage'}


def test_a_table_tag_matching_an_ambiguous_own_name_is_counted_once():
    # Two own tags named pii in two namespaces: keyed by qualified name only
    entity = {'tags': {'a/pii': True, 'b/pii': True}, 'tag_count': 2, 'has_tags': True}

    evaluator_module._merge_uc_view(entity, {'tags': {'pii': True}}, {enr.TAGS})

    assert entity['tag_count'] == 2
