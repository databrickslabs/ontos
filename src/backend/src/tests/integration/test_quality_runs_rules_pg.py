"""A run's measurements when the rules they measured are deleted or recreated, on Postgres (#1102).

A run writes one row per rule, all with the run's id, and ``ux_quality_items_run``
keeps a run to one row per source, dimension and rule. Deleting a rule clears the
row's ``check_id`` (``ON DELETE SET NULL``), so the index must not key such rows on
the cleared link: two of them would collide, and the delete (or a contract save that
recreates the rules) would fail. SQLite doesn't enforce the foreign key, so this runs
on Postgres only, in a throwaway schema (``create_all``), and auto-skips without
``SEARCH_TEST_PG_URL``::

    SEARCH_TEST_PG_URL=postgresql+psycopg2://user:pw@localhost:5432/db \\
        hatch -e dev run pytest src/tests/integration/test_quality_runs_rules_pg.py
"""
import os
import threading
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src.common.database import Base
from src.controller.quality_manager import QualityManager
from src.db_models.data_contracts import DataContractDb, DataQualityCheckDb, SchemaObjectDb, SchemaPropertyDb
from src.db_models.quality import QualityItemDb
from src.models.quality import CheckResult

_PG_URL = os.environ.get('SEARCH_TEST_PG_URL')

pytestmark = pytest.mark.skipif(not _PG_URL, reason='SEARCH_TEST_PG_URL not set')

MEASURED = datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc)


@pytest.fixture
def pg():
    """A session factory on a fresh schema (create_all), dropped afterwards."""
    schema = f'dq_runs_it_{uuid.uuid4().hex[:8]}'
    admin = create_engine(_PG_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(_PG_URL, future=True, connect_args={'options': f'-csearch_path={schema}'})
    try:
        Base.metadata.create_all(bind=engine)
        yield sessionmaker(bind=engine, future=True, autoflush=False)
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def _rule(obj, name, metric, dimension, column=None, **extra):
    return DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, property_id=column.id if column else None,
                              name=name, type='library', metric=metric, dimension=dimension, **extra)


@pytest.fixture
def contract(pg):
    """A contract with two completeness rules (one per column) and a coverage rule."""
    with pg() as db:
        cid = str(uuid.uuid4())
        db.add(DataContractDb(id=cid, name=f'orders-{uuid.uuid4().hex[:6]}', version='1.0.0',
                              status='draft', api_version='v3.1.0', created_by='test@example.com'))
        db.flush()
        obj = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=cid, name='orders')
        db.add(obj)
        db.flush()
        order_id = SchemaPropertyDb(id=str(uuid.uuid4()), object_id=obj.id, name='order_id', required=True,
                                    logical_type='string')
        customer_id = SchemaPropertyDb(id=str(uuid.uuid4()), object_id=obj.id, name='customer_id',
                                       required=True, logical_type='string')
        db.add_all([order_id, customer_id])
        db.flush()
        rules = {
            'order_id': _rule(obj, 'order_id not null', 'nullValues', 'completeness', order_id, must_be='0'),
            'customer_id': _rule(obj, 'customer_id not null', 'nullValues', 'completeness', customer_id,
                                 must_be='0'),
            'rows': _rule(obj, 'rows', 'rowCount', 'coverage', must_be_gt='0'),
        }
        db.add_all(rules.values())
        db.commit()
        return {'cid': cid, 'object_id': obj.id, 'order_id': order_id.id,
                'rules': {k: r.id for k, r in rules.items()}}


def _run(db, contract, run_id, keys=('order_id', 'customer_id'), manager=None):
    return (manager or QualityManager()).record_check_results(
        db, contract_id=contract['cid'], source='dqx', measured_at=MEASURED, external_run_id=run_id,
        results=[CheckResult(check_id=contract['rules'][k], score_percent=90.0 + i) for i, k in enumerate(keys)],
        user_email='job@x')


def _rows(pg):
    with pg() as db:
        return sorted(((r.check_id, r.check_fingerprint, r.external_run_id, r.score_percent)
                       for r in db.query(QualityItemDb).all()), key=str)


def _delete_rules(pg, *ids):
    with pg() as db:
        db.execute(text('DELETE FROM data_contract_quality_checks WHERE id = ANY(:ids)'), {'ids': list(ids)})
        db.commit()


def test_deleting_the_rules_of_a_run_keeps_its_measurements(pg, contract):
    with pg() as db:
        _run(db, contract, 'run-1')

    # both rules are completeness rules: their rows only differed by the rule
    _delete_rules(pg, contract['rules']['order_id'], contract['rules']['customer_id'])

    rows = _rows(pg)
    assert sorted((check, run, score) for check, _fp, run, score in rows) == [
        (None, 'run-1', 90.0), (None, 'run-1', 91.0)]
    assert all(fp for _check, fp, _run_id, _score in rows)  # the fingerprints are kept


