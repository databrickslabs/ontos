"""The quality rule model (#1101): ODCS metrics, the alias table, origins,
fingerprints and conflicts between sources.

Every metric and every alias of the documented alias table
(``docs/handbook/data-quality.md#rule-names``) has a test here.
"""
from types import SimpleNamespace

import pytest

from src.utils import quality_rule_model as qrm


def _check(**fields):
    base = dict(
        id='c1', name=None, type='library', metric=None, rule=None, arguments=None,
        unit=None, query=None, engine=None, implementation=None, description=None,
        origin='contract', severity='error',
        must_be=None, must_not_be=None, must_be_gt=None, must_be_ge=None,
        must_be_lt=None, must_be_le=None, must_be_between_min=None, must_be_between_max=None,
        must_not_between_min=None, must_not_between_max=None,
    )
    base.update(fields)
    return SimpleNamespace(**base)


# ── metrics and aliases ─────────────────────────────────────────────────────

@pytest.mark.parametrize('metric', qrm.ODCS_METRICS)
def test_each_odcs_metric_resolves_to_itself(metric):
    resolved = qrm.resolve_rule_name(metric=metric)
    assert (resolved.metric, resolved.status) == (metric, qrm.STATUS_METRIC)


@pytest.mark.parametrize('metric', qrm.ODCS_METRICS)
def test_a_metric_in_another_letter_case_is_spelled_as_odcs_does(metric):
    assert qrm.resolve_rule_name(metric=metric.upper()).metric == metric
    assert qrm.resolve_rule_name(rule=metric.lower()).metric == metric


@pytest.mark.parametrize('alias,metric', sorted(qrm.RULE_ALIASES.items()))
def test_each_alias_maps_to_its_metric(alias, metric):
    resolved = qrm.resolve_rule_name(rule=alias)
    assert resolved.metric == metric
    assert resolved.status == qrm.STATUS_ALIAS
    assert resolved.legacy_name == alias


def test_the_alias_table_covers_the_names_ontos_shipped():
    # v3.0.x examples, Ontos demo contracts and DQX check functions
    for name in ('nullCheck', 'nullCount', 'notNull', 'is_not_null', 'duplicateCount',
                 'unique', 'is_unique', 'validValues', 'rowCountCheck'):
        assert name in qrm.RULE_ALIASES
    assert set(qrm.RULE_ALIASES.values()) <= set(qrm.ODCS_METRICS)


@pytest.mark.parametrize('name', sorted(qrm.LEGACY_RULE_NAMES))
def test_a_known_legacy_name_without_a_single_metric_stays_a_legacy_name(name):
    resolved = qrm.resolve_rule_name(rule=name)
    assert resolved.metric is None
    assert resolved.status == qrm.STATUS_LEGACY
    assert resolved.legacy_name == name


def test_a_name_nobody_defined_is_unknown():
    resolved = qrm.resolve_rule_name(rule='col_a is not null')
    assert (resolved.metric, resolved.status) == (None, qrm.STATUS_UNKNOWN)
    assert qrm.resolve_rule_name(metric='nullz').status == qrm.STATUS_UNKNOWN


def test_no_name_at_all_has_no_status():
    assert qrm.resolve_rule_name().status is None


def test_a_stored_metric_wins_over_the_legacy_rule():
    resolved = qrm.resolve_rule_name(metric='duplicateValues', rule='notNull')
    assert (resolved.metric, resolved.status) == ('duplicateValues', qrm.STATUS_METRIC)


def test_the_page_status_says_alias_when_the_metric_came_from_a_legacy_name():
    assert qrm.rule_status('nullValues', 'notNull') == qrm.STATUS_ALIAS
    assert qrm.rule_status('nullValues', None) == qrm.STATUS_METRIC
    assert qrm.rule_status('nullValues', 'col IS NOT NULL') == qrm.STATUS_METRIC
    assert qrm.rule_status(None, 'enumValues') == qrm.STATUS_LEGACY
    assert qrm.rule_status(None, 'whatever') == qrm.STATUS_UNKNOWN


def test_alias_and_metric_lookups_ignore_surrounding_space():
    assert qrm.resolve_rule_name(rule='  notNull ').metric == 'nullValues'


# ── origins ─────────────────────────────────────────────────────────────────

