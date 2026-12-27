"""ODCS quality rules -> DQX check metadata (#2235).

One authored rule (the #1101 model: type, metric, arguments, operators, unit,
severity, level) becomes one or more DQX check dicts, the metadata
``DQEngine.apply_checks_by_metadata`` runs::

    {"name": ..., "criticality": "error" | "warn",
     "check": {"function": ..., "arguments": {...}},
     "user_metadata": {"check_id": ..., "fingerprint": ..., "origin": ..., ...}}

Every check of a rule carries the rule's ``check_id``, ``fingerprint`` and
``origin`` in ``user_metadata``, so results map back to the rule (one
measurement per rule). A rule that can't be mapped is reported as an
``UnmappableRule`` with a code (``dqx_*``), never dropped silently.

The mapping follows DQX's own reading of ODCS library metrics
(``databricks.labs.dqx.datacontract.library_metrics``), so a contract means the
same in Ontos and in DQX:

* ``mustBe: 0`` on a metric with a row-level form (nullValues, missingValues,
  invalidValues, duplicateValues) runs the row-level checks (``is_not_null``,
  ``is_not_in_list``, ``is_in_list``, ``regex_match``, ``is_unique``), which
  point at the failing rows;
* other thresholds run an exact-fit ``is_aggr_*`` check where there is one
  (mustBe, mustNotBe, mustBeGreaterOrEqualTo, mustBeLessOrEqualTo, on counts
  and percentages), else a dataset-level ``sql_query`` over ``{{ input_view }}``;
* each threshold of a rule is its own check; ranges are inclusive.

Beyond DQX: ``sql`` rules run as a ``sql_query`` comparing the query's value
with the rule's thresholds (``${object}`` / ``${property}`` placeholders are
replaced), and the rule's ``severity`` sets the criticality (``error`` ->
``error``, any other -> ``warn``, none -> ``error``, DQX's default).

The dicts are plain data (no DQX import), shared by the executor and the
checks-file export (#1107). Pure: no database, no I/O.
"""
from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from src.utils.odcs_quality_operators import odcs_implementation
from src.utils.quality_rule_model import (
    DEFAULT_ORIGIN,
    STATUS_LEGACY,
    STATUS_UNKNOWN,
    arguments_value,
    is_library,
    resolve_rule_name,
    rule_fingerprint,
)

# ── codes of rules that can't be mapped ─────────────────────────────────────

UNMAPPABLE_TEXT = 'dqx_rule_text'                      # a description, nothing to run
UNMAPPABLE_TYPE = 'dqx_rule_type_unsupported'          # not library, sql, custom or text
UNMAPPABLE_LEVEL_CONTRACT = 'dqx_level_contract'       # contract-level: no one table
UNMAPPABLE_METRIC_MISSING = 'dqx_metric_missing'       # library rule without a name
UNMAPPABLE_METRIC_UNKNOWN = 'dqx_metric_unknown'       # not an ODCS metric or alias
UNMAPPABLE_METRIC_LEGACY = 'dqx_metric_legacy'         # legacy name with no one metric
UNMAPPABLE_METRIC_LEVEL = 'dqx_metric_level'           # metric not defined at this level
UNMAPPABLE_THRESHOLD_MISSING = 'dqx_threshold_missing'  # no operator
UNMAPPABLE_THRESHOLD_INVALID = 'dqx_threshold_invalid'  # operator not a number / bad range
UNMAPPABLE_UNIT = 'dqx_unit_unsupported'               # unit the metric doesn't have
UNMAPPABLE_ARGUMENTS = 'dqx_arguments_invalid'         # metric arguments missing or unusable
UNMAPPABLE_PATTERN = 'dqx_pattern_invalid'             # pattern Spark can't run safely
UNMAPPABLE_SQL_MISSING = 'dqx_sql_query_missing'       # sql rule without a query
UNMAPPABLE_SQL_INVALID = 'dqx_sql_query_invalid'       # not a single SELECT
UNMAPPABLE_SQL_UNSAFE = 'dqx_sql_query_unsafe'         # a statement that changes data
UNMAPPABLE_CUSTOM_ENGINE = 'dqx_custom_engine_unsupported'  # custom rule not for engine dqx
UNMAPPABLE_CUSTOM_IMPLEMENTATION = 'dqx_custom_implementation_invalid'  # no usable check
UNMAPPABLE_RULE_INVALID = 'dqx_rule_invalid'           # a stored rule the translator can't read

