"""Comparison operators of ODCS data quality rules.

ODCS v3.x names them ``mustBe``, ``mustNotBe``, ``mustBeGreaterThan``,
``mustBeGreaterOrEqualTo``, ``mustBeLessThan``, ``mustBeLessOrEqualTo``,
``mustBeBetween`` and ``mustNotBeBetween`` (the last two take ``[min, max]``).
The contract wizard and API use shorter names (``mustBeGt``,
``mustBeBetweenMin`` ...). Both are read; the ODCS export writes the ODCS names.
Values are stored as text (``0`` included) and exported as numbers again when
they are numbers.

A check's ``tags`` (an array) and an object ``implementation`` are stored as
JSON text (the columns are text), and exported in the shape they came in.
"""
from typing import Any, Dict, Optional

from src.utils.odcs_values import dumps, strict_loads

# column -> accepted keys (ODCS name first)
_SCALAR_OPERATORS = {
    'must_be': ('mustBe', 'must_be'),
    'must_not_be': ('mustNotBe', 'must_not_be'),
    'must_be_gt': ('mustBeGreaterThan', 'mustBeGt', 'must_be_gt'),
    'must_be_ge': ('mustBeGreaterOrEqualTo', 'mustBeGe', 'must_be_ge'),
    'must_be_lt': ('mustBeLessThan', 'mustBeLt', 'must_be_lt'),
    'must_be_le': ('mustBeLessOrEqualTo', 'mustBeLe', 'must_be_le'),
}
# (min column, max column) -> (ODCS [min, max] key, API min keys, API max keys)
_RANGE_OPERATORS = {
    ('must_be_between_min', 'must_be_between_max'): (
        'mustBeBetween', ('mustBeBetweenMin', 'must_be_between_min'),
        ('mustBeBetweenMax', 'must_be_between_max'),
    ),
    ('must_not_between_min', 'must_not_between_max'): (
        'mustNotBeBetween', ('mustNotBeBetweenMin', 'must_not_between_min'),
        ('mustNotBeBetweenMax', 'must_not_between_max'),
    ),
}


def _first(rule: Dict[str, Any], keys) -> Any:
    for key in keys:
        if rule.get(key) is not None:
            return rule[key]
    return None


def _as_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    return value if isinstance(value, str) else dumps(value)


def _as_value(text: Optional[str]) -> Any:
    """A stored value as exported: numbers (and other JSON) decoded, text as is."""
    if text is None:
        return None
    try:
        return strict_loads(text)
    except (TypeError, ValueError):
        return text


def tags_text(tags: Any) -> Optional[str]:
    """A check's ``tags`` for its text column: an ODCS list as JSON; text (what
    the quality rule form sends) as is."""
    if tags is None or isinstance(tags, str):
        return tags
    return dumps(list(tags) if isinstance(tags, tuple) else tags)


def implementation_text(implementation: Any) -> Optional[str]:
    """A custom check's ``implementation`` for its text column: a string as is
    (JSON-quoted when it would read back as an object or a quoted string), an
    object (ODCS allows both) as JSON."""
    if implementation is None:
        return None
    if isinstance(implementation, str):
        if implementation.lstrip()[:1] in ('{', '"'):
            return dumps(implementation)
        return implementation
    return dumps(implementation)


def odcs_tags(text: Optional[str]) -> Optional[list]:
    """The stored tags as the ODCS list: JSON as stored, other text split at commas."""
    if not text:
        return None
    try:
        value = strict_loads(text)
    except (TypeError, ValueError):
        value = text
    if isinstance(value, str):
        value = [part.strip() for part in value.split(',')]
    if not isinstance(value, list):
        value = [value]
    tags = [str(tag) for tag in value if tag not in (None, '')]
    return tags or None


def odcs_implementation(text: Optional[str]) -> Any:
    """The stored implementation: an object (or a quoted string) as written by
    ``implementation_text``; any other text, arrays included, as is."""
    if not text or text.lstrip()[:1] not in ('{', '"'):
        return text
    try:
        value = strict_loads(text)
    except (TypeError, ValueError):
        return text
    return value if isinstance(value, (dict, str)) else text


def implementation_page_text(text: Optional[str]) -> Optional[str]:
    """A stored implementation as the API and the forms show it: a string as
    the string, an object as its JSON text."""
    value = odcs_implementation(text)
    return value if isinstance(value, str) or value is None else text