def test_origins_are_the_four_the_issue_defines():
    assert qrm.RULE_ORIGINS == ('contract', 'ontology', 'suggestion', 'profiling')
    assert qrm.DEFAULT_ORIGIN == 'contract'


def test_an_unknown_origin_is_refused_with_a_code():
    with pytest.raises(qrm.QualityRuleOriginInvalidError) as err:
        qrm.checked_origin('robot')
    assert err.value.code == 'quality_rule_origin_invalid'
    assert qrm.checked_origin(None) == 'contract'
    assert qrm.checked_origin('ontology') == 'ontology'


def test_arguments_that_are_not_an_object_are_refused_with_a_code():
    with pytest.raises(qrm.QualityRuleArgumentsInvalidError) as err:
        qrm.arguments_text(['a', 'b'])
    assert err.value.code == 'quality_rule_arguments_invalid'
    with pytest.raises(qrm.QualityRuleArgumentsInvalidError):
        qrm.arguments_text('not json')
    assert qrm.arguments_text(None) is None
    assert qrm.arguments_text({}) is None
    assert qrm.arguments_text('{"validValues": ["a"]}') == '{"validValues": ["a"]}'
    assert qrm.arguments_value('{"validValues": ["a"]}') == {'validValues': ['a']}


# ── fingerprint ─────────────────────────────────────────────────────────────

def test_the_same_rule_from_two_sources_has_the_same_fingerprint():
    from_contract = _check(id='a', origin='contract', metric='nullValues', must_be='0', name='x')
    from_ontology = _check(id='b', origin='ontology', metric='nullValues', must_be=0,
                           name='sh:minCount', description='derived', severity='warning')
    assert qrm.rule_fingerprint(from_contract, 'Orders', 'order_id') == \
        qrm.rule_fingerprint(from_ontology, 'orders', 'ORDER_ID')


def test_a_legacy_alias_and_its_metric_have_the_same_fingerprint():
    legacy = _check(rule='notNull', must_be='0')
    metric = _check(metric='nullValues', must_be='0')
    assert qrm.rule_fingerprint(legacy, 'orders', 'id') == qrm.rule_fingerprint(metric, 'orders', 'id')


def test_numbers_compare_as_numbers():
    assert qrm.rule_fingerprint(_check(metric='rowCount', must_be_gt='1000'), 't', None) == \
        qrm.rule_fingerprint(_check(metric='rowCount', must_be_gt='1000.0'), 't', None)


def test_numeric_text_in_arguments_keeps_its_json_type():
    """Valid values with leading zeros (state or zip codes) are text: "01", "1"
    and 1 are three different rules, and so are "1.0" and "1"."""
    def fp(values):
        return qrm.rule_fingerprint(
            _check(metric='invalidValues', arguments={'validValues': values}, must_be='0'), 't', 'c')

    prints = [fp(['01', '02']), fp(['1', '2']), fp([1, 2]), fp(['1.0']), fp(['1'])]
    assert len(set(prints)) == len(prints)
    # JSON numbers still compare as numbers, and the order of a value set doesn't matter
    assert fp([1, 2]) == fp([2.0, 1])


def test_numeric_text_in_a_custom_implementation_keeps_its_json_type():
    a = _check(type='custom', engine='dqx', implementation='{"allowed": ["01"]}', must_be='0')
    b = _check(type='custom', engine='dqx', implementation='{"allowed": ["1"]}', must_be='0')
    assert qrm.rule_fingerprint(a, 't', 'c') != qrm.rule_fingerprint(b, 't', 'c')


def test_leading_zero_valid_values_are_no_threshold_conflict():
    zero = _check(id='z', origin='contract', metric='invalidValues',
                  arguments={'validValues': ['01', '02']}, must_be='0')
    plain = _check(id='p', origin='ontology', metric='invalidValues',
                   arguments='{"validValues": ["1", "2"]}', must_be='5')
    targets = [qrm.RuleTarget(check=c, schema_object='orders', property='state') for c in (zero, plain)]
    assert qrm.find_conflicts(targets) == []


def test_argument_key_order_and_value_set_order_do_not_matter():
    a = _check(metric='invalidValues', arguments={'validValues': ['b', 'a'], 'x': 1}, must_be='0')
    b = _check(metric='invalidValues', arguments='{"x": 1, "validValues": ["a", "b"]}', must_be='0')
    assert qrm.rule_fingerprint(a, 't', 'c') == qrm.rule_fingerprint(b, 't', 'c')