UNMAPPABLE_CODES: Tuple[str, ...] = (
    UNMAPPABLE_TEXT, UNMAPPABLE_TYPE, UNMAPPABLE_LEVEL_CONTRACT, UNMAPPABLE_METRIC_MISSING,
    UNMAPPABLE_METRIC_UNKNOWN, UNMAPPABLE_METRIC_LEGACY, UNMAPPABLE_METRIC_LEVEL,
    UNMAPPABLE_THRESHOLD_MISSING, UNMAPPABLE_THRESHOLD_INVALID, UNMAPPABLE_UNIT,
    UNMAPPABLE_ARGUMENTS, UNMAPPABLE_PATTERN, UNMAPPABLE_SQL_MISSING, UNMAPPABLE_SQL_INVALID,
    UNMAPPABLE_SQL_UNSAFE, UNMAPPABLE_CUSTOM_ENGINE, UNMAPPABLE_CUSTOM_IMPLEMENTATION,
    UNMAPPABLE_RULE_INVALID,
)

CRITICALITY_ERROR = 'error'
CRITICALITY_WARN = 'warn'
INPUT_VIEW = '{{ input_view }}'

# ODCS threshold fields, in check order (as DQX orders them)
THRESHOLD_FIELDS: Tuple[str, ...] = (
    'mustBe', 'mustNotBe', 'mustBeGreaterOrEqualTo', 'mustBeLessOrEqualTo',
    'mustBeGreaterThan', 'mustBeLessThan', 'mustBeBetween', 'mustNotBeBetween',
)
_SCALAR_COLUMNS = {
    'mustBe': 'must_be', 'mustNotBe': 'must_not_be',
    'mustBeGreaterOrEqualTo': 'must_be_ge', 'mustBeLessOrEqualTo': 'must_be_le',
    'mustBeGreaterThan': 'must_be_gt', 'mustBeLessThan': 'must_be_lt',
}
_RANGE_COLUMNS = {
    'mustBeBetween': ('must_be_between_min', 'must_be_between_max'),
    'mustNotBeBetween': ('must_not_between_min', 'must_not_between_max'),
}
# exact-fit dataset-level aggregate checks; the others need sql_query
_AGGREGATE_FUNCTIONS = {
    'mustBe': 'is_aggr_equal',
    'mustNotBe': 'is_aggr_not_equal',
    'mustBeGreaterOrEqualTo': 'is_aggr_not_less_than',
    'mustBeLessOrEqualTo': 'is_aggr_not_greater_than',
}
# SQL comparison that is TRUE when the measured value violates the threshold
_VIOLATION_OPERATORS = {
    'mustBe': '<>', 'mustNotBe': '=',
    'mustBeGreaterOrEqualTo': '<', 'mustBeLessOrEqualTo': '>',
    'mustBeGreaterThan': '<=', 'mustBeLessThan': '>=',
}
_UNITS = ('rows', 'percent')
_MAX_SQL_INTEGER = 10 ** 38
_MAX_PATTERN_LENGTH = 200

# Statement keywords DQX refuses in sql_query (``databricks.labs.dqx.utils``)
_FORBIDDEN_SQL_KEYWORDS = (
    'delete', 'insert', 'update', 'drop', 'truncate', 'alter', 'create', 'replace',
    'grant', 'revoke', 'merge', 'use', 'refresh', 'analyze', 'optimize', 'zorder',
)
_FORBIDDEN_SQL = re.compile(r'\b(?:' + '|'.join(_FORBIDDEN_SQL_KEYWORDS) + r')\b')
_SQL_COMMENT_OR_LITERAL = re.compile(
    r"(?P<comment>--[^\n]*|/\*.*?\*/)"
    r"|'(?:[^'\\]|''|\\.)*'"
    r'|"(?:[^"\\]|""|\\.)*"'
    r"|`(?:[^`]|``)*`",
    re.DOTALL,
)
# ODCS placeholders of a sql rule: ``${object}`` (the table) and ``${property}`` (the column)
_OBJECT_PLACEHOLDER = re.compile(r'\$\{\s*object\s*\}', re.IGNORECASE)
_PROPERTY_PLACEHOLDER = re.compile(r'\$\{\s*property\s*\}', re.IGNORECASE)
# Python regex syntax Spark's Java engine rejects, and Java syntax Python's re
# rejects, rewritten to an equivalent for the syntax check (as DQX does)
_PYTHON_ONLY_GROUPS = ('(?P', '(?#', '(?(')
_JAVA_GROUP_REWRITES = (('(?>', '(?:'), ('(?<=', '(?:'), ('(?<!', '(?:'), ('(?<', '(?P<'))
_JAVA_ONLY = re.compile(r'\\[pP]\{[^}]*\}|\\[hHRXGe]|(?<=[*+?}])\+')

