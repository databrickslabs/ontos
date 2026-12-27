"""Source-aware quality rollup, idempotent per run (#1102).

- Each source's latest measurement per dimension (and per rule, #898) is kept;
  the dimension score combines the sources (``utils/quality_rollup``).
- A measurement with an ``external_run_id`` is upserted on (entity, source,
  dimension, rule): a re-post of the same run is a no-op, a newer run updates the
  row in place, an older run changes nothing. Sources listed for history append
  a row per run instead.
- Measurements without a run id (manual entries, rows written before) are
  appended and left alone, as before.
"""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from src.controller.quality_manager import QualityManager
from src.db_models.data_contracts import DataContractDb, DataQualityCheckDb, SchemaObjectDb, SchemaPropertyDb
from src.db_models.data_products import DataProductDb, OutputPortDb
from src.db_models.quality import QualityItemDb
from src.models.quality import CheckResult, QualityItemCreate
from src.utils.quality_rollup import combine_sources, rollup

T0 = datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc)


def _row(dimension, source, score, at=T0, entity=('data_contract', 'c1'), check_id=None):
    return SimpleNamespace(entity_type=entity[0], entity_id=entity[1], dimension=dimension, source=source,
                           score_percent=score, measured_at=at, check_id=check_id)


# ── the combination rule (pure) ─────────────────────────────────────────────

def test_the_sources_of_a_dimension_are_averaged_each_counting_once():
    assert combine_sources({'dqx': 90.0, 'dbt': 70.0}) == 80.0
    result = rollup([
        _row('completeness', 'dqx', 100.0, check_id='r1'),
        _row('completeness', 'dqx', 80.0, check_id='r2'),   # dqx: 90 over its two rules
        _row('completeness', 'dbt', 70.0),
    ])
    assert result.by_dimension == {'completeness': 80.0}
    assert result.by_source == {'dqx': 90.0, 'dbt': 70.0}
    assert result.overall == 80.0


def test_each_source_keeps_its_latest_value():
    result = rollup([
        _row('completeness', 'dqx', 50.0, at=T0),
        _row('completeness', 'dqx', 90.0, at=T0 + timedelta(hours=1)),
        _row('completeness', 'manual', 70.0, at=T0 + timedelta(hours=2)),  # later, another source
    ])
    assert result.by_source == {'dqx': 90.0, 'manual': 70.0}
    assert result.by_dimension == {'completeness': 80.0}
    assert result.latest == T0 + timedelta(hours=2)


def test_each_rule_keeps_its_latest_value_and_ties_are_averaged():
    result = rollup([
        _row('completeness', 'dqx', 10.0, at=T0, check_id='r1'),
        _row('completeness', 'dqx', 100.0, at=T0 + timedelta(hours=1), check_id='r1'),
        _row('completeness', 'dqx', 60.0, at=T0, check_id='r2'),  # r2's latest is older: still counts
        _row('accuracy', 'manual', 40.0),
        _row('accuracy', 'manual', 60.0),  # same moment, no rule: averaged
    ])
    assert result.by_dimension == {'completeness': 80.0, 'accuracy': 50.0}
    assert result.overall == 65.0


def test_entities_of_a_product_each_count_once_per_source():
    result = rollup([
        _row('completeness', 'dqx', 100.0, entity=('data_contract', 'c1')),
        _row('completeness', 'dqx', 50.0, entity=('data_contract', 'c2')),
        _row('completeness', 'manual', 30.0, entity=('data_product', 'p1')),
    ])
    assert result.by_source == {'dqx': 75.0, 'manual': 30.0}
    # the dimension: each (entity, source) once: (100 + 50 + 30) / 3
    assert result.by_dimension == {'completeness': 60.0}


def test_nothing_measured():
    result = rollup([])
    assert (result.overall, result.by_dimension, result.by_source, result.latest) == (0.0, {}, {}, None)


# ── the store ───────────────────────────────────────────────────────────────

def _create(db, manager=None, **fields):
    values = dict(entity_type='data_contract', entity_id='c1', dimension='completeness', source='dqx',
                  score_percent=90.0)
    values.update(fields)
    return (manager or QualityManager()).create(db, data=QualityItemCreate(**values), user_email='job@x')


def _count(db, **filters):
    db.expire_all()
    return db.query(QualityItemDb).filter_by(**filters).count()


