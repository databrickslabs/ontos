"""The translator's output is valid DQX check metadata (#2235).

Runs every translatable case of ``test_odcs_dqx_translator`` through DQX's own
validator (``ChecksValidator``: the check block's shape, the criticality, the
function and its argument names and types). DQX is not a backend dependency
(the backend emits plain dicts, and DQX pins ``sqlalchemy<2.1``), so this runs
in the ``dqx`` hatch env, which pins the DQX the job environment uses::

    hatch -e dqx run test

and is skipped where DQX isn't installed.
"""
import os

import pytest

os.environ.setdefault('SPARK_HOME', '/tmp')  # pyspark-client: no Spark needed to import
if os.environ.get('ONTOS_DQX_REQUIRED'):  # the dqx env: a broken install fails the run
    from databricks.labs.dqx import checks_validator
    from databricks.labs.dqx import utils as dqx_utils
else:
    checks_validator = pytest.importorskip('databricks.labs.dqx.checks_validator')
    dqx_utils = pytest.importorskip('databricks.labs.dqx.utils')


def _library_metrics():
    """DQX's ODCS library metrics module, for its ``pattern_problem``. Its package
    needs the datacontract extra (the ODCS model), which this module's pattern
    check doesn't use: the model is stubbed and the file loaded alone."""
    import importlib.util
    import sys
    import types
    from pathlib import Path

    if 'open_data_contract_standard.model' not in sys.modules:
        stub = types.ModuleType('open_data_contract_standard.model')
        stub.DataQuality = stub.SchemaObject = object
        sys.modules.setdefault('open_data_contract_standard', types.ModuleType('open_data_contract_standard'))
        sys.modules['open_data_contract_standard.model'] = stub
    path = Path(dqx_utils.__file__).parent / 'datacontract' / 'library_metrics.py'
    spec = importlib.util.spec_from_file_location('_dqx_library_metrics', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


library_metrics = _library_metrics()

from src.tests.unit import test_odcs_dqx_translator as cases  # noqa: E402
from src.utils import odcs_dqx_translator as tr  # noqa: E402


def _translatable():
    out = []
    for metric, target, arguments, _rows, percent in cases.COUNT_METRICS:
        for operators, field, _ in cases.COMPARATORS:
            for unit in ('rows', 'percent') if percent else ('rows',):
                out.append((f'{metric}-{field}-{unit}',
                            cases._check(metric=metric, arguments=arguments, unit=unit, **operators), target))
    for target, arguments, _keys in cases.DUPLICATE_TARGETS:
        for operators, field, _ in cases.COMPARATORS:
            out.append((f'duplicateValues-{field}-{target.property or "object"}',
                        cases._check(metric='duplicateValues', arguments=arguments, **operators), target))
    for metric, target, arguments, _expected in cases.ZERO:
        out.append((f'{metric}-zero-{arguments}', cases._check(metric=metric, arguments=arguments, must_be='0'), target))
    for operators, field, _ in cases.COMPARATORS:
        out.append((f'sql-{field}', cases._check(
            type='sql', query='SELECT COUNT(*) FROM ${object} WHERE ${property} IS NULL', **operators), cases.COLUMN))
    out.append(('custom', cases._check(type='custom', engine='dqx', implementation=(
        '{"criticality": "warn", "filter": "a > 1", "check": {"function": "is_in_range",'
        ' "arguments": {"column": "amount", "min_limit": 1, "max_limit": 9}}}')), cases.TABLE))
    out.append(('several thresholds', cases._check(metric='rowCount', must_be_ge='1', must_be_lt='9'), cases.TABLE))
    return out


TRANSLATABLE = _translatable()


@pytest.mark.parametrize('label,check,target', TRANSLATABLE, ids=[t[0] for t in TRANSLATABLE])
def test_each_translated_rule_is_valid_dqx_check_metadata(label, check, target):
    translated, unmappable = tr.translate_rule(check, target)
    assert unmappable is None, unmappable
    status = checks_validator.ChecksValidator.validate_checks(translated.checks)
    assert not status.has_errors, status.to_string()


def test_a_whole_contract_validates_in_one_list():
    rules = [(check, target) for _label, check, target in TRANSLATABLE]
    translation = tr.translate_rules(rules)
    assert not translation.unmappable
    status = checks_validator.ChecksValidator.validate_checks(translation.checks)
    assert not status.has_errors, status.to_string()
    names = [c['name'] for c in translation.checks]
    assert len(names) == len(set(names))


def test_the_validator_does_reject_a_broken_check():
    """Guard: the validator in this env really checks functions and arguments."""
    status = checks_validator.ChecksValidator.validate_checks(
        [{'criticality': 'error', 'check': {'function': 'is_not_null', 'arguments': {'col': 'a'}}}])
    assert status.has_errors


# ── the same answers as DQX ─────────────────────────────────────────────────

QUERIES = [
    'SELECT 1', "SELECT * FROM t WHERE action = 'delete'", 'SELECT `drop` FROM t', 'DELETE FROM t',
    'SELECT 1 /* drop */', 'SELECT 1 -- truncate', 'SELECT dr/**/op', 'SELECT REPLACE(a, "x", "y") FROM t',
    'SELECT use FROM t', 'select count(*) from x where y is null', "SELECT 'can\\'t drop'",
    'MERGE INTO t USING s', 'SELECT updated_at FROM t',
]


@pytest.mark.parametrize('query', QUERIES)
def test_the_sql_safety_check_answers_as_dqx_does(query):
    assert tr.sql_query_safe(query) == dqx_utils.is_sql_query_safe(query)


PATTERNS = [
    '^[a-z]+$', r'\p{L}+', 'a++', r'(?<year>\d{4})', '(?>ab)', '(?<=a)b', r'\h+', '(?P<n>a)', '(?#c)a',
    '([', 'a{2,3}', '[[:alpha:]]', r'\d+', '(a|b)*c',
]


@pytest.mark.parametrize('pattern', PATTERNS)
def test_a_pattern_is_refused_where_dqx_refuses_it_as_invalid(pattern):
    """DQX also refuses some valid patterns it thinks risky (nested quantifiers);
    Ontos leaves those to DQX at run time. Everything Ontos refuses, DQX refuses."""
    ours = tr._pattern_problem(pattern)
    theirs = library_metrics.pattern_problem(pattern)
    if ours is not None:
        assert theirs is not None, (pattern, ours)
    if theirs in (library_metrics._PATTERN_INVALID, library_metrics._PATTERN_PYTHON_ONLY):
        assert ours == 'invalid', pattern
