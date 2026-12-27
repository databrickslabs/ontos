"""Executors of authored rules (#2236): counting a rule's failing rows, its score,
and how ``DqxExecutor`` handles a table it can't read or a check that fails.

The last test runs ``DqxExecutor`` with DQX on a local Spark session. It needs
pyspark (with a JVM) and DQX, which neither the backend nor CI installs, so it
runs only with ``ONTOS_DQX_SPARK=1`` (see its docstring).
"""
import os
from types import SimpleNamespace

import pytest

from src.controller import dq_executor as ex
from src.utils.odcs_dqx_translator import RuleTarget, translate_rule


def _check(id, **fields):
    base = dict(id=id, name=None, type='library', level=None, metric=None, rule=None, arguments=None,
                unit=None, query=None, engine=None, implementation=None, description=None, origin='contract',
                severity='error', dimension=None, must_be=None, must_not_be=None, must_be_gt=None,
                must_be_ge=None, must_be_lt=None, must_be_le=None, must_be_between_min=None,
                must_be_between_max=None, must_not_between_min=None, must_not_between_max=None)
    base.update(fields)
    return SimpleNamespace(**base)


def _rule(id, prop=None, **fields):
    translated, unmappable = translate_rule(_check(id, **fields), RuleTarget(schema_object='t', property=prop))
    assert unmappable is None, unmappable
    return translated


NULLS = _rule('nulls', 'status', metric='nullValues', must_be='0')
ROWS = _rule('rows', metric='rowCount', must_be_ge='1')


def test_a_rule_flagged_nowhere_passes_with_full_score():
    [nulls, rows] = ex.outcomes('main.s.t', [NULLS, ROWS], 10, {'nulls': (3, False, 'null')})
    assert (nulls.passed, nulls.failed_rows, nulls.score_percent, nulls.kind) == (False, 3, 70.0, 'nullValues')
    assert (rows.passed, rows.failed_rows, rows.score_percent, rows.kind) == (True, 0, 100.0, 'rowCount')


def test_a_skipped_check_is_an_error_without_a_score():
    [nulls] = ex.outcomes('main.s.t', [NULLS], 10, {'nulls': (0, True, "column 'status' not found")})
    assert (nulls.passed, nulls.error_code, nulls.score_percent) == (False, ex.OUTCOME_CHECK_SKIPPED, None)
    assert 'not found' in nulls.message


@pytest.mark.parametrize('total,failed,score', [(0, 0, 100.0), (4, 4, 0.0), (3, 1, 66.67), (2, 5, 0.0)])
def test_the_score_is_the_share_of_rows_that_pass(total, failed, score):
    assert ex.RuleOutcome(check_id='c', fingerprint='f', table='t', kind='k', total_rows=total,
                          failed_rows=failed).score_percent == score


class _Spark:
    def __init__(self, fail_table=False):
        self.fail_table = fail_table

    def table(self, name):
        if self.fail_table:
            raise RuntimeError('TABLE_OR_VIEW_NOT_FOUND')
        return SimpleNamespace(count=lambda: 10)


def test_a_table_that_cannot_be_read_gives_each_rule_an_error():
    outcomes = ex.DqxExecutor(_Spark(fail_table=True), None, engine=object()).run_table('main.s.t', [NULLS, ROWS])
    assert [(o.check_id, o.error_code) for o in outcomes] == [
        ('nulls', ex.OUTCOME_TABLE_UNREADABLE), ('rows', ex.OUTCOME_TABLE_UNREADABLE)]
    assert 'TABLE_OR_VIEW_NOT_FOUND' in outcomes[0].message


def test_a_rule_that_fails_to_run_does_not_take_the_others_down():
    class OneBadRule(ex.DqxExecutor):
        def _flagged(self, df, checks):
            ids = {c['user_metadata']['check_id'] for c in checks}
            if 'rows' in ids:
                raise RuntimeError('AnalysisException')
            return {'nulls': (2, False, 'null')}

    outcomes = OneBadRule(_Spark(), None, engine=object()).run_table('main.s.t', [NULLS, ROWS])
    by_id = {o.check_id: o for o in outcomes}
    assert (by_id['nulls'].failed_rows, by_id['nulls'].error_code) == (2, None)
    assert by_id['rows'].error_code == ex.OUTCOME_CHECK_FAILED


def test_no_rules_runs_nothing():
    assert ex.DqxExecutor(_Spark(fail_table=True), None).run_table('main.s.t', []) == []


@pytest.mark.skipif(not os.environ.get('ONTOS_DQX_SPARK'), reason='needs pyspark with a JVM and DQX: ONTOS_DQX_SPARK=1')
def test_dqx_on_spark_counts_the_failing_rows_of_each_rule():
    """With DQX on a local Spark session: each rule's failing rows, a check DQX
    skips (a missing column), several checks flagging one row (counted once).
    Run in a venv with ``pyspark==3.5.*`` and ``databricks-labs-dqx==0.17.2``
    plus the backend's dependencies, e.g. ``ONTOS_DQX_SPARK=1 pytest -k dqx_on_spark``."""
    from unittest.mock import MagicMock
    from pyspark.sql import SparkSession

    spark = SparkSession.builder.master('local[1]').config('spark.ui.enabled', 'false').getOrCreate()
    rows = [(1, 'open', 1), (2, 'closed', 2), (3, '', 2), (4, 'N/A', None), (5, None, 5), (6, 'Weird', 6)]
    spark.createDataFrame(rows, 'id INT, status STRING, amount INT').createOrReplaceTempView('t')
    rules = [
        NULLS,
        ROWS,
        _rule('both', 'status', metric='invalidValues',
              arguments='{"validValues": ["open", "closed"], "pattern": "^[a-z]+$"}', must_be='0'),
        _rule('dups', 'amount', metric='duplicateValues', must_be='0'),
        _rule('many', metric='rowCount', must_be_ge='10'),
        _rule('gone', 'no_such_column', metric='nullValues', must_be='0'),
    ]
    outcomes = {o.check_id: o for o in ex.DqxExecutor(spark, MagicMock()).run_table('t', rules)}
    assert {k: (o.failed_rows, o.error_code) for k, o in outcomes.items()} == {
        'nulls': (1, None), 'rows': (0, None), 'both': (3, None), 'dups': (2, None), 'many': (6, None),
        'gone': (0, ex.OUTCOME_CHECK_SKIPPED),
    }
    assert {o.total_rows for o in outcomes.values()} == {6}