Number = Any  # int | float

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MetricSpec:
    name: str
    default_dimension: str
    units: Tuple[str, ...] = _UNITS
    table_level: bool = False
    column_level: bool = True


METRICS: Dict[str, MetricSpec] = {
    'rowCount': MetricSpec('rowCount', 'completeness', units=('rows',), table_level=True, column_level=False),
    'nullValues': MetricSpec('nullValues', 'completeness'),
    'missingValues': MetricSpec('missingValues', 'completeness'),
    'invalidValues': MetricSpec('invalidValues', 'conformity'),
    'duplicateValues': MetricSpec('duplicateValues', 'uniqueness', table_level=True),
}


# ── results ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class RuleTarget:
    """Where a rule sits: its schema object and column (none for a table rule).

    ``column`` is the column name the table has (the property's physical name),
    ``property`` the contract's name for it; the fingerprint uses the contract's
    names, the checks the column.
    """

    schema_object: Optional[str]
    property: Optional[str] = None
    column: Optional[str] = None
    contract_id: Optional[str] = None


def _column_name(target: RuleTarget) -> Optional[str]:
    """The column the checks name: the physical name, else the property's."""
    return target.column or target.property


@dataclass
class UnmappableRule:
    """A rule DQX can't run, with the reason's code and its parameters."""

    check_id: Optional[str]
    name: Optional[str]
    schema_object: Optional[str]
    property: Optional[str]
    code: str
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TranslatedRule:
    """One rule and its DQX checks (at least one)."""

    check_id: Optional[str]
    fingerprint: str
    checks: List[Dict[str, Any]]


@dataclass
class Translation:
    """The rules of a contract (or any set of rules) translated."""

    rules: List[TranslatedRule] = field(default_factory=list)
    unmappable: List[UnmappableRule] = field(default_factory=list)

    @property
    def checks(self) -> List[Dict[str, Any]]:
        """All checks, in rule order: what ``apply_checks_by_metadata`` takes."""
        return [check for rule in self.rules for check in rule.checks]


class _Unmappable(Exception):
    def __init__(self, code: str, **params: Any):
        super().__init__(code)
        self.code = code
        self.params = params


# ── values ──────────────────────────────────────────────────────────────────