@pytest.mark.parametrize('change', [
    {'must_be': '1'},
    {'metric': 'duplicateValues'},
    {'unit': 'percent'},
    {'arguments': {'validValues': ['a']}},
])
def test_a_different_rule_has_a_different_fingerprint(change):
    base = dict(metric='nullValues', must_be='0')
    assert qrm.rule_fingerprint(_check(**base), 't', 'c') != \
        qrm.rule_fingerprint(_check(**{**base, **change}), 't', 'c')


def test_another_target_has_another_fingerprint():
    check = _check(metric='nullValues', must_be='0')
    assert qrm.rule_fingerprint(check, 't', 'a') != qrm.rule_fingerprint(check, 't', 'b')
    assert qrm.rule_fingerprint(check, 't', 'a') != qrm.rule_fingerprint(check, 'u', 'a')
    assert qrm.rule_fingerprint(check, 't', None) != qrm.rule_fingerprint(check, 't', 'a')


def test_sql_rules_compare_their_query_without_layout():
    a = _check(type='sql', query='SELECT COUNT(*)\n  FROM ${table};', must_be='0')
    b = _check(type='sql', query='SELECT COUNT(*) FROM ${table}', must_be=0)
    assert qrm.rule_fingerprint(a, 't', None) == qrm.rule_fingerprint(b, 't', None)


def test_fingerprints_are_sha256_hex():
    fp = qrm.rule_fingerprint(_check(metric='rowCount', must_be_gt='0'), 't', None)
    assert len(fp) == 64 and int(fp, 16) >= 0


# ── conflicts ───────────────────────────────────────────────────────────────

def _target(check, obj='orders', prop='amount', required=None):
    return qrm.RuleTarget(check=check, schema_object=obj, property=prop, property_required=required)


def test_different_thresholds_from_two_sources_are_a_conflict_the_contract_wins():
    contract = _check(id='c', origin='contract', metric='nullValues', must_be='0')
    ontology = _check(id='o', origin='ontology', metric='nullValues', must_be_le='5')

    conflicts = qrm.find_conflicts([_target(contract), _target(ontology)])

    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict.kind == qrm.CONFLICT_THRESHOLD
    assert {c.check_id for c in conflict.checks} == {'c', 'o'}
    assert conflict.winner_check_ids == ['c']
    assert (conflict.schema_object, conflict.property) == ('orders', 'amount')


def test_the_same_rule_from_two_sources_is_no_conflict():
    a = _check(id='a', origin='contract', metric='nullValues', must_be='0')
    b = _check(id='b', origin='ontology', metric='nullValues', must_be=0)
    assert qrm.find_conflicts([_target(a), _target(b)]) == []


def test_tiers_from_one_source_are_no_conflict():
    warn = _check(id='w', origin='contract', metric='nullValues', must_be_le='5', severity='warning')
    err = _check(id='e', origin='contract', metric='nullValues', must_be_le='10', severity='error')
    assert qrm.find_conflicts([_target(warn), _target(err)]) == []


def test_rules_on_other_columns_are_no_conflict():
    a = _check(id='a', origin='contract', metric='nullValues', must_be='0')
    b = _check(id='b', origin='ontology', metric='nullValues', must_be_le='5')
    assert qrm.find_conflicts([_target(a, prop='x'), _target(b, prop='y')]) == []


def test_without_a_contract_rule_nobody_wins():
    a = _check(id='a', origin='suggestion', metric='rowCount', must_be_gt='10')
    b = _check(id='b', origin='ontology', metric='rowCount', must_be_gt='100')
    conflicts = qrm.find_conflicts([_target(a, prop=None), _target(b, prop=None)])
    assert len(conflicts) == 1 and conflicts[0].winner_check_ids == []


def test_a_required_column_that_another_source_lets_be_null_is_a_conflict():
    lenient = _check(id='o', origin='ontology', metric='nullValues', must_be_le='3')
    conflicts = qrm.find_conflicts([_target(lenient, required=True)])
    assert [c.kind for c in conflicts] == [qrm.CONFLICT_REQUIRED_NULLABLE]
    assert conflicts[0].contract_required is True
    assert conflicts[0].winner_check_ids == []  # the column's own flag wins


