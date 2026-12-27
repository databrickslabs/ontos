"""The quality rule model (#1101): rule names, origins, fingerprints and conflicts.

A library rule names what it measures with an ODCS ``metric`` (v3.1.0 on, unchanged
in v3.2.0) and gives it ``arguments`` (an object, e.g. ``{"validValues": [...]}``).
The free-text ``rule`` of v3.0.x (and of the Ontos rule form) stays readable as a
legacy name. This module is the one place that decides what a name means:

* an ODCS metric (any letter case): status ``metric``;
* a name of ``RULE_ALIASES``, the documented alias table
  (``docs/handbook/data-quality.md#rule-names``): status ``alias``, with its metric;
* a name of ``LEGACY_RULE_NAMES``, known but without one metric (its operator holds
  what an ODCS rule keeps in ``arguments``): status ``legacy``, no metric;
* any other name: status ``unknown``, reported on save and in the contract's
  rule validation.

A rule's ``origin`` tells who produced it: ``contract`` (authored on the contract,
imported with it, or entered on its page), ``ontology`` (derived from SHACL),
``suggestion`` (an accepted suggestion) or ``profiling``.

``rule_fingerprint`` identifies a rule by its target (schema object and column) and
its normalized rule, so compilers can dedupe the same rule arriving from two sources
and results can be matched back. ``find_conflicts`` lists rules from different
origins that disagree on one target; for gating, the contract wins.

Pure: no database, no I/O.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from src.common.api_errors import CodedValueError

# ── vocabulary ──────────────────────────────────────────────────────────────

# The metrics of a library rule from ODCS v3.1.0 on (an enum in the schema).
ODCS_METRICS: Tuple[str, ...] = (
    'nullValues', 'missingValues', 'invalidValues', 'duplicateValues', 'rowCount',
)

# Legacy rule name -> ODCS metric, where the name means exactly that metric.
# Matched in any letter case. Sources: the ODCS v3.0.x examples (nullCheck,
# duplicateCount, validValues, rowCount), Ontos demo contracts and rule form
# (nullCount, notNull, unique, rowCountCheck) and DQX check functions
# (is_not_null, is_unique), which DQX profiling suggestions are named after.
RULE_ALIASES: Dict[str, str] = {
    'nullCheck': 'nullValues',
    'nullCount': 'nullValues',
    'notNull': 'nullValues',
    'not_null': 'nullValues',
    'is_not_null': 'nullValues',
    'duplicateCount': 'duplicateValues',
    'unique': 'duplicateValues',
    'is_unique': 'duplicateValues',
    'validValues': 'invalidValues',
    'rowCountCheck': 'rowCount',
}

# Known legacy names with no single metric: the rule's operator holds the value
# list, pattern or range an ODCS rule keeps in ``arguments`` or in an operator of
# another meaning, so converting them would change what the rule says. They stay
# as they are (not flagged as unknown) until someone rewrites them.
LEGACY_RULE_NAMES: Tuple[str, ...] = (
    'enumValues', 'regex', 'pattern', 'rangeCheck', 'min_max', 'is_in',
    'is_not_null_or_empty',
)

RULE_ORIGINS: Tuple[str, ...] = ('contract', 'ontology', 'suggestion', 'profiling')
DEFAULT_ORIGIN = 'contract'

STATUS_METRIC = 'metric'
STATUS_ALIAS = 'alias'
STATUS_LEGACY = 'legacy'
STATUS_UNKNOWN = 'unknown'

CONFLICT_THRESHOLD = 'threshold'
CONFLICT_REQUIRED_NULLABLE = 'required_nullable'

_METRICS_BY_LOWER = {m.lower(): m for m in ODCS_METRICS}
_ALIASES_BY_LOWER = {name.lower(): (name, metric) for name, metric in RULE_ALIASES.items()}
_LEGACY_BY_LOWER = {name.lower(): name for name in LEGACY_RULE_NAMES}


class QualityRuleOriginInvalidError(CodedValueError):
    """A quality rule whose origin is not one of ``RULE_ORIGINS``."""

    code = 'quality_rule_origin_invalid'

    def __init__(self, origin: Any):
        super().__init__(
            "Unknown quality rule origin. Use one of: " + ", ".join(RULE_ORIGINS) + ".",
            origin=str(origin)[:64], allowed=list(RULE_ORIGINS),
        )


class QualityRuleArgumentsInvalidError(CodedValueError):
    """Quality rule ``arguments`` that are not a JSON object."""

    code = 'quality_rule_arguments_invalid'

    def __init__(self):
        super().__init__("Quality rule arguments must be a JSON object.")


def is_library(kind: Optional[str]) -> bool:
    """A rule of the ``library`` type (the default; any letter case)."""
    return (kind or 'library').strip().lower() == 'library'


@dataclass(frozen=True)
class RuleName:
    """What a library rule's name means."""

    metric: Optional[str]
    status: Optional[str]
    legacy_name: Optional[str] = None