def _number(raw: Any) -> Optional[Number]:
    """A threshold as a finite number Spark SQL can write, or None. Numeric text
    (the operator columns store text) is read as a number; booleans are not."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float, Decimal)):
        text = str(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
    else:
        return None
    try:
        dec = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite():
        return None
    if dec == dec.to_integral_value() and 'e' not in text.lower() and '.' not in text:
        value: Number = int(dec)
        return value if abs(value) < _MAX_SQL_INTEGER else None
    value = float(dec)
    return value if math.isfinite(value) else None


def _scalar(value: Any) -> bool:
    if isinstance(value, (str, bool)):
        return True
    return isinstance(value, (int, float)) and _number(value) is not None


def _sql_identifier(column: str) -> str:
    """A column name back-quoted as one identifier (a name with a dot is a name,
    not a struct path: Ontos names a column, not a path)."""
    return '`' + column.replace('`', '``') + '`'


def _column_arg(column: str) -> str:
    """A column for a row-level check's ``column`` argument: DQX reads a dot as a
    struct path, so a name with one is back-quoted."""
    return _sql_identifier(column) if '.' in column else column


def _sql_literal(value: Any) -> str:
    if isinstance(value, bool):
        return 'TRUE' if value else 'FALSE'
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace('\\', '\\\\').replace("'", "\\'")
    return "'" + text + "'"


def _in_list_literal(value: Any) -> Any:
    """``is_in_list`` reads a bare string as a column expression: quote text."""
    return _sql_literal(value) if isinstance(value, str) else value


def sql_query_safe(query: str) -> bool:
    """No statement that changes data or metadata (DQX's check, comments included)."""
    kept = _SQL_COMMENT_OR_LITERAL.sub(lambda m: m.group() if m.group('comment') else ' ', query).lower()
    if _FORBIDDEN_SQL.search(kept):
        return False
    stripped = _SQL_COMMENT_OR_LITERAL.sub(lambda m: '' if m.group('comment') else ' ', query).lower()
    return not _FORBIDDEN_SQL.search(stripped)


def _pattern_problem(pattern: str) -> Optional[str]:
    """Why Spark can't run a pattern, or None. Spark uses Java regular expressions:
    Python-only group syntax is refused; Java-only syntax (atomic groups,
    lookbehinds, named groups, possessive quantifiers, ``\\p{...}``) is rewritten
    to a Python equivalent before the syntax check."""
    if len(pattern) > _MAX_PATTERN_LENGTH:
        return 'too_long'
    if any(prefix in pattern for prefix in _PYTHON_ONLY_GROUPS):
        return 'invalid'
    probe = pattern
    for java, python in _JAVA_GROUP_REWRITES:
        probe = probe.replace(java, python)
    probe = _JAVA_ONLY.sub(lambda m: '' if m.group() == '+' else '.', probe)
    try:
        re.compile(probe)
    except re.error:
        return 'invalid'
    return None


def _outside_literals(query: str, pattern: 're.Pattern[str]', replacement: str) -> str:
    """``pattern`` replaced in ``query`` except inside literals, quoted names and comments."""
    out, last = [], 0
    for match in _SQL_COMMENT_OR_LITERAL.finditer(query):
        out.append(pattern.sub(lambda _m: replacement, query[last:match.start()]))
        out.append(match.group())
        last = match.end()
    out.append(pattern.sub(lambda _m: replacement, query[last:]))
    return ''.join(out)


# ── thresholds ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Threshold:
    field: str
    value: Optional[Number] = None
    bounds: Optional[Tuple[Number, Number]] = None

    @property
    def is_zero_must_be(self) -> bool:
        return self.field == 'mustBe' and self.value == 0

    def violation_sql(self, measure: str) -> str:
        if self.bounds is not None:
            low, high = self.bounds
            within = f"{measure} >= {low} AND {measure} <= {high}"
            return f"({within})" if self.field == 'mustNotBeBetween' else f"NOT ({within})"
        return f"{measure} {_VIOLATION_OPERATORS[self.field]} {self.value}"

    def metadata_value(self) -> str:
        return json.dumps(list(self.bounds) if self.bounds is not None else self.value)


def _thresholds(check: Any) -> List[Threshold]:
    """Every threshold set on a stored rule; refuses the rule when one is not usable."""
    found: List[Threshold] = []
    for name in THRESHOLD_FIELDS:
        if name in _SCALAR_COLUMNS:
            raw = getattr(check, _SCALAR_COLUMNS[name], None)
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                continue
            value = _number(raw)
            if value is None:
                raise _Unmappable(UNMAPPABLE_THRESHOLD_INVALID, field=name, value=str(raw)[:64])
            found.append(Threshold(name, value=value))
            continue
        low_column, high_column = _RANGE_COLUMNS[name]
        low_raw, high_raw = getattr(check, low_column, None), getattr(check, high_column, None)
        if all(r is None or (isinstance(r, str) and not r.strip()) for r in (low_raw, high_raw)):
            continue
        low, high = _number(low_raw), _number(high_raw)
        if low is None or high is None or low > high:
            raise _Unmappable(UNMAPPABLE_THRESHOLD_INVALID, field=name,
                              value=json.dumps([str(low_raw)[:32] if low_raw is not None else None,
                                                str(high_raw)[:32] if high_raw is not None else None]))
        found.append(Threshold(name, bounds=(low, high)))
    if not found:
        raise _Unmappable(UNMAPPABLE_THRESHOLD_MISSING)
    return found


# ── measures ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class _Plan:
    """How a metric is measured: aggregate column (or none), the fallback SQL
    measure, and the row-level checks for ``mustBe: 0``."""

    aggregate: Optional[Dict[str, Any]]
    measure_sql: str
    sql_from_input: bool
    zero_checks: Tuple[Tuple[str, Dict[str, Any]], ...] = ()
    metadata: Dict[str, str] = field(default_factory=dict)


def _bad_row_plan(predicate: str, unit: str, zero_checks) -> _Plan:
    if unit == 'percent':
        aggregate = {'column': f"(CASE WHEN {predicate} THEN 100.0 ELSE 0.0 END)", 'aggr_type': 'avg'}
        measure = f"COALESCE(AVG(CASE WHEN {predicate} THEN 100.0 ELSE 0.0 END), 0.0)"
    else:
        aggregate = {'column': f"(CASE WHEN {predicate} THEN 1 END)", 'aggr_type': 'count'}
        measure = f"COUNT(CASE WHEN {predicate} THEN 1 END)"
    return _Plan(aggregate, measure, True, tuple(zero_checks))


def _scalar_list(arguments: Dict[str, Any], key: str, *, allow_null: bool) -> List[Any]:
    value = arguments.get(key)
    if not (isinstance(value, list) and value
            and all(_scalar(v) or (allow_null and v is None) for v in value)):
        raise _Unmappable(UNMAPPABLE_ARGUMENTS, argument=key)
    return value


def _plan(metric: str, arguments: Dict[str, Any], column: Optional[str], unit: str) -> _Plan:
    if metric == 'rowCount':
        return _Plan({'column': '*', 'aggr_type': 'count'}, 'COUNT(*)', True)

    if metric == 'nullValues':
        quoted = _sql_identifier(column)
        return _bad_row_plan(f"{quoted} IS NULL", unit,
                             [('', {'function': 'is_not_null', 'arguments': {'column': _column_arg(column)}})])

    if metric == 'missingValues':
        sentinels = _scalar_list(arguments, 'missingValues', allow_null=True)
        quoted = _sql_identifier(column)
        values = [v for v in sentinels if v is not None]
        predicate = f"{quoted} IS NULL"
        zero = [('null', {'function': 'is_not_null', 'arguments': {'column': _column_arg(column)}})]
        if values:
            predicate += f" OR {quoted} IN ({', '.join(_sql_literal(v) for v in values)})"
            zero.append(('sentinel', {'function': 'is_not_in_list', 'arguments': {
                'column': _column_arg(column), 'forbidden': [_in_list_literal(v) for v in values],
                'case_sensitive': True}}))
        return _bad_row_plan(predicate, unit, zero)

    if metric == 'invalidValues':
        valid = _scalar_list(arguments, 'validValues', allow_null=False) if 'validValues' in arguments else None
        pattern = arguments.get('pattern') if 'pattern' in arguments else None
        if pattern is not None:
            if not isinstance(pattern, str) or not pattern:
                raise _Unmappable(UNMAPPABLE_ARGUMENTS, argument='pattern')
            problem = _pattern_problem(pattern)
            if problem:
                raise _Unmappable(UNMAPPABLE_PATTERN, problem=problem)
        if valid is None and pattern is None:
            raise _Unmappable(UNMAPPABLE_ARGUMENTS, argument='validValues')
        quoted = _sql_identifier(column)
        clauses, zero = [], []
        if valid is not None:
            clauses.append(f"{quoted} NOT IN ({', '.join(_sql_literal(v) for v in valid)})")
            zero.append(('allowed', {'function': 'is_in_list', 'arguments': {
                'column': _column_arg(column), 'allowed': [_in_list_literal(v) for v in valid],
                'case_sensitive': True}}))
        if pattern is not None:
            clauses.append(f"NOT ({quoted} RLIKE {_sql_literal(pattern)})")
            zero.append(('pattern', {'function': 'regex_match',
                                     'arguments': {'column': _column_arg(column), 'regex': pattern}}))
        return _bad_row_plan(' OR '.join(clauses), unit, zero)

    # duplicateValues: values (or key combinations) that occur more than once
    if column is not None:
        keys, metadata = [column], {}
    else:
        keys = arguments.get('properties')
        if not (isinstance(keys, list) and keys and all(isinstance(k, str) and k for k in keys)):
            raise _Unmappable(UNMAPPABLE_ARGUMENTS, argument='properties')
        metadata = {'fields': json.dumps(keys)}
    quoted = [_sql_identifier(k) for k in keys]
    not_null = ' AND '.join(f"{q} IS NOT NULL" for q in quoted)
    duplicates = (f"(SELECT COUNT(*) FROM (SELECT 1 FROM {INPUT_VIEW} WHERE {not_null} "
                  f"GROUP BY {', '.join(quoted)} HAVING COUNT(*) > 1) AS dqx_dup_groups)")
    if unit == 'percent':
        measure = f"COALESCE(100.0 * {duplicates} / NULLIF((SELECT COUNT(*) FROM {INPUT_VIEW}), 0), 0.0)"
    else:
        measure = duplicates
    return _Plan(None, measure, False,
                 (('', {'function': 'is_unique', 'arguments': {'columns': [_column_arg(k) for k in keys]}}),),
                 metadata)


def _threshold_check(plan: _Plan, threshold: Threshold) -> Dict[str, Any]:
    function = _AGGREGATE_FUNCTIONS.get(threshold.field)
    if function and plan.aggregate is not None:
        return {'function': function, 'arguments': {**plan.aggregate, 'limit': threshold.value}}
    query = f"SELECT {threshold.violation_sql(plan.measure_sql)} AS condition"
    if plan.sql_from_input:
        query += f" FROM {INPUT_VIEW}"
    return {'function': 'sql_query', 'arguments': {'query': query, 'condition_column': 'condition'}}


# ── rules ───────────────────────────────────────────────────────────────────

def criticality(severity: Optional[str]) -> str:
    """DQX criticality of an ODCS severity: ``error`` stays ``error`` (and is the
    default), any other severity (``warning``, ``info`` ...) is ``warn``."""
    if severity is None or not str(severity).strip():
        return CRITICALITY_ERROR
    return CRITICALITY_ERROR if str(severity).strip().lower() == 'error' else CRITICALITY_WARN


def _yaml_object(text: str) -> Optional[Dict[str, Any]]:
    """An implementation written as YAML (DQX's usual form; JSON is YAML too)."""
    try:
        import yaml
        value = yaml.safe_load(text)
    except Exception:  # yaml.YAMLError, or no yaml
        return None
    return value if isinstance(value, dict) else None


def _slug(text: str) -> str:
    return re.sub(r'[^0-9A-Za-z_]+', '_', text).strip('_') or 'rule'


class _Rule:
    """One stored rule being translated."""

    def __init__(self, check: Any, target: RuleTarget):
        self.check = check
        self.target = target
        self.kind = (getattr(check, 'type', None) or 'library').strip().lower()
        self.fingerprint = rule_fingerprint(check, target.schema_object, target.property)

    def metadata(self, **extra: Any) -> Dict[str, str]:
        check, target = self.check, self.target
        out: Dict[str, Any] = {
            'check_id': getattr(check, 'id', None),
            'fingerprint': self.fingerprint,
            'origin': getattr(check, 'origin', None) or DEFAULT_ORIGIN,
            'contract_id': target.contract_id,
            'schema_object': target.schema_object,
            'property': target.property,
            'rule_name': getattr(check, 'name', None),
            'severity': getattr(check, 'severity', None),
            'dimension': (getattr(check, 'dimension', None) or '').strip() or None,
        }
        out.update(extra)
        return {k: str(v) for k, v in out.items() if v not in (None, '')}

    def base_name(self, what: str) -> str:
        name = getattr(self.check, 'name', None)
        if name and str(name).strip():
            return _slug(str(name))
        subject = _column_name(self.target) or self.target.schema_object or 'rule'
        return _slug(f"{subject}_{what}")

    def rule_dict(self, check: Dict[str, Any], name: str, metadata: Dict[str, str],
                  rule_criticality: Optional[str] = None, row_filter: Optional[str] = None) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            'name': name,
            'criticality': rule_criticality or criticality(getattr(self.check, 'severity', None)),
            'check': check,
            'user_metadata': dict(metadata),  # each check its own
        }
        if row_filter:
            out['filter'] = row_filter
        return out

    # library ---------------------------------------------------------------
    def library(self) -> List[Dict[str, Any]]:
        check, target = self.check, self.target
        resolved = resolve_rule_name(getattr(check, 'metric', None), getattr(check, 'rule', None))
        if resolved.status is None:
            raise _Unmappable(UNMAPPABLE_METRIC_MISSING)
        if resolved.status == STATUS_LEGACY:
            raise _Unmappable(UNMAPPABLE_METRIC_LEGACY, rule=resolved.legacy_name)
        if resolved.status == STATUS_UNKNOWN or resolved.metric not in METRICS:
            raise _Unmappable(UNMAPPABLE_METRIC_UNKNOWN, rule=str(resolved.legacy_name or '')[:64])
        spec = METRICS[resolved.metric]
        column = _column_name(target)
        if column is None and not spec.table_level:
            raise _Unmappable(UNMAPPABLE_METRIC_LEVEL, metric=spec.name, level='object')
        if column is not None and not spec.column_level:
            raise _Unmappable(UNMAPPABLE_METRIC_LEVEL, metric=spec.name, level='property')

        thresholds = _thresholds(check)
        unit = (getattr(check, 'unit', None) or 'rows').strip().lower()
        arguments = arguments_value(getattr(check, 'arguments', None)) or {}
        plan = _plan(spec.name, arguments, column, unit if unit in spec.units else 'rows')
        if unit not in spec.units:
            # mustBe: 0 runs row by row: zero rows and zero percent are the same fact
            if not all(t.is_zero_must_be and plan.zero_checks for t in thresholds):
                raise _Unmappable(UNMAPPABLE_UNIT, unit=unit[:32], metric=spec.name)
            unit = 'rows'

        dimension = (getattr(check, 'dimension', None) or '').strip() or spec.default_dimension
        base = self.base_name(spec.name)
        several = len(thresholds) > 1
        rules: List[Dict[str, Any]] = []
        for threshold in thresholds:
            name = f"{base}_{threshold.field}" if several else base
            metadata = self.metadata(rule_type='metric', metric=spec.name, threshold_field=threshold.field,
                                     threshold=threshold.metadata_value(), unit=unit, dimension=dimension,
                                     **plan.metadata)
            if threshold.is_zero_must_be and plan.zero_checks:
                for suffix, zero in plan.zero_checks:
                    rules.append(self.rule_dict(dict(zero), f"{name}_{suffix}" if suffix else name, metadata))
                continue
            rules.append(self.rule_dict(_threshold_check(plan, threshold), name, metadata))
        return rules

    # sql -------------------------------------------------------------------
    def sql(self) -> List[Dict[str, Any]]:
        check, target = self.check, self.target
        query = (getattr(check, 'query', None) or '').strip()
        if not query:
            raise _Unmappable(UNMAPPABLE_SQL_MISSING)
        query = query.rstrip().rstrip(';').strip()
        if not sql_query_safe(query):
            raise _Unmappable(UNMAPPABLE_SQL_UNSAFE)
        without_literals = _SQL_COMMENT_OR_LITERAL.sub(' ', query)
        if ';' in without_literals or not re.match(r'^\s*(select|with)\b', without_literals, re.IGNORECASE):
            raise _Unmappable(UNMAPPABLE_SQL_INVALID)
        column = _column_name(target)
        if _PROPERTY_PLACEHOLDER.search(_SQL_COMMENT_OR_LITERAL.sub(' ', query)):
            if column is None:
                raise _Unmappable(UNMAPPABLE_SQL_INVALID, placeholder='property')
            query = _outside_literals(query, _PROPERTY_PLACEHOLDER, _sql_identifier(column))
        query = _outside_literals(query, _OBJECT_PLACEHOLDER, INPUT_VIEW)
        thresholds = _thresholds(check)

        base = self.base_name('sql')
        several = len(thresholds) > 1
        dimension = (getattr(check, 'dimension', None) or '').strip() or None
        rules = []
        # a newline before ")": a trailing line comment can't swallow it
        wrapped = '(' + query + '\n)'
        for threshold in thresholds:
            condition = f"SELECT {threshold.violation_sql(wrapped)} AS condition"
            metadata = self.metadata(rule_type='sql', threshold_field=threshold.field,
                                     threshold=threshold.metadata_value(), dimension=dimension)
            rules.append(self.rule_dict(
                {'function': 'sql_query', 'arguments': {'query': condition, 'condition_column': 'condition'}},
                f"{base}_{threshold.field}" if several else base, metadata))
        return rules

    # custom ----------------------------------------------------------------
    def custom(self) -> List[Dict[str, Any]]:
        check = self.check
        engine = (getattr(check, 'engine', None) or '').strip().lower()
        if engine != 'dqx':
            raise _Unmappable(UNMAPPABLE_CUSTOM_ENGINE, engine=engine[:32])
        impl = odcs_implementation(getattr(check, 'implementation', None))
        if isinstance(impl, str):
            impl = _yaml_object(impl)
        inner = impl.get('check') if isinstance(impl, dict) else None
        if not (isinstance(inner, dict) and isinstance(inner.get('function'), str) and inner['function'].strip()
                and isinstance(inner.get('arguments', {}), dict)):
            raise _Unmappable(UNMAPPABLE_CUSTOM_IMPLEMENTATION)
        rule_criticality = impl.get('criticality')
        if rule_criticality is not None and rule_criticality not in (CRITICALITY_ERROR, CRITICALITY_WARN):
            raise _Unmappable(UNMAPPABLE_CUSTOM_IMPLEMENTATION, criticality=str(rule_criticality)[:16])
        row_filter = impl.get('filter')
        if row_filter is not None and (not isinstance(row_filter, str) or not sql_query_safe(row_filter)):
            raise _Unmappable(UNMAPPABLE_SQL_UNSAFE)
        own = impl.get('user_metadata') if isinstance(impl.get('user_metadata'), dict) else {}
        # the implementation's metadata may add keys, never replace Ontos provenance
        metadata = {**{str(k): json.dumps(v) if isinstance(v, (dict, list)) else str(v)
                       for k, v in own.items() if v is not None},
                    **self.metadata(rule_type='custom', function=inner['function'])}
        name = impl.get('name') if isinstance(impl.get('name'), str) and impl.get('name').strip() else None
        return [self.rule_dict(dict(inner), _slug(name) if name else self.base_name(inner['function']),
                               metadata, rule_criticality, row_filter)]

    def translate(self) -> List[Dict[str, Any]]:
        if (getattr(self.check, 'level', None) or '').strip().lower() == 'contract':
            raise _Unmappable(UNMAPPABLE_LEVEL_CONTRACT)
        if is_library(self.kind):
            return self.library()
        if self.kind == 'sql':
            return self.sql()
        if self.kind == 'custom':
            return self.custom()
        if self.kind == 'text':
            raise _Unmappable(UNMAPPABLE_TEXT)
        raise _Unmappable(UNMAPPABLE_TYPE, type=self.kind[:32])