def test_a_nullable_column_that_another_source_requires_is_a_conflict():
    strict = _check(id='o', origin='ontology', metric='nullValues', must_be='0')
    conflicts = qrm.find_conflicts([_target(strict, required=False)])
    assert [c.kind for c in conflicts] == [qrm.CONFLICT_REQUIRED_NULLABLE]
    assert conflicts[0].contract_required is False


def test_the_contract_own_null_rule_never_conflicts_with_its_required_flag():
    own = _check(id='c', origin='contract', metric='nullValues', must_be_le='3')
    assert qrm.find_conflicts([_target(own, required=True)]) == []


def test_unknown_rule_names_are_listed():
    unknown = _check(id='u', rule='amount > 0 please')
    legacy = _check(id='l', rule='enumValues')
    fine = _check(id='f', metric='rowCount')
    sql = _check(id='s', type='sql', query='SELECT 1')
    found = qrm.unknown_rules([_target(unknown), _target(legacy), _target(fine), _target(sql)])
    assert [(f.check_id, f.status) for f in found] == [('u', 'unknown')]


def test_the_rule_form_hint_uses_the_same_alias_table():
    """The rule form's live hint (frontend ``lib/quality-rule-model.ts``) keeps a
    copy of the alias table and the legacy names; it must match this one."""
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parents[4] / 'frontend' / 'src' / 'lib' / 'quality-rule-model.ts').read_text()
    aliases_block = source.split('const ALIASES', 1)[1].split('}', 1)[0]
    aliases = dict(re.findall(r"(\w+): '(\w+)'", aliases_block))
    assert aliases == {name.lower(): metric for name, metric in qrm.RULE_ALIASES.items()}
    legacy = set(re.findall(r"'(\w+)'", source.split('const LEGACY', 1)[1].split(')', 1)[0]))
    assert legacy == {name.lower() for name in qrm.LEGACY_RULE_NAMES}


def test_every_contract_tier_is_used_for_gating():
    warn = _check(id='w', origin='contract', metric='nullValues', must_be_le='5', severity='warning')
    err = _check(id='e', origin='contract', metric='nullValues', must_be_le='10', severity='error')
    other = _check(id='o', origin='ontology', metric='nullValues', must_be='0')
    (conflict,) = qrm.find_conflicts([_target(warn), _target(err), _target(other)])
    assert sorted(conflict.winner_check_ids) == ['e', 'w']


@pytest.mark.parametrize('operators,unit,forbids', [
    ({'must_be': '0'}, None, True),
    ({'must_be_le': '0.5'}, None, True),
    ({'must_be_lt': '1'}, None, True),
    ({'must_be_lt': '0.5'}, None, True),
    ({'must_be_between_min': '0', 'must_be_between_max': '0'}, None, True),
    ({'must_be': '0', 'must_be_ge': '0'}, None, True),
    ({'must_be_le': '3'}, None, False),
    ({'must_be_le': '0.5'}, 'percent', False),
    ({'must_be': '0'}, 'percent', True),
])
def test_whether_a_null_rule_forbids_nulls_follows_its_upper_bound(operators, unit, forbids):
    check = _check(id='o', origin='ontology', metric='nullValues', unit=unit, **operators)
    # a nullable column: a rule that forbids nulls disagrees with it
    conflicts = qrm.find_conflicts([_target(check, required=False)])
    assert bool(conflicts) is forbids


def test_an_accepted_suggestion_is_no_required_conflict():
    accepted = _check(id='s', origin='suggestion', metric='nullValues', must_be='0')
    assert qrm.find_conflicts([_target(accepted, required=False)]) == []


def test_a_huge_exponent_does_not_blow_up_the_fingerprint():
    fp = qrm.rule_fingerprint(_check(metric='rowCount', must_be_gt='1e999999999'), 't', None)
    assert len(fp) == 64


def test_the_rule_type_is_matched_in_any_letter_case():
    assert qrm.quality_rule_columns({'type': 'Library', 'rule': 'notNull'})['metric'] == 'nullValues'
    assert qrm.unknown_rules([_target(_check(type='LIBRARY', rule='zzz'))])[0].rule == 'zzz'


def test_arguments_are_kept_on_library_rules_only():
    assert qrm.quality_rule_columns({'type': 'sql', 'arguments': {'a': 1}})['arguments'] is None
    assert qrm.quality_rule_columns({'type': 'library', 'metric': 'invalidValues',
                                     'arguments': {'a': 1}})['arguments'] == '{"a": 1}'