def resolve_rule_name(metric: Optional[str] = None, rule: Optional[str] = None) -> RuleName:
    """The meaning of a library rule named by ``metric`` and/or the legacy ``rule``.

    A stored metric wins; otherwise the legacy name is looked up (ODCS metric,
    alias table, known legacy names).
    """
    if metric and metric.strip():
        known = _METRICS_BY_LOWER.get(metric.strip().lower())
        if known:
            return RuleName(known, STATUS_METRIC)
        return RuleName(None, STATUS_UNKNOWN, metric)
    if not rule or not rule.strip():
        return RuleName(None, None)
    key = rule.strip().lower()
    if key in _METRICS_BY_LOWER:
        return RuleName(_METRICS_BY_LOWER[key], STATUS_METRIC)
    if key in _ALIASES_BY_LOWER:
        name, mapped = _ALIASES_BY_LOWER[key]
        return RuleName(mapped, STATUS_ALIAS, name)
    if key in _LEGACY_BY_LOWER:
        return RuleName(None, STATUS_LEGACY, _LEGACY_BY_LOWER[key])
    return RuleName(None, STATUS_UNKNOWN, rule)


def rule_status(metric: Optional[str], rule: Optional[str]) -> Optional[str]:
    """The status the page shows for a stored library rule: ``alias`` when its
    metric came from a legacy name (the form then shows a "legacy name" hint),
    ``metric`` when it has a metric otherwise, else what its legacy name is."""
    resolved = resolve_rule_name(metric, rule)
    if resolved.status == STATUS_METRIC and metric:
        by_rule = resolve_rule_name(rule=rule)
        if by_rule.status == STATUS_ALIAS and by_rule.metric == resolved.metric:
            return STATUS_ALIAS
    return resolved.status


def library_columns(metric: Optional[str], rule: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """The ``metric`` and ``rule`` columns for an incoming library rule.

    ``metric`` only ever holds an ODCS metric (spelled as ODCS does). A ``metric``
    that is none (older exports wrote legacy names such as ``enumValues`` there)
    is kept as the legacy ``rule``, so it is exported as it came. Without a
    metric, the legacy name's alias gives it.
    """
    metric = metric.strip() if isinstance(metric, str) and metric.strip() else None
    rule = rule if isinstance(rule, str) and rule.strip() else None
    known = _METRICS_BY_LOWER.get(metric.lower()) if metric else None
    if metric and not known:
        rule = rule or metric
    if known is None:
        known = resolve_rule_name(rule=rule).metric
    return known, rule


def checked_origin(origin: Optional[str]) -> str:
    """A rule's origin, ``contract`` when none is given; refuses unknown origins."""
    if origin is None or (isinstance(origin, str) and not origin.strip()):
        return DEFAULT_ORIGIN
    value = origin.strip().lower() if isinstance(origin, str) else origin
    if value not in RULE_ORIGINS:
        raise QualityRuleOriginInvalidError(origin)
    return value


def arguments_text(arguments: Any) -> Optional[str]:
    """``arguments`` for the text column: a JSON object (or its text) as sorted JSON;
    nothing for none or an empty object. Refuses anything else."""
    if arguments is None:
        return None
    if isinstance(arguments, str):
        if not arguments.strip():
            return None
        try:
            arguments = json.loads(arguments)
        except ValueError as e:
            raise QualityRuleArgumentsInvalidError() from e
    if not isinstance(arguments, dict):
        raise QualityRuleArgumentsInvalidError()
    if not arguments:
        return None
    return json.dumps(arguments, sort_keys=True)


def arguments_value(text: Optional[str]) -> Optional[Dict[str, Any]]:
    """The stored ``arguments`` as the object; nothing when none (or unreadable)."""
    if not text:
        return None
    if isinstance(text, dict):
        return text or None
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) and value else None