def _unique_names(checks: List[Dict[str, Any]], taken: Set[str]) -> None:
    for check in checks:
        base = check['name']
        n = 1
        while check['name'] in taken:
            n += 1
            check['name'] = f"{base}_{n}"
        taken.add(check['name'])


def translate_rule(check: Any, target: RuleTarget, taken_names: Optional[Set[str]] = None
                   ) -> Tuple[Optional[TranslatedRule], Optional[UnmappableRule]]:
    """One stored rule as DQX checks, or why it can't be. ``taken_names``: names
    already used (updated), so check names stay unique across a contract."""
    def unmappable(code: str, params: Dict[str, Any]) -> Tuple[None, UnmappableRule]:
        return None, UnmappableRule(
            check_id=getattr(check, 'id', None), name=getattr(check, 'name', None),
            schema_object=target.schema_object, property=target.property,
            code=code, params=params,
        )

    try:
        rule = _Rule(check, target)
        checks = rule.translate()
    except _Unmappable as e:
        return unmappable(e.code, dict(e.params))
    except Exception:  # a stored value of an unexpected type: listed, not a 500
        logger.warning('Could not translate quality rule %s', getattr(check, 'id', None), exc_info=True)
        return unmappable(UNMAPPABLE_RULE_INVALID, {})
    _unique_names(checks, taken_names if taken_names is not None else set())
    return TranslatedRule(getattr(check, 'id', None), rule.fingerprint, checks), None


def translate_rules(rules: Iterable[Tuple[Any, RuleTarget]]) -> Translation:
    """Rules (with their targets) as DQX checks; the ones DQX can't run listed
    with their code. Check names are unique across the set."""
    result = Translation()
    taken: Set[str] = set()
    for check, target in rules:
        translated, unmappable = translate_rule(check, target, taken)
        if translated is not None:
            result.rules.append(translated)
        else:
            result.unmappable.append(unmappable)
    return result


def checks_by_object(translation: Translation) -> Dict[str, List[Dict[str, Any]]]:
    """The checks grouped by their schema object (DQX runs checks per table)."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for check in translation.checks:
        out.setdefault(check['user_metadata'].get('schema_object', ''), []).append(check)
    return out


__all__: Sequence[str] = (
    'RuleTarget', 'TranslatedRule', 'Translation', 'UnmappableRule', 'UNMAPPABLE_CODES',
    'criticality', 'translate_rule', 'translate_rules', 'checks_by_object', 'sql_query_safe',
)
