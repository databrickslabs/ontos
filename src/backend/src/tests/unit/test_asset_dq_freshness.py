"""Data quality freshness of table assets (#2125).

The asset entity dict has ``last_dq_run_at`` (the latest ``measured_at`` of the
asset's quality items, any source), ``days_since_last_dq_run`` (whole days at
evaluation time) and ``dq_run_source``. A gate ``ASSERT
obj.days_since_last_dq_run <= 7`` passes on a recent run and fails on a stale
one, with a coded reason: no run found, or the last run's age. The asset is
evaluated again when a quality item is written, and in the nightly run.
"""
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from databricks.sdk.service.catalog import TableInfo

from src.common.compliance_dsl import evaluate_rule_on_object
from src.controller import maturity_bulk_evaluator as bulk
from src.controller.entity_dict_builder import build_asset_dict
from src.controller.maturity_evaluator import MaturityEvaluator
from src.controller.quality_manager import QualityManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.maturity import MaturitySnapshotDb
from src.models.quality import QualityItemCreate
from src.repositories.maturity_repository import maturity_repo

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
GATE = 'ASSERT obj.days_since_last_dq_run <= 7'


@pytest.fixture(autouse=True)
def clock():
    """The evaluation's clock, moved by the tests."""
    state = {'now': NOW}
    with patch('src.controller.entity_dict_builder.dq_clock', lambda: state['now']):
        yield state


def _type(db, name='Table'):
    existing = db.query(AssetTypeDb).filter_by(name=name).first()
    if existing:
        return existing
    asset_type = AssetTypeDb(id=uuid.uuid4(), name=name)
    db.add(asset_type)
    db.flush()
    return asset_type


def _asset(db, location=None):
    asset = AssetDb(id=uuid.uuid4(), name='orders', asset_type_id=_type(db).id, platform='databricks',
                    location=location or f'main.sales.orders_{uuid.uuid4().hex[:6]}', status='active')
    db.add(asset)
    db.flush()
    return asset


def _ws():
    ws = MagicMock()
    ws.tables.get.return_value = TableInfo(full_name='main.sales.orders', columns=[])
    return ws


def _measure(db, asset, *, days_ago, source='dqx', run=None):
    return QualityManager().create(db, data=QualityItemCreate(
        entity_type='asset', entity_id=str(asset.id), dimension='completeness', source=source,
        score_percent=99.0, measured_at=NOW - timedelta(days=days_ago), external_run_id=run,
    ), user_email='job@x')


def _dict(db, asset):
    return build_asset_dict(db, str(asset.id), get_workspace_client=_ws)


def _gate_level(db, rule=GATE):
    level = maturity_repo.create(db, name='Monitored', level_order=1, entity_type='Asset')
    policy = CompliancePolicyDb(id=str(uuid.uuid4()), name='DQ ran this week', rule=rule, is_active=True)
    db.add(policy)
    db.flush()
    maturity_repo.add_gate(db, maturity_level_id=level.id, compliance_policy_id=policy.id, display_order=0)
    db.flush()
    return level


def _evaluate(db, asset):
    return MaturityEvaluator(_ws()).evaluate(db, entity_type='Asset', entity_id=str(asset.id), persist=False)


# ── the fields ──────────────────────────────────────────────────────────────

def test_a_run_three_days_ago_passes_a_seven_day_gate(db_session):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=3)

    d = _dict(db_session, asset)

    assert d['days_since_last_dq_run'] == 3
    assert d['dq_run_source'] == 'dqx'
    assert d['last_dq_run_at'] == NOW - timedelta(days=3)
    assert d['last_dq_run_at'].tzinfo is not None  # aware UTC on every database
    assert evaluate_rule_on_object(GATE, d)[0] is True


def test_the_same_table_nine_days_later_fails_after_the_next_evaluation(db_session, clock):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=3)
    _gate_level(db_session)
    assert _evaluate(db_session, asset).achieved_level_order == 1

    clock['now'] = NOW + timedelta(days=6)  # the run is 9 days old now
    report = _evaluate(db_session, asset)

    assert report.achieved_level_order is None  # no level reached
    gate = report.levels[0].gates[0]
    assert gate.message_code == 'maturity_dq_run_stale'
    assert gate.message_params['days'] == 9 and gate.message_params['source'] == 'dqx'


def test_days_are_whole_days(db_session, clock):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=0)
    clock['now'] = NOW + timedelta(days=6, hours=23)
    assert _dict(db_session, asset)['days_since_last_dq_run'] == 6


def test_a_run_in_the_future_is_zero_days_old(db_session):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=-2)
    assert _dict(db_session, asset)['days_since_last_dq_run'] == 0


def test_an_older_item_does_not_move_the_last_run_back(db_session):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=1)
    _measure(db_session, asset, days_ago=20, source='manual')  # posted later, measured earlier

    d = _dict(db_session, asset)

    assert (d['days_since_last_dq_run'], d['dq_run_source']) == (1, 'dqx')


def test_the_latest_of_two_sources_is_named(db_session):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=5, source='dqx')
    _measure(db_session, asset, days_ago=2, source='soda')

    d = _dict(db_session, asset)

    assert (d['days_since_last_dq_run'], d['dq_run_source']) == (2, 'soda')


def test_an_asset_without_items_has_null_fields_and_fails_with_no_run_found(db_session):
    asset = _asset(db_session)
    d = _dict(db_session, asset)
    assert (d['last_dq_run_at'], d['days_since_last_dq_run'], d['dq_run_source']) == (None, None, None)
    assert evaluate_rule_on_object(GATE, d)[0] is False

    _gate_level(db_session)
    gate = _evaluate(db_session, asset).levels[0].gates[0]

    assert gate.passed is False and gate.evaluated is True
    assert gate.message_code == 'maturity_dq_no_run'
    assert 'No data quality run was found' in gate.message
    assert 'null' not in gate.message.lower()