def quality_rule_columns(rule: Dict[str, Any]) -> Dict[str, Any]:
    """``metric``, ``rule``, ``arguments`` and ``origin`` columns of an incoming rule
    (an ODCS check or the API's ``QualityRule``).

    Library rules split their name into ``metric`` and the legacy ``rule``; other
    types keep ``rule`` (or a ``metric`` sent with them) as before. Refuses an
    unknown origin and arguments that are not an object, with a code.
    """
    if is_library(rule.get('type')):
        metric, name = library_columns(rule.get('metric'), rule.get('rule'))
        arguments = arguments_text(rule.get('arguments'))
    else:
        # ODCS defines arguments on library rules only
        metric, name, arguments = None, rule.get('rule') or rule.get('metric'), None
    return {
        'metric': metric,
        'rule': name,
        'arguments': arguments,
        'origin': checked_origin(rule.get('origin')),
    }


def suggestion_metric(suggestion: Any) -> Optional[str]:
    """The metric of a library suggestion: from its metric or rule, else from its
    name (DQX names suggestions after the check function, e.g. ``is_not_null``)."""
    metric, _ = library_columns(getattr(suggestion, 'metric', None), getattr(suggestion, 'rule', None))
    if metric:
        return metric
    return resolve_rule_name(rule=getattr(suggestion, 'name', None)).metric


# ── fingerprint ─────────────────────────────────────────────────────────────

# Operator columns -> ODCS names (scalars), and the [min, max] pairs
_SCALAR_OPERATORS = (
    ('must_be', 'mustBe'), ('must_not_be', 'mustNotBe'),
    ('must_be_gt', 'mustBeGreaterThan'), ('must_be_ge', 'mustBeGreaterOrEqualTo'),
    ('must_be_lt', 'mustBeLessThan'), ('must_be_le', 'mustBeLessOrEqualTo'),
)
_RANGE_OPERATORS = (
    ('must_be_between_min', 'must_be_between_max', 'mustBeBetween'),
    ('must_not_between_min', 'must_not_between_max', 'mustNotBeBetween'),
)