def test_two_sources_on_one_dimension_both_count_in_the_entity_summary(db_session):
    _create(db_session, source='dqx', score_percent=90.0, measured_at=T0)
    _create(db_session, source='dbt', score_percent=70.0, measured_at=T0 + timedelta(hours=1))

    summary = QualityManager().summarize(db_session, entity_type='data_contract', entity_id='c1')

    assert summary.by_source == {'dqx': 90.0, 'dbt': 70.0}
    assert summary.by_dimension == {'completeness': 80.0}
    assert summary.overall_score_percent == 80.0


def test_reposting_a_run_creates_no_row(db_session):
    first = _create(db_session, external_run_id='run-1', score_percent=90.0)
    again = _create(db_session, external_run_id='run-1', score_percent=90.0)

    assert again.id == first.id
    assert _count(db_session, entity_id='c1') == 1


def test_a_newer_run_of_the_source_updates_in_place(db_session):
    first = _create(db_session, external_run_id='run-1', score_percent=90.0, measured_at=T0)
    newer = _create(db_session, external_run_id='run-2', score_percent=95.0, measured_at=T0 + timedelta(days=1))

    assert newer.id == first.id
    assert (newer.external_run_id, newer.score_percent) == ('run-2', 95.0)
    assert _count(db_session, entity_id='c1') == 1


def test_an_older_run_arriving_late_changes_nothing(db_session):
    _create(db_session, external_run_id='run-2', score_percent=95.0, measured_at=T0 + timedelta(days=1))
    late = _create(db_session, external_run_id='run-1', score_percent=10.0, measured_at=T0)

    assert (late.external_run_id, late.score_percent) == ('run-2', 95.0)
    assert _count(db_session, entity_id='c1') == 1


def test_runs_of_other_sources_and_dimensions_are_kept_apart(db_session):
    _create(db_session, external_run_id='run-1', source='dqx')
    _create(db_session, external_run_id='run-1', source='dbt')
    _create(db_session, external_run_id='run-1', source='dqx', dimension='accuracy')
    assert _count(db_session, entity_id='c1') == 3


def test_manual_items_and_rows_without_a_run_are_appended_and_left_alone(db_session):
    manual = [_create(db_session, source='manual', score_percent=s) for s in (50.0, 60.0)]
    legacy = _create(db_session, source='dqx', score_percent=40.0, measured_at=T0)  # written before #1102
    _create(db_session, source='dqx', external_run_id='run-1', score_percent=99.0,
            measured_at=T0 + timedelta(days=1))

    assert len({m.id for m in manual}) == 2
    db_session.expire_all()
    assert db_session.get(QualityItemDb, legacy.id).score_percent == 40.0
    assert _count(db_session, entity_id='c1') == 4


def test_a_history_source_appends_a_row_per_run_and_ignores_reposts(db_session):
    manager = QualityManager(history_sources={'dbt'})
    _create(db_session, manager, source='dbt', external_run_id='run-1', measured_at=T0)
    _create(db_session, manager, source='dbt', external_run_id='run-2', measured_at=T0 + timedelta(days=1))
    _create(db_session, manager, source='dbt', external_run_id='run-2', measured_at=T0 + timedelta(days=1))
    # other sources still update in place
    _create(db_session, manager, source='dqx', external_run_id='run-1', measured_at=T0)
    _create(db_session, manager, source='dqx', external_run_id='run-2', measured_at=T0 + timedelta(days=1))

    assert _count(db_session, entity_id='c1', source='dbt') == 2
    assert _count(db_session, entity_id='c1', source='dqx') == 1


def test_history_sources_come_from_the_settings(monkeypatch):
    from src.common.config import get_settings

    monkeypatch.setattr(get_settings(), 'QUALITY_HISTORY_SOURCES', ' dbt, Soda ', raising=False)
    assert QualityManager().history_sources == {'dbt', 'soda'}


def test_the_database_refuses_a_second_row_of_one_run(db_session):
    def row():
        return QualityItemDb(entity_type='data_contract', entity_id='c1', dimension='completeness',
                             source='dqx', score_percent=1.0, external_run_id='run-1')
    db_session.add(row())
    db_session.flush()
    db_session.add(row())
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