def test_a_gate_on_last_dq_run_at_presence_says_no_run_found_too(db_session):
    asset = _asset(db_session)
    _gate_level(db_session, rule='ASSERT obj.has_dq_run = True')
    gate = _evaluate(db_session, asset).levels[0].gates[0]
    assert gate.message_code == 'maturity_dq_no_run'
    _measure(db_session, asset, days_ago=1)
    assert _evaluate(db_session, asset).levels[0].gates[0].passed is True


def test_other_gates_keep_their_message(db_session):
    asset = _asset(db_session)
    _gate_level(db_session, rule="ASSERT obj.description != ''")
    gate = _evaluate(db_session, asset).levels[0].gates[0]
    assert gate.message_code is None and gate.message.startswith('Assertion failed')


def test_a_gate_that_fails_on_another_clause_gets_no_age(db_session):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=1)
    _gate_level(db_session, rule="ASSERT obj.days_since_last_dq_run <= 7 AND obj.name = 'other'")
    gate = _evaluate(db_session, asset).levels[0].gates[0]
    assert gate.passed is False
    assert gate.message_code is None and gate.message.startswith('Assertion failed')


def test_a_gate_on_another_source_gets_no_age(db_session):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=1, source='soda')
    _gate_level(db_session, rule="ASSERT obj.dq_run_source = 'dqx'")
    gate = _evaluate(db_session, asset).levels[0].gates[0]
    assert gate.passed is False and gate.message_code is None


def test_a_stale_run_that_also_fails_another_clause_gets_no_age(db_session):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=9)
    _gate_level(db_session, rule="ASSERT obj.days_since_last_dq_run <= 7 AND obj.name = 'other'")
    assert _evaluate(db_session, asset).levels[0].gates[0].message_code is None


def test_a_stale_run_under_a_combined_rule_gets_its_age(db_session):
    asset = _asset(db_session)
    _measure(db_session, asset, days_ago=9)
    _gate_level(db_session, rule="ASSERT obj.days_since_last_dq_run <= 7 AND obj.name = 'orders'")
    gate = _evaluate(db_session, asset).levels[0].gates[0]
    assert gate.message_code == 'maturity_dq_run_stale' and gate.message_params['days'] == 9


# ── evaluation on write and at night ────────────────────────────────────────

@pytest.fixture
def same_session(db_session):
    @contextmanager
    def _session():
        yield db_session

    with patch('src.common.database.get_db_session', _session):
        yield db_session


def _snapshots(db, asset):
    db.expire_all()
    return [s.achieved_level_order for s in db.query(MaturitySnapshotDb)
            .filter_by(entity_type='Asset', entity_id=str(asset.id))
            .order_by(MaturitySnapshotDb.evaluated_at)]


def test_a_quality_item_of_an_asset_evaluates_it_again(same_session):
    from src.routes.quality_routes import schedule_asset_evaluation

    asset = _asset(same_session)
    _gate_level(same_session)
    tasks = MagicMock()
    schedule_asset_evaluation(same_session, tasks, request=MagicMock(), entity_type='asset',
                              entity_id=str(asset.id), user_email='job@x')
    (call,) = tasks.add_task.call_args_list
    func, args, kwargs = call.args[0], call.args[1:], call.kwargs
    assert args == (str(asset.id),) and kwargs['evaluated_by'] == 'job@x'

    _measure(same_session, asset, days_ago=1)
    # the scheduled task, run with a stub workspace
    func(*args, workspace_client=_ws(), evaluated_by='job@x')

    assert _snapshots(same_session, asset) == [1]


def test_a_burst_of_writes_queues_one_evaluation(db_session):
    from src.routes import quality_routes

    tasks = MagicMock()
    for _ in range(5):
        quality_routes.schedule_asset_evaluation(db_session, tasks, request=MagicMock(), entity_type='Asset',
                                                 entity_id='a-1', user_email='job@x')
    (call,) = tasks.add_task.call_args_list
    # once it starts, the next write queues another
    with patch('src.controller.maturity_evaluator.evaluate_asset_maturity_on_change') as evaluate:
        call.args[0](*call.args[1:], **call.kwargs)
    evaluate.assert_called_once()
    quality_routes.schedule_asset_evaluation(db_session, tasks, request=MagicMock(), entity_type='asset',
                                             entity_id='a-1', user_email='job@x')
    assert tasks.add_task.call_count == 2
    quality_routes._queued_asset_evaluations.discard('a-1')


@pytest.mark.parametrize('entity_type', ['data_contract', 'data_product'])
def test_other_entities_are_not_evaluated_on_write(db_session, entity_type):
    from src.routes.quality_routes import schedule_asset_evaluation

    tasks = MagicMock()
    schedule_asset_evaluation(db_session, tasks, request=MagicMock(), entity_type=entity_type,
                              entity_id='x', user_email='job@x')
    tasks.add_task.assert_not_called()


def test_the_nightly_run_lowers_a_stale_asset(db_session, clock):
    asset = _asset(db_session, location='dqnight.sales.orders')
    _measure(db_session, asset, days_ago=3)
    _gate_level(db_session)

    @contextmanager
    def same():
        yield db_session

    def run():
        scope = bulk.normalize_scope('dqnight', None, None)
        snapshot = bulk.start_run(scope, started_by='nightly')
        bulk.execute_run(snapshot['id'], scope, evaluated_by='nightly', session_factory=same,
                         evaluator_factory=lambda: MaturityEvaluator(_ws()))

    run()
    clock['now'] = NOW + timedelta(days=6)
    run()

    assert _snapshots(db_session, asset) == [1, None]  # then no level reached