def test_a_run_posted_again_after_its_rules_were_recreated_adds_nothing(pg, contract):
    with pg() as db:
        _run(db, contract, 'run-1')
    columns = ('object_id', 'property_id', 'name', 'type', 'metric', 'must_be', 'dimension')
    with pg() as db:  # the same rules again, under new row ids
        recreated = {key: {c: getattr(db.get(DataQualityCheckDb, contract['rules'][key]), c) for c in columns}
                     for key in ('order_id', 'customer_id')}
    _delete_rules(pg, contract['rules']['order_id'], contract['rules']['customer_id'])
    with pg() as db:
        for values in recreated.values():
            values['id'] = str(uuid.uuid4())
            db.add(DataQualityCheckDb(**values))
        db.commit()
    contract = {**contract, 'rules': {**contract['rules'], **{k: v['id'] for k, v in recreated.items()}}}

    with pg() as db:
        again = _run(db, contract, 'run-1')

    rows = _rows(pg)
    assert len(rows) == 2, rows  # the run's rows of the deleted rules, now the recreated rules'
    assert sorted(i.check_id for i in again) == sorted(v['id'] for v in recreated.values())
    assert sorted(check for check, *_ in rows) == sorted(v['id'] for v in recreated.values())


def test_an_older_run_posted_again_after_a_newer_one_adds_nothing(pg, contract):
    with pg() as db:
        _run(db, contract, 'run-1', keys=('order_id',))
    columns = ('object_id', 'property_id', 'name', 'type', 'metric', 'must_be', 'dimension')
    with pg() as db:
        values = {c: getattr(db.get(DataQualityCheckDb, contract['rules']['order_id']), c) for c in columns}
    _delete_rules(pg, contract['rules']['order_id'])
    with pg() as db:  # the rule again, and a newer run measures it
        values['id'] = str(uuid.uuid4())
        db.add(DataQualityCheckDb(**values))
        db.commit()
    recreated = {**contract, 'rules': {**contract['rules'], 'order_id': values['id']}}
    with pg() as db:
        QualityManager().record_check_results(
            db, contract_id=contract['cid'], source='dqx', measured_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
            external_run_id='run-2', results=[CheckResult(check_id=values['id'], score_percent=50.0)],
            user_email='job@x')

    with pg() as db:  # the older run again: its old row stays the deleted rule's
        _run(db, recreated, 'run-1', keys=('order_id',))

    assert sorted(((check, run) for check, _fp, run, _score in _rows(pg)), key=str) == sorted(
        [(None, 'run-1'), (values['id'], 'run-2')], key=str)


def test_a_run_posted_again_is_a_no_op(pg, contract):
    with pg() as db:
        first = _run(db, contract, 'run-1')
    with pg() as db:
        again = _run(db, contract, 'run-1')
    assert [i.id for i in again] == [i.id for i in first]
    assert len(_rows(pg)) == 2


def _copy(pg, contract, key):
    """The rule again under another row id and name (another contract rule, one fingerprint)."""
    with pg() as db:
        old = db.get(DataQualityCheckDb, contract['rules'][key])
        copy = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=old.object_id, property_id=old.property_id,
                                  name=f'{old.name} (copy)', type=old.type, metric=old.metric, must_be=old.must_be,
                                  dimension=old.dimension)
        db.add(copy)
        db.commit()
        return copy.id


def test_deleting_two_rules_of_one_fingerprint_measured_by_a_run(pg, contract):
    copy = _copy(pg, contract, 'order_id')
    with pg() as db:
        _run(db, {**contract, 'rules': {**contract['rules'], 'copy': copy}}, 'run-1', keys=('order_id', 'copy'))

    _delete_rules(pg, contract['rules']['order_id'], copy)

    assert [check for check, *_ in _rows(pg)] == [None, None]


# ── through the API: the contract editor's save ─────────────────────────────

@pytest.fixture
def pg_client(client, db_session, pg):
    """The API client on the Postgres schema: requests and managers use its sessions,
    with the test database's roles (which grant the test user its permissions)."""
    from sqlalchemy import inspect as sa_inspect

    from src.app import app
    from src.common import database, dependencies
    from src.db_models.settings import AppRoleDb

    columns = [c.key for c in sa_inspect(AppRoleDb).mapper.column_attrs]
    with pg() as db:
        for role in db_session.query(AppRoleDb).all():
            db.add(AppRoleDb(**{c: getattr(role, c) for c in columns}))
        db.commit()

    sessions = []

    def session():
        db = pg()
        sessions.append(db)
        return db

    def override_get_db():
        db = session()
        try:
            yield db
        finally:
            db.close()

    get_dbs = {database.get_db, dependencies.get_db}
    previous = {f: app.dependency_overrides.get(f) for f in get_dbs}
    previous_factory = database._MANAGER_FACTORY_OVERRIDE
    for f in get_dbs:
        app.dependency_overrides[f] = override_get_db
    database.override_manager_session_factory(session)
    try:
        yield client
    finally:
        database.override_manager_session_factory(previous_factory)
        for f, override in previous.items():
            if override is not None:
                app.dependency_overrides[f] = override
        for db in sessions:
            db.close()


