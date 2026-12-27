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
checks_validator = pytest.importorskip('databricks.labs.dqx.checks_validator')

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
