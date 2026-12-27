"""ODCS quality rules -> DQX check metadata (#2235).

Table-driven: every ODCS library metric with every comparator, at the property
and the object level; sql and custom rules; severity -> criticality; and every
rule that can't be mapped, with its code. Whether the output is valid DQX check
metadata is tested against DQX itself in ``test_odcs_dqx_translator_dqx_schema``.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.utils import odcs_dqx_translator as tr
from src.utils.quality_rule_model import rule_fingerprint

COLUMN = tr.RuleTarget(schema_object='orders', property='status', contract_id='k1')
TABLE = tr.RuleTarget(schema_object='orders', contract_id='k1')
IV = '{{ input_view }}'


def _check(**fields):
    base = dict(
        id='c1', name=None, type='library', level=None, metric=None, rule=None, arguments=None,
        unit=None, query=None, engine=None, implementation=None, description=None,
        origin='contract', severity='error', dimension=None,
        must_be=None, must_not_be=None, must_be_gt=None, must_be_ge=None,
        must_be_lt=None, must_be_le=None, must_be_between_min=None, must_be_between_max=None,
        must_not_between_min=None, must_not_between_max=None,
    )
    base.update(fields)
    return SimpleNamespace(**base)


def _ok(check, target=COLUMN):
    translated, unmappable = tr.translate_rule(check, target)
    assert unmappable is None, unmappable
    return translated.checks


def _code(check, target=COLUMN):
    translated, unmappable = tr.translate_rule(check, target)
    assert translated is None, translated
    return unmappable.code, unmappable.params


def _fn(rule):
    return rule['check']['function'], rule['check']['arguments']


# ── comparators: column input as the check stores it -> DQX function ───────

# (operator columns, ODCS field, aggregate function or None for sql_query)
COMPARATORS = [
    ({'must_be': '5'}, 'mustBe', 'is_aggr_equal'),
    ({'must_not_be': '5'}, 'mustNotBe', 'is_aggr_not_equal'),
    ({'must_be_ge': '5'}, 'mustBeGreaterOrEqualTo', 'is_aggr_not_less_than'),
    ({'must_be_le': '5'}, 'mustBeLessOrEqualTo', 'is_aggr_not_greater_than'),
    ({'must_be_gt': '5'}, 'mustBeGreaterThan', None),
    ({'must_be_lt': '5'}, 'mustBeLessThan', None),
    ({'must_be_between_min': '1', 'must_be_between_max': '5'}, 'mustBeBetween', None),
    ({'must_not_between_min': '1', 'must_not_between_max': '5'}, 'mustNotBeBetween', None),
]
# the SQL comparison that flags a violation, per field (measure M)
VIOLATIONS = {
    'mustBeGreaterThan': 'M <= 5',
    'mustBeLessThan': 'M >= 5',
    'mustBeBetween': 'NOT (M >= 1 AND M <= 5)',
    'mustNotBeBetween': '(M >= 1 AND M <= 5)',
}

# metric, target, arguments, the measure for unit rows (count), for percent
COUNT_METRICS = [
    ('rowCount', TABLE, None, ('*', 'count'), None),
    ('nullValues', COLUMN, None,
     ('(CASE WHEN `status` IS NULL THEN 1 END)', 'count'),
     ('(CASE WHEN `status` IS NULL THEN 100.0 ELSE 0.0 END)', 'avg')),
    ('missingValues', COLUMN, '{"missingValues": ["", "N/A", null]}',
     ("(CASE WHEN `status` IS NULL OR `status` IN ('', 'N/A') THEN 1 END)", 'count'),
     ("(CASE WHEN `status` IS NULL OR `status` IN ('', 'N/A') THEN 100.0 ELSE 0.0 END)", 'avg')),
    ('invalidValues', COLUMN, '{"validValues": ["open", "closed"]}',
     ("(CASE WHEN `status` NOT IN ('open', 'closed') THEN 1 END)", 'count'),
     ("(CASE WHEN `status` NOT IN ('open', 'closed') THEN 100.0 ELSE 0.0 END)", 'avg')),
]


@pytest.mark.parametrize('metric,target,arguments,rows,percent', COUNT_METRICS,
                         ids=[m[0] for m in COUNT_METRICS])
@pytest.mark.parametrize('operators,field,aggregate', COMPARATORS, ids=[c[1] for c in COMPARATORS])
@pytest.mark.parametrize('unit', ['rows', 'percent'])
def test_each_metric_comparator_and_unit(metric, target, arguments, rows, percent,
                                         operators, field, aggregate, unit):
    if unit == 'percent' and percent is None:
        pytest.skip('rowCount has no percent unit (see the unmappable cases)')
    check = _check(metric=metric, arguments=arguments, unit=unit, **operators)
    [rule] = _ok(check, target)
    column, aggr_type = rows if unit == 'rows' else percent
    function, args = _fn(rule)
    if aggregate:
        assert function == aggregate
        assert args == {'column': column, 'aggr_type': aggr_type, 'limit': 5}
    else:
        assert function == 'sql_query'
        assert args['condition_column'] == 'condition'
        measure = {'count': f"COUNT({column[1:-1] if column != '*' else '*'})",
                   'avg': f"COALESCE(AVG({column[1:-1]}), 0.0)"}[aggr_type]
        if column == '*':
            measure = 'COUNT(*)'
        expected = VIOLATIONS[field].replace('M', measure)
        assert args['query'] == f"SELECT {expected} AS condition FROM {IV}"
    meta = rule['user_metadata']
    assert meta['metric'] == metric
    assert meta['threshold_field'] == field
    assert meta['unit'] == unit


DUPLICATE_TARGETS = [
    (COLUMN, None, ['status']),
    (TABLE, '{"properties": ["order_id", "line"]}', ['order_id', 'line']),
]


@pytest.mark.parametrize('target,arguments,keys', DUPLICATE_TARGETS, ids=['property', 'object'])
@pytest.mark.parametrize('operators,field,aggregate', COMPARATORS, ids=[c[1] for c in COMPARATORS])
def test_duplicate_values_runs_a_group_by_query_for_every_comparator(target, arguments, keys,
                                                                      operators, field, aggregate):
    [rule] = _ok(_check(metric='duplicateValues', arguments=arguments, **operators), target)
    function, args = _fn(rule)
    assert function == 'sql_query'  # a GROUP BY doesn't fit an is_aggr_* column
    quoted = ', '.join(f'`{k}`' for k in keys)
    assert f"GROUP BY {quoted} HAVING COUNT(*) > 1" in args['query']
    assert not args['query'].endswith(f"FROM {IV}")  # a scalar subquery: one row
    if target is TABLE:
        assert rule['user_metadata']['fields'] == '["order_id", "line"]'


def test_duplicate_values_in_percent_divides_by_the_row_count():
    [rule] = _ok(_check(metric='duplicateValues', unit='percent', must_be_le='1'))
    assert 'NULLIF((SELECT COUNT(*) FROM {{ input_view }}), 0)' in rule['check']['arguments']['query']


# ── mustBe: 0 runs row by row ───────────────────────────────────────────────

ZERO = [
    ('nullValues', COLUMN, None, [('is_not_null', {'column': 'status'}, '')]),
    ('missingValues', COLUMN, '{"missingValues": ["", null]}', [
        ('is_not_null', {'column': 'status'}, '_null'),
        ('is_not_in_list', {'column': 'status', 'forbidden': ["''"], 'case_sensitive': True}, '_sentinel'),
    ]),
    ('missingValues', COLUMN, '{"missingValues": [null]}', [('is_not_null', {'column': 'status'}, '_null')]),
    ('invalidValues', COLUMN, '{"validValues": ["open", 3]}', [
        ('is_in_list', {'column': 'status', 'allowed': ["'open'", 3], 'case_sensitive': True}, '_allowed'),
    ]),
    ('invalidValues', COLUMN, '{"pattern": "^[a-z]+$"}', [
        ('regex_match', {'column': 'status', 'regex': '^[a-z]+$'}, '_pattern'),
    ]),
    ('invalidValues', COLUMN, '{"validValues": ["a"], "pattern": "^a$"}', [
        ('is_in_list', {'column': 'status', 'allowed': ["'a'"], 'case_sensitive': True}, '_allowed'),
        ('regex_match', {'column': 'status', 'regex': '^a$'}, '_pattern'),
    ]),
    ('duplicateValues', COLUMN, None, [('is_unique', {'columns': ['status']}, '')]),
    ('duplicateValues', TABLE, '{"properties": ["a", "b"]}', [('is_unique', {'columns': ['a', 'b']}, '')]),
]


@pytest.mark.parametrize('metric,target,arguments,expected', ZERO)
@pytest.mark.parametrize('unit', [None, 'rows', 'percent', 'bogus'])
def test_must_be_zero_runs_the_row_level_checks(metric, target, arguments, expected, unit):
    rules = _ok(_check(name='r', metric=metric, arguments=arguments, must_be='0', unit=unit), target)
    assert [(_fn(r)[0], _fn(r)[1], r['name']) for r in rules] == [(f, a, 'r' + s) for f, a, s in expected]
    # every check of the rule carries the rule's id
    assert {r['user_metadata']['check_id'] for r in rules} == {'c1'}


def test_row_count_must_be_zero_is_an_aggregate():
    [rule] = _ok(_check(metric='rowCount', must_be='0'), TABLE)
    assert _fn(rule) == ('is_aggr_equal', {'column': '*', 'aggr_type': 'count', 'limit': 0})


# ── several thresholds, numbers, names ──────────────────────────────────────

def test_each_threshold_of_a_rule_is_its_own_check():
    rules = _ok(_check(name='rows', metric='rowCount', must_be_ge='10', must_be_lt='100'), TABLE)
    assert [r['name'] for r in rules] == ['rows_mustBeGreaterOrEqualTo', 'rows_mustBeLessThan']
    assert [r['user_metadata']['threshold_field'] for r in rules] == ['mustBeGreaterOrEqualTo', 'mustBeLessThan']


@pytest.mark.parametrize('text,value', [('10', 10), ('0.5', 0.5), (' 7 ', 7), ('1e2', 100.0), ('-3', -3)])
def test_operator_text_is_read_as_a_number(text, value):
    [rule] = _ok(_check(metric='rowCount', must_be_ge=text), TABLE)
    assert rule['check']['arguments']['limit'] == value


def test_names_default_to_the_column_and_metric_and_stay_unique_across_rules():
    t = tr.translate_rules([
        (_check(id='a', metric='nullValues', must_be='0'), COLUMN),
        (_check(id='b', metric='nullValues', must_be_le='3'), COLUMN),
        (_check(id='c', name='my rule!', metric='rowCount', must_be_ge='1'), TABLE),
    ])
    assert [c['name'] for c in t.checks] == ['status_nullValues', 'status_nullValues_2', 'my_rule']
    assert not t.unmappable


def test_an_alias_runs_as_its_metric():
    [rule] = _ok(_check(rule='notNull', must_be='0'))
    assert _fn(rule)[0] == 'is_not_null'
    assert rule['user_metadata']['metric'] == 'nullValues'


def test_the_physical_column_name_is_checked():
    target = tr.RuleTarget(schema_object='orders', property='Status', column='order_status')
    [rule] = _ok(_check(metric='nullValues', must_be='0'), target)
    assert rule['check']['arguments'] == {'column': 'order_status'}
    assert rule['user_metadata']['property'] == 'Status'


def test_a_column_name_with_a_dot_is_one_name():
    target = tr.RuleTarget(schema_object='orders', property='a.b')
    [rule] = _ok(_check(metric='nullValues', must_be='0'), target)
    assert rule['check']['arguments'] == {'column': '`a.b`'}
    [agg] = _ok(_check(metric='nullValues', must_be_le='1'), target)
    assert agg['check']['arguments']['column'] == '(CASE WHEN `a.b` IS NULL THEN 1 END)'


def test_the_checks_of_a_rule_do_not_share_their_metadata():
    rules = _ok(_check(metric='invalidValues', arguments='{"validValues": ["a"], "pattern": "^a$"}', must_be='0'))
    rules[0]['user_metadata']['x'] = '1'
    assert 'x' not in rules[1]['user_metadata']


@pytest.mark.parametrize('pattern', [r'\p{L}+', r'a++', r'(?<year>\d{4})', r'(?>ab)', r'(?<=a)b', r'\h+'])
def test_java_regex_syntax_is_accepted(pattern):
    [rule] = _ok(_check(metric='invalidValues', arguments=json.dumps({'pattern': pattern}), must_be='0'))
    assert rule['check']['arguments']['regex'] == pattern


def test_string_literals_are_escaped():
    [rule] = _ok(_check(metric='invalidValues', arguments='{"validValues": ["it\'s"]}', must_be_le='1'))
    assert "NOT IN ('it\\'s')" in rule['check']['arguments']['column']


# ── user_metadata and criticality ───────────────────────────────────────────

def test_user_metadata_names_the_rule_its_fingerprint_and_origin():
    check = _check(id='rule-1', name='n', metric='nullValues', must_be='0', origin='suggestion',
                   severity='warning', dimension='accuracy')
    [rule] = _ok(check)
    assert rule['user_metadata'] == {
        'check_id': 'rule-1',
        'fingerprint': rule_fingerprint(check, 'orders', 'status'),
        'origin': 'suggestion',
        'contract_id': 'k1',
        'schema_object': 'orders',
        'property': 'status',
        'rule_name': 'n',
        'severity': 'warning',
        'dimension': 'accuracy',
        'rule_type': 'metric',
        'metric': 'nullValues',
        'threshold_field': 'mustBe',
        'threshold': '0',
        'unit': 'rows',
    }
    assert all(isinstance(v, str) for v in rule['user_metadata'].values())


@pytest.mark.parametrize('metric,dimension', [
    ('rowCount', 'completeness'), ('nullValues', 'completeness'), ('missingValues', 'completeness'),
    ('invalidValues', 'conformity'), ('duplicateValues', 'uniqueness'),
])
def test_a_rule_without_a_dimension_gets_the_metrics_default(metric, dimension):
    args = {'missingValues': '{"missingValues": [""]}', 'invalidValues': '{"validValues": ["a"]}'}.get(metric)
    target = TABLE if metric == 'rowCount' else COLUMN
    [rule, *_] = _ok(_check(metric=metric, arguments=args, must_be='0'), target)
    assert rule['user_metadata']['dimension'] == dimension


@pytest.mark.parametrize('severity,expected', [
    ('error', 'error'), ('ERROR', 'error'), (None, 'error'), ('', 'error'),
    ('warning', 'warn'), ('info', 'warn'), ('critical', 'warn'),
])
def test_severity_sets_the_criticality(severity, expected):
    [rule] = _ok(_check(metric='nullValues', must_be='0', severity=severity))
    assert rule['criticality'] == expected


# ── sql rules ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize('operators,field,_aggregate', COMPARATORS, ids=[c[1] for c in COMPARATORS])
def test_a_sql_rule_compares_its_value_with_each_comparator(operators, field, _aggregate):
    query = 'SELECT COUNT(*) FROM ${object} WHERE ${property} IS NULL;'
    [rule] = _ok(_check(type='sql', query=query, **operators))
    function, args = _fn(rule)
    assert function == 'sql_query'
    measure = '(SELECT COUNT(*) FROM {{ input_view }} WHERE `status` IS NULL\n)'
    violation = {
        'mustBe': 'M <> 5', 'mustNotBe': 'M = 5', 'mustBeGreaterOrEqualTo': 'M < 5',
        'mustBeLessOrEqualTo': 'M > 5', **VIOLATIONS,
    }[field]
    assert args == {'query': f"SELECT {violation.replace('M', measure)} AS condition", 'condition_column': 'condition'}
    assert rule['user_metadata']['rule_type'] == 'sql'


def test_a_sql_rule_on_a_table_may_name_the_table():
    [rule] = _ok(_check(type='sql', query='select count(*) from main.s.orders', must_be_gt='0'), TABLE)
    assert rule['check']['arguments']['query'] == 'SELECT (select count(*) from main.s.orders\n) <= 0 AS condition'


def test_a_trailing_line_comment_does_not_swallow_the_comparison():
    [rule] = _ok(_check(type='sql', query='SELECT COUNT(*) FROM t -- note', must_be_gt='0'), TABLE)
    assert rule['check']['arguments']['query'] == 'SELECT (SELECT COUNT(*) FROM t -- note\n) <= 0 AS condition'


def test_placeholders_need_the_dollar_and_are_not_replaced_in_literals_or_comments():
    query = "SELECT COUNT(*) FROM ${object} WHERE note <> '${object}' AND x = '{object}' /* ${property} */"
    [rule] = _ok(_check(type='sql', query=query, must_be='0'), TABLE)
    assert rule['check']['arguments']['query'] == (
        "SELECT (SELECT COUNT(*) FROM {{ input_view }} WHERE note <> '${object}' AND x = '{object}' "
        "/* ${property} */\n) <> 0 AS condition")


# ── custom rules (engine dqx) ───────────────────────────────────────────────

def test_a_dqx_custom_rule_passes_its_check_through():
    impl = ('{"name": "amount ok", "criticality": "warn", "filter": "region = \'EU\'",'
            ' "check": {"function": "is_in_range", "arguments": {"column": "amount", "min_limit": 1, "max_limit": 9}},'
            ' "user_metadata": {"team": "x", "check_id": "spoofed"}}')
    [rule] = _ok(_check(type='custom', engine='DQX', implementation=impl))
    assert rule['check'] == {'function': 'is_in_range', 'arguments': {'column': 'amount', 'min_limit': 1, 'max_limit': 9}}
    assert (rule['name'], rule['criticality'], rule['filter']) == ('amount_ok', 'warn', "region = 'EU'")
    assert rule['user_metadata']['team'] == 'x'
    assert rule['user_metadata']['check_id'] == 'c1'  # provenance is Ontos's


def test_a_dqx_custom_rule_may_be_yaml_and_keeps_nested_metadata_as_json():
    impl = ('name: in range\ncheck:\n  function: is_in_range\n  arguments: {column: a, min_limit: 1, max_limit: 2}\n'
            'user_metadata: {tags: [x, y]}\n')
    [rule] = _ok(_check(type='custom', engine='dqx', implementation=impl))
    assert rule['check']['function'] == 'is_in_range'
    assert rule['user_metadata']['tags'] == '["x", "y"]'


def test_a_dqx_custom_rule_without_criticality_uses_the_severity():
    impl = '{"check": {"function": "is_not_null", "arguments": {"column": "a"}}}'
    [rule] = _ok(_check(type='custom', engine='dqx', implementation=impl, severity='info'))
    assert rule['criticality'] == 'warn'
    assert rule['name'] == 'status_is_not_null'


# ── rules that can't be mapped, with their codes ────────────────────────────

UNMAPPABLE = [
    ('text', _check(type='text', description='be nice'), COLUMN, tr.UNMAPPABLE_TEXT, {}),
    ('type', _check(type='great_expectations'), COLUMN, tr.UNMAPPABLE_TYPE, {'type': 'great_expectations'}),
    ('contract level', _check(level='contract', metric='rowCount', must_be_ge='1'), TABLE,
     tr.UNMAPPABLE_LEVEL_CONTRACT, {}),
    ('no metric', _check(), COLUMN, tr.UNMAPPABLE_METRIC_MISSING, {}),
    ('unknown metric', _check(metric='freshness', must_be='0'), COLUMN, tr.UNMAPPABLE_METRIC_UNKNOWN,
     {'rule': 'freshness'}),
    ('unknown rule', _check(rule='col IS NOT NULL', must_be='0'), COLUMN, tr.UNMAPPABLE_METRIC_UNKNOWN,
     {'rule': 'col IS NOT NULL'}),
    ('legacy enumValues', _check(rule='enumValues', must_be='a,b'), COLUMN, tr.UNMAPPABLE_METRIC_LEGACY,
     {'rule': 'enumValues'}),
    ('legacy rangeCheck', _check(rule='rangeCheck', must_be_gt='0'), COLUMN, tr.UNMAPPABLE_METRIC_LEGACY,
     {'rule': 'rangeCheck'}),
    ('rowCount on a column', _check(metric='rowCount', must_be_ge='1'), COLUMN, tr.UNMAPPABLE_METRIC_LEVEL,
     {'metric': 'rowCount', 'level': 'property'}),
    ('nullValues on a table', _check(metric='nullValues', must_be='0'), TABLE, tr.UNMAPPABLE_METRIC_LEVEL,
     {'metric': 'nullValues', 'level': 'object'}),
    ('missingValues on a table', _check(metric='missingValues', must_be='0'), TABLE, tr.UNMAPPABLE_METRIC_LEVEL,
     {'metric': 'missingValues', 'level': 'object'}),
    ('invalidValues on a table', _check(metric='invalidValues', must_be='0'), TABLE, tr.UNMAPPABLE_METRIC_LEVEL,
     {'metric': 'invalidValues', 'level': 'object'}),
    ('no threshold', _check(metric='nullValues'), COLUMN, tr.UNMAPPABLE_THRESHOLD_MISSING, {}),
    ('alias without threshold', _check(rule='unique'), COLUMN, tr.UNMAPPABLE_THRESHOLD_MISSING, {}),
    ('threshold not a number', _check(metric='nullValues', must_be='none'), COLUMN,
     tr.UNMAPPABLE_THRESHOLD_INVALID, {'field': 'mustBe', 'value': 'none'}),
    ('threshold not finite', _check(metric='nullValues', must_be_le='NaN'), COLUMN,
     tr.UNMAPPABLE_THRESHOLD_INVALID, {'field': 'mustBeLessOrEqualTo', 'value': 'NaN'}),
    ('half a range', _check(metric='nullValues', must_be_between_min='1'), COLUMN,
     tr.UNMAPPABLE_THRESHOLD_INVALID, {'field': 'mustBeBetween', 'value': '["1", null]'}),
    ('range the wrong way', _check(metric='nullValues', must_not_between_min='5', must_not_between_max='1'), COLUMN,
     tr.UNMAPPABLE_THRESHOLD_INVALID, {'field': 'mustNotBeBetween', 'value': '["5", "1"]'}),
    ('rowCount in percent', _check(metric='rowCount', unit='percent', must_be_ge='1'), TABLE,
     tr.UNMAPPABLE_UNIT, {'unit': 'percent', 'metric': 'rowCount'}),
    ('unknown unit', _check(metric='nullValues', unit='bytes', must_be_le='3'), COLUMN,
     tr.UNMAPPABLE_UNIT, {'unit': 'bytes', 'metric': 'nullValues'}),
    ('missingValues without list', _check(metric='missingValues', must_be='0'), COLUMN,
     tr.UNMAPPABLE_ARGUMENTS, {'argument': 'missingValues'}),
    ('invalidValues without list or pattern', _check(metric='invalidValues', must_be='0'), COLUMN,
     tr.UNMAPPABLE_ARGUMENTS, {'argument': 'validValues'}),
    ('validValues not scalars', _check(metric='invalidValues', arguments='{"validValues": [[1]]}', must_be='0'),
     COLUMN, tr.UNMAPPABLE_ARGUMENTS, {'argument': 'validValues'}),
    ('empty pattern', _check(metric='invalidValues', arguments='{"pattern": ""}', must_be='0'),
     COLUMN, tr.UNMAPPABLE_ARGUMENTS, {'argument': 'pattern'}),
    ('pattern not a regex', _check(metric='invalidValues', arguments='{"pattern": "(["}', must_be='0'),
     COLUMN, tr.UNMAPPABLE_PATTERN, {'problem': 'invalid'}),
    ('pattern python-only', _check(metric='invalidValues', arguments='{"pattern": "(?P<n>a)"}', must_be='0'),
     COLUMN, tr.UNMAPPABLE_PATTERN, {'problem': 'invalid'}),
    ('pattern too long', _check(metric='invalidValues', arguments='{"pattern": "' + 'a' * 201 + '"}', must_be='0'),
     COLUMN, tr.UNMAPPABLE_PATTERN, {'problem': 'too_long'}),
    ('duplicate key missing', _check(metric='duplicateValues', must_be='0'), TABLE,
     tr.UNMAPPABLE_ARGUMENTS, {'argument': 'properties'}),
    ('sql without query', _check(type='sql', must_be='0'), TABLE, tr.UNMAPPABLE_SQL_MISSING, {}),
    ('sql not a select', _check(type='sql', query='SHOW TABLES', must_be='0'), TABLE, tr.UNMAPPABLE_SQL_INVALID, {}),
    ('sql two statements', _check(type='sql', query='SELECT 1; SELECT 2', must_be='0'), TABLE,
     tr.UNMAPPABLE_SQL_INVALID, {}),
    ('sql changes data', _check(type='sql', query='SELECT 1; DELETE FROM t', must_be='0'), TABLE,
     tr.UNMAPPABLE_SQL_UNSAFE, {}),
    ('sql keyword in a comment', _check(type='sql', query='SELECT 1 /* drop */', must_be='0'), TABLE,
     tr.UNMAPPABLE_SQL_UNSAFE, {}),
    ('sql property placeholder on a table', _check(type='sql', query='SELECT COUNT(${property}) FROM t',
                                                   must_be='0'), TABLE,
     tr.UNMAPPABLE_SQL_INVALID, {'placeholder': 'property'}),
    ('sql without threshold', _check(type='sql', query='SELECT MAX(d) >= current_date() FROM t'), TABLE,
     tr.UNMAPPABLE_THRESHOLD_MISSING, {}),
    ('custom other engine', _check(type='custom', engine='soda', implementation='checks: []'), TABLE,
     tr.UNMAPPABLE_CUSTOM_ENGINE, {'engine': 'soda'}),
    ('custom without engine', _check(type='custom', implementation='{}'), TABLE,
     tr.UNMAPPABLE_CUSTOM_ENGINE, {'engine': ''}),
    ('custom dqx without check', _check(type='custom', engine='dqx', implementation='{"name": "x"}'), TABLE,
     tr.UNMAPPABLE_CUSTOM_IMPLEMENTATION, {}),
    ('custom dqx not json', _check(type='custom', engine='dqx', implementation='is_not_null(a)'), TABLE,
     tr.UNMAPPABLE_CUSTOM_IMPLEMENTATION, {}),
    ('custom dqx bad criticality', _check(type='custom', engine='dqx', implementation=(
        '{"criticality": "fatal", "check": {"function": "is_not_null", "arguments": {"column": "a"}}}')), TABLE,
     tr.UNMAPPABLE_CUSTOM_IMPLEMENTATION, {'criticality': 'fatal'}),
    ('a value of the wrong type', _check(metric='nullValues', must_be='0', unit=5), COLUMN,
     tr.UNMAPPABLE_RULE_INVALID, {}),
    ('custom dqx unsafe filter', _check(type='custom', engine='dqx', implementation=(
        '{"filter": "1=1; drop table t", "check": {"function": "is_not_null", "arguments": {"column": "a"}}}')),
     TABLE, tr.UNMAPPABLE_SQL_UNSAFE, {}),
]


@pytest.mark.parametrize('label,check,target,code,params', UNMAPPABLE, ids=[u[0] for u in UNMAPPABLE])
def test_rules_that_cannot_be_mapped_are_reported_with_a_code(label, check, target, code, params):
    assert _code(check, target) == (code, params)
    assert code in tr.UNMAPPABLE_CODES


def test_every_code_has_a_case():
    assert {u[3] for u in UNMAPPABLE} == set(tr.UNMAPPABLE_CODES)


def test_a_contract_translation_keeps_the_unmappable_rules_next_to_the_checks():
    t = tr.translate_rules([
        (_check(id='ok', metric='nullValues', must_be='0'), COLUMN),
        (_check(id='bad', name='desc', type='text'), COLUMN),
    ])
    assert [r.check_id for r in t.rules] == ['ok']
    [bad] = t.unmappable
    assert (bad.check_id, bad.name, bad.schema_object, bad.property, bad.code) == (
        'bad', 'desc', 'orders', 'status', tr.UNMAPPABLE_TEXT)


def test_checks_are_grouped_by_their_table():
    other = tr.RuleTarget(schema_object='lines')
    t = tr.translate_rules([
        (_check(id='a', metric='rowCount', must_be_ge='1'), TABLE),
        (_check(id='b', metric='rowCount', must_be_ge='1'), other),
    ])
    grouped = tr.checks_by_object(t)
    assert sorted(grouped) == ['lines', 'orders']
    assert grouped['lines'][0]['user_metadata']['check_id'] == 'b'


LOCALES = Path(__file__).resolve().parents[4] / 'frontend' / 'src' / 'i18n' / 'locales'


@pytest.mark.parametrize('locale', ['en', 'de', 'es', 'fr', 'it', 'ja', 'nl', 'pt'])
def test_every_code_has_a_text_in_every_locale(locale):
    texts = json.loads((LOCALES / locale / 'data-contracts.json').read_text(encoding='utf-8'))
    reasons = texts['quality']['validation']['notExecutable']
    assert set(tr.UNMAPPABLE_CODES) <= set(reasons)
    assert all(reasons[code] and not reasons[code].startswith('__TODO__') for code in tr.UNMAPPABLE_CODES)