def operator_columns(rule: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """Column values for the operators of an incoming rule (any accepted naming)."""
    columns = {column: _as_text(_first(rule, keys)) for column, keys in _SCALAR_OPERATORS.items()}
    for (min_column, max_column), (odcs_key, min_keys, max_keys) in _RANGE_OPERATORS.items():
        low, high = _first(rule, min_keys), _first(rule, max_keys)
        pair = rule.get(odcs_key)
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            low, high = pair
        columns[min_column], columns[max_column] = _as_text(low), _as_text(high)
    return columns


def odcs_operators(check: Any) -> Dict[str, Any]:
    """The operators of a stored check, with their ODCS names."""
    out: Dict[str, Any] = {}
    for column, keys in _SCALAR_OPERATORS.items():
        value = getattr(check, column, None)
        if value is not None:
            out[keys[0]] = _as_value(value)
    for (min_column, max_column), (odcs_key, _, _) in _RANGE_OPERATORS.items():
        low, high = getattr(check, min_column, None), getattr(check, max_column, None)
        if low is not None or high is not None:
            out[odcs_key] = [_as_value(low), _as_value(high)]
    return out


# The metrics and the alias table live in ``quality_rule_model`` (#1101); the
# names below are kept for the callers that import them from here.
from src.utils.quality_rule_model import (  # noqa: E402
    ODCS_METRICS as ODCS_LIBRARY_METRICS,
    RULE_ALIASES as LEGACY_LIBRARY_RULES,
    arguments_value,
    resolve_rule_name,
)


def library_metric(rule: Optional[str]) -> Optional[str]:
    """A library check's rule as a v3.1.0+ metric: an alias mapped
    (`nullCheck` -> `nullValues` ...), a metric in any letter case spelled as
    ODCS does; any other name as it is (the export then fails the schema)."""
    if not rule:
        return rule
    return resolve_rule_name(rule=rule).metric or rule


def uses_metric(api_version: Optional[str]) -> bool:
    """ODCS v3.1.0 renamed a library check's `rule` to `metric` (and requires
    it); v3.0.x only has `rule`."""
    parts = (api_version or 'v3.1.0').lstrip('vV').split('.')
    try:
        return (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0) >= (3, 1)
    except ValueError:
        return True


# column -> ODCS key, in the order the export writes them
_CHECK_FIELDS = (
    ('stable_id', 'id'), ('description', 'description'), ('dimension', 'dimension'),
    ('business_impact', 'businessImpact'), ('severity', 'severity'), ('method', 'method'),
    ('schedule', 'schedule'), ('scheduler', 'scheduler'), ('unit', 'unit'),
    ('query', 'query'), ('engine', 'engine'),
)


def odcs_quality_check(check: Any, api_version: Optional[str], *, stored: bool = False) -> Dict[str, Any]:
    """A stored quality check in ODCS form. Its name goes out as `name`, and
    the library metric as `metric` (v3.1.0 on: the stored metric, else the legacy
    rule name mapped) or `rule` (v3.0.x: the legacy name as stored, else the
    metric). `arguments` of a library check go out from v3.1.0 on (v3.0.x has none).

    ``stored``: the document an editor save completes its payload from (not an
    export): the stored `metric`, legacy `rule`, `arguments` and Ontos `origin`
    are written whatever the version, so recreated checks keep them.
    """
    out: Dict[str, Any] = {'type': check.type}
    if check.name:
        out['name'] = check.name
    metric = getattr(check, 'metric', None)
    is_library = (check.type or 'library').strip().lower() == 'library'
    arguments = arguments_value(getattr(check, 'arguments', None)) if is_library else None
    if stored:
        if metric:
            out['metric'] = metric
        if check.rule:
            out['rule'] = check.rule
        if arguments:
            out['arguments'] = arguments
        out['origin'] = getattr(check, 'origin', None) or 'contract'
    elif uses_metric(api_version):
        if metric:
            out['metric'] = metric
        elif check.rule:
            out['metric'] = library_metric(check.rule) if is_library else check.rule
        if arguments:
            out['arguments'] = arguments
    elif check.rule or metric:
        out['rule'] = check.rule or metric
    for column, key in _CHECK_FIELDS:
        value = getattr(check, column, None)
        if value:
            out[key] = value
    tags = odcs_tags(getattr(check, 'tags', None))
    if tags:
        out['tags'] = tags
    implementation = odcs_implementation(getattr(check, 'implementation', None))
    if implementation:
        out['implementation'] = implementation
    out.update(odcs_operators(check))
    return out