@pytest.fixture
def contract(db_session):
    cid = str(uuid.uuid4())
    db_session.add(DataContractDb(id=cid, name=f'orders-{uuid.uuid4().hex[:6]}', version='1.0.0',
                                  status='draft', api_version='v3.1.0'))
    db_session.flush()
    obj = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=cid, name='orders')
    db_session.add(obj)
    db_session.flush()
    col = SchemaPropertyDb(id=str(uuid.uuid4()), object_id=obj.id, name='order_id', logical_type='string')
    db_session.add(col)
    db_session.flush()
    rules = [DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, property_id=col.id, name=n,
                                type='library', metric=m, must_be='0', dimension='completeness')
             for n, m in (('no nulls', 'nullValues'), ('no missing', 'missingValues'))]
    db_session.add_all(rules)
    db_session.commit()
    return cid, [r.id for r in rules]


def _run(db, cid, run_id, scores, at):
    return QualityManager().record_check_results(
        db, contract_id=cid, source='dqx', measured_at=at, external_run_id=run_id,
        results=[CheckResult(check_id=rule, score_percent=score) for rule, score in scores], user_email='job@x')


def test_a_run_of_several_rules_is_one_row_per_rule_updated_per_run(db_session, contract):
    cid, (r1, r2) = contract
    first = _run(db_session, cid, 'run-1', [(r1, 100.0), (r2, 60.0)], T0)
    assert _run(db_session, cid, 'run-1', [(r1, 100.0), (r2, 60.0)], T0)[0].id == first[0].id
    newer = _run(db_session, cid, 'run-2', [(r1, 90.0), (r2, 70.0)], T0 + timedelta(days=1))

    assert {i.id for i in newer} == {i.id for i in first}
    assert _count(db_session, entity_id=cid) == 2
    summary = QualityManager().summarize(db_session, entity_type='data_contract', entity_id=cid)
    assert summary.by_dimension == {'completeness': 80.0}


def test_the_product_rollup_is_source_aware(db_session, contract):
    cid, (r1, _r2) = contract
    pid = str(uuid.uuid4())
    db_session.add(DataProductDb(id=pid, name='p', version='1.0.0', status='draft'))
    db_session.flush()
    db_session.add(OutputPortDb(id=str(uuid.uuid4()), product_id=pid, name='out', version='1.0.0', contract_id=cid))
    db_session.commit()
    _run(db_session, cid, 'run-1', [(r1, 90.0)], T0)
    _create(db_session, entity_id=cid, source='manual', score_percent=70.0, measured_at=T0 + timedelta(hours=1))

    product = SimpleNamespace(id=pid, outputPorts=[SimpleNamespace(contractId=cid)])
    summary = QualityManager().aggregate_for_product(db_session, product=product)

    assert summary.by_source == {'dqx': 90.0, 'manual': 70.0}
    assert summary.by_dimension == {'completeness': 80.0}


def test_a_concurrent_post_of_a_run_keeps_the_rest_of_the_transaction(db_session):
    """The run's row was written meanwhile (another request): the insert is
    refused by the index, and only its savepoint is rolled back."""
    manager = QualityManager()
    kept = QualityItemDb(entity_type='data_contract', entity_id='c1', dimension='accuracy', source='dqx',
                         score_percent=1.0, external_run_id='run-1')
    db_session.add(kept)
    db_session.add(QualityItemDb(entity_type='data_contract', entity_id='c1', dimension='completeness',
                                 source='dqx', score_percent=2.0, external_run_id='run-1'))
    db_session.flush()

    obj, outcome = manager._insert(db_session, dict(
        entity_type='data_contract', entity_id='c1', dimension='completeness', source='dqx',
        score_percent=3.0, external_run_id='run-1', check_id=None))

    assert (outcome, obj.score_percent) == ('unchanged', 2.0)
    db_session.commit()
    assert _count(db_session, entity_id='c1') == 2
    assert db_session.get(QualityItemDb, kept.id) is not None


def test_the_summary_reads_only_the_latest_rows(db_session):
    manager = QualityManager(history_sources={'dbt'})
    for day in range(5):
        _create(db_session, manager, source='dbt', external_run_id=f'run-{day}', score_percent=10.0 * day,
                measured_at=T0 + timedelta(days=day))
    latest = manager._repo.latest_for_entities(db_session, [('data_contract', 'c1')])
    assert [r.external_run_id for r in latest] == ['run-4']
    summary = manager.summarize(db_session, entity_type='data_contract', entity_id='c1')
    assert (summary.items_count, summary.by_source) == (5, {'dbt': 40.0})