def _number(value: Any) -> Any:
    """A number (or numeric text) as a canonical JSON scalar; anything else as is."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float, Decimal)) or isinstance(value, str):
        try:
            dec = Decimal(str(value).strip())
        except (InvalidOperation, ValueError):
            return value.strip() if isinstance(value, str) else value
        if not dec.is_finite() or abs(dec.adjusted()) > 30:
            # no int/float of a huge exponent: compare such values as their text
            return str(value).strip().lower()
        if dec == dec.to_integral_value():
            return int(dec)
        return float(dec)
    return value


def _canonical(value: Any) -> Any:
    """JSON-ready value with sorted object keys and order-free scalar lists (sets of
    valid values, missing values ...). JSON types are kept: a JSON number compares
    as a number (``1`` equals ``1.0``), but text stays text, so ``"01"``, ``"1"``
    and ``1`` differ (leading-zero codes such as states or zip codes). Only the
    operator columns, which store numbers as text, compare numeric text as numbers
    (``_operators``)."""
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        items = [_canonical(v) for v in value]
        if all(not isinstance(v, (dict, list)) for v in items):
            return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, default=str))
        return items
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return _number(value)
    return value


def _operators(check: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for column, name in _SCALAR_OPERATORS:
        value = getattr(check, column, None)
        if value is not None and value != '':
            out[name] = _number(value)
    for low_column, high_column, name in _RANGE_OPERATORS:
        low, high = getattr(check, low_column, None), getattr(check, high_column, None)
        if low not in (None, '') or high not in (None, ''):
            out[name] = [_number(low), _number(high)]
    return out


def _collapsed(text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    value = re.sub(r'\s+', ' ', str(text)).strip().rstrip(';').strip()
    return value or None


def _implementation(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return _canonical(json.loads(value))
        except ValueError:
            return _collapsed(value)
    return _canonical(value)


def _rule_key(check: Any) -> Dict[str, Any]:
    """What a rule checks, without its thresholds."""
    kind = (getattr(check, 'type', None) or 'library').strip().lower()
    key: Dict[str, Any] = {'type': kind}
    if is_library(kind):
        name = resolve_rule_name(getattr(check, 'metric', None), getattr(check, 'rule', None))
        key['metric'] = name.metric or (name.legacy_name or '').strip().lower() or None
        args = getattr(check, 'arguments', None)
        args = arguments_value(args) if isinstance(args, str) else (args or None)
        key['arguments'] = _canonical(args) if args else None
    elif kind == 'sql':
        key['query'] = _collapsed(getattr(check, 'query', None))
    elif kind == 'custom':
        key['engine'] = (getattr(check, 'engine', None) or '').strip().lower() or None
        key['implementation'] = _implementation(getattr(check, 'implementation', None))
    else:  # text
        text = _collapsed(getattr(check, 'description', None))
        key['text'] = text.lower() if text else None
    return key


def _thresholds(check: Any) -> Dict[str, Any]:
    unit = (getattr(check, 'unit', None) or 'rows').strip().lower()
    return {'operators': _operators(check), 'unit': unit}


def _target(schema_object: Optional[str], prop: Optional[str]) -> Dict[str, Optional[str]]:
    return {
        'object': (schema_object or '').strip().lower() or None,
        'column': (prop or '').strip().lower() or None,
    }


def normalized_rule(check: Any) -> Dict[str, Any]:
    """The rule as the fingerprint sees it: what it checks plus its thresholds.

    Name, description (except for ``text`` rules), severity, dimension, origin,
    schedule and ids are not part of it.
    """
    return {**_rule_key(check), **_thresholds(check)}


def rule_fingerprint(check: Any, schema_object: Optional[str], prop: Optional[str]) -> str:
    """SHA-256 (hex) of the rule's target (object and column names, any letter case)
    and its normalized rule."""
    payload = {'target': _target(schema_object, prop), 'rule': normalized_rule(check)}
    blob = json.dumps(payload, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()


# ── validation: unknown names and conflicts ─────────────────────────────────

@dataclass
class RuleTarget:
    """A stored rule with its target names, for validation."""

    check: Any
    schema_object: Optional[str]
    property: Optional[str]
    property_required: Optional[bool] = None


@dataclass
class UnknownRule:
    check_id: Optional[str]
    name: Optional[str]
    rule: Optional[str]
    status: str
    schema_object: Optional[str]
    property: Optional[str]


@dataclass
class ConflictingCheck:
    check_id: Optional[str]
    name: Optional[str]
    origin: str
    severity: Optional[str]
    thresholds: Dict[str, Any]


@dataclass
class RuleConflict:
    kind: str
    schema_object: Optional[str]
    property: Optional[str]
    metric: Optional[str]
    checks: List[ConflictingCheck] = field(default_factory=list)
    # The contract's rules (all its tiers), which gating uses; none when no rule
    # is the contract's or when the column's own ``required`` flag decides
    # (required_nullable).
    winner_check_ids: List[str] = field(default_factory=list)
    contract_required: Optional[bool] = None


def _origin(check: Any) -> str:
    return (getattr(check, 'origin', None) or DEFAULT_ORIGIN)


def _conflicting(check: Any) -> ConflictingCheck:
    return ConflictingCheck(
        check_id=getattr(check, 'id', None), name=getattr(check, 'name', None),
        origin=_origin(check), severity=getattr(check, 'severity', None),
        thresholds=_thresholds(check),
    )


def unknown_rules(targets: Iterable[RuleTarget]) -> List[UnknownRule]:
    """Library rules whose name is neither an ODCS metric, an alias nor a known
    legacy name."""
    found: List[UnknownRule] = []
    for target in targets:
        check = target.check
        if not is_library(getattr(check, 'type', None)):
            continue
        name = resolve_rule_name(getattr(check, 'metric', None), getattr(check, 'rule', None))
        if name.status == STATUS_UNKNOWN:
            found.append(UnknownRule(
                check_id=getattr(check, 'id', None), name=getattr(check, 'name', None),
                rule=getattr(check, 'metric', None) or getattr(check, 'rule', None),
                status=STATUS_UNKNOWN, schema_object=target.schema_object, property=target.property,
            ))
    return found


def _forbids_nulls(operators: Dict[str, Any], unit: str) -> Optional[bool]:
    """Whether a nullValues rule allows no null at all: its upper bound on the null
    count (or percentage) leaves only 0. None when no operator bounds it."""
    def number(value):
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    bounds = []  # (bound, inclusive)
    if number(operators.get('mustBe')) is not None:
        bounds.append((operators['mustBe'], True))
    if number(operators.get('mustBeLessOrEqualTo')) is not None:
        bounds.append((operators['mustBeLessOrEqualTo'], True))
    if number(operators.get('mustBeLessThan')) is not None:
        bounds.append((operators['mustBeLessThan'], False))
    between = operators.get('mustBeBetween')
    if isinstance(between, list) and len(between) == 2 and number(between[1]) is not None:
        bounds.append((between[1], True))
    if not bounds:
        return None
    for bound, inclusive in bounds:
        if unit == 'rows':
            # whole counts: "<= 0.5" and "< 1" leave only 0
            if (inclusive and bound < 1) or (not inclusive and bound <= 1):
                return True
        elif bound <= 0:  # a percentage: only a bound of 0 leaves only 0
            return True
    return False


def find_conflicts(targets: Sequence[RuleTarget]) -> List[RuleConflict]:
    """Rules from different origins that disagree on one target.

    * ``threshold``: the same rule (same target, metric or query, arguments) from
      two or more origins with different thresholds. Tiers from one origin
      (e.g. a warning and an error threshold) are not a conflict.
    * ``required_nullable``: a column the contract marks required that a
      ``nullValues`` rule of another origin lets be null, or a nullable column that
      such a rule requires. The column's flag (the contract) wins.
    """
    conflicts: List[RuleConflict] = []
    groups: Dict[str, List[RuleTarget]] = {}
    for target in targets:
        key = json.dumps({'t': _target(target.schema_object, target.property),
                          'r': _rule_key(target.check)}, sort_keys=True, default=str)
        groups.setdefault(key, []).append(target)

    for members in groups.values():
        origins = {_origin(m.check) for m in members}
        thresholds = {json.dumps(_thresholds(m.check), sort_keys=True, default=str) for m in members}
        if len(origins) < 2 or len(thresholds) < 2:
            continue
        first = members[0]
        contract_rules = [m.check for m in members if _origin(m.check) == DEFAULT_ORIGIN]
        conflicts.append(RuleConflict(
            kind=CONFLICT_THRESHOLD, schema_object=first.schema_object, property=first.property,
            metric=_rule_key(first.check).get('metric'),
            checks=[_conflicting(m.check) for m in members],
            winner_check_ids=[getattr(c, 'id', None) for c in contract_rules],
        ))

    for target in targets:
        check = target.check
        if target.property is None or target.property_required is None:
            continue
        # An accepted suggestion was reviewed into the contract by its steward:
        # only rules from other sources (ontology, profiling) disagree with it.
        if _origin(check) in (DEFAULT_ORIGIN, 'suggestion') or not is_library(getattr(check, 'type', None)):
            continue
        name = resolve_rule_name(getattr(check, 'metric', None), getattr(check, 'rule', None))
        if name.metric != 'nullValues':
            continue
        forbids = _forbids_nulls(_operators(check), _thresholds(check)['unit'])
        if forbids is None or forbids == bool(target.property_required):
            continue
        conflicts.append(RuleConflict(
            kind=CONFLICT_REQUIRED_NULLABLE, schema_object=target.schema_object,
            property=target.property, metric='nullValues', checks=[_conflicting(check)],
            contract_required=bool(target.property_required),
        ))
    return conflicts