def _schema_save(pg_client, contract):
    """The editor's schema save: the table and its columns, which recreates them and their rules."""
    return pg_client.put(f"/api/data-contracts/{contract['cid']}", json={'schema': [{
        'name': 'orders', 'properties': [
            {'name': 'order_id', 'logicalType': 'string', 'required': True},
            {'name': 'customer_id', 'logicalType': 'string', 'required': True},
        ]}]})


def _current_rules(pg, cid):
    with pg() as db:
        return {c.name: c.id for c in db.query(DataQualityCheckDb).join(
            SchemaObjectDb, DataQualityCheckDb.object_id == SchemaObjectDb.id).filter(
            SchemaObjectDb.contract_id == cid)}


def test_a_contract_schema_save_after_a_run_keeps_and_relinks_its_measurements(pg, contract, pg_client):
    with pg() as db:
        _run(db, contract, 'run-1')

    saved = _schema_save(pg_client, contract)

    assert saved.status_code == 200, saved.text
    rules = _current_rules(pg, contract['cid'])
    assert sorted(check for check, *_ in _rows(pg)) == sorted(
        [rules['order_id not null'], rules['customer_id not null']])

    # and the run posted again changes nothing
    with pg() as db:
        _run(db, {**contract, 'rules': {'order_id': rules['order_id not null'],
                                       'customer_id': rules['customer_id not null']}}, 'run-1')
    assert len(_rows(pg)) == 2


def test_a_rule_list_save_that_drops_the_measured_rules(pg, contract, pg_client):
    with pg() as db:
        _run(db, contract, 'run-1')
    model = pg_client.get(f"/api/data-contracts/{contract['cid']}")
    assert model.status_code == 200, model.text
    kept = [r for r in model.json()['qualityRules'] if r['name'] == 'rows']

    saved = pg_client.put(f"/api/data-contracts/{contract['cid']}", json={'qualityRules': kept})

    assert saved.status_code == 200, saved.text
    assert [check for check, *_ in _rows(pg)] == [None, None]


def test_a_save_that_would_link_two_rows_of_a_run_to_one_rule(pg, contract, pg_client):
    # a run measured the rule and its copy (one fingerprint); the save keeps the rule only
    copy = _copy(pg, contract, 'order_id')
    with pg() as db:
        _run(db, {**contract, 'rules': {**contract['rules'], 'copy': copy}}, 'run-1', keys=('order_id', 'copy'))
    model = pg_client.get(f"/api/data-contracts/{contract['cid']}")
    kept = [r for r in model.json()['qualityRules'] if not r['name'].endswith('(copy)')]
    assert len(kept) == len(model.json()['qualityRules']) - 1

    saved = pg_client.put(f"/api/data-contracts/{contract['cid']}", json={'qualityRules': kept})

    assert saved.status_code == 200, saved.text
    # the rule keeps its own row; the copy's row stays without a rule
    assert sorted((check or '') for check, *_ in _rows(pg)) == sorted(['', contract['rules']['order_id']])


# ── two runs at once ────────────────────────────────────────────────────────

def _at_once(pg, contract, runs, monkeypatch):
    """Posts the runs in parallel threads (their own sessions), all arriving at the
    first lock together."""
    barrier = threading.Barrier(len(runs), timeout=10)
    original = QualityManager.lock_contract_rules

    def lock(db, contract_id):
        barrier.wait()
        return original(db, contract_id)

    monkeypatch.setattr(QualityManager, 'lock_contract_rules', staticmethod(lock))
    errors = []

    def post(run_id, keys):
        try:
            with pg() as db:
                _run(db, contract, run_id, keys=keys)
        except Exception as e:  # pragma: no cover - the failure being tested
            errors.append(e)

    threads = [threading.Thread(target=post, args=run) for run in runs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return errors


def test_two_runs_with_their_rules_in_opposite_orders_both_land(pg, contract, monkeypatch):
    # two lock keys (two dimensions), taken in opposite orders by the two posts
    errors = _at_once(pg, contract, [('run-a', ('order_id', 'rows')), ('run-b', ('rows', 'order_id'))],
                      monkeypatch)
    assert errors == []
    runs = {run for _check, _fp, run, _score in _rows(pg)}
    assert len(_rows(pg)) == 2 and len(runs) == 1  # one row per rule, of the later run


def test_one_run_posted_twice_at_once_is_one_row_per_rule(pg, contract, monkeypatch):
    errors = _at_once(pg, contract, [('run-1', ('order_id', 'customer_id'))] * 2, monkeypatch)
    assert errors == []
    assert [run for _check, _fp, run, _score in _rows(pg)] == ['run-1', 'run-1']
