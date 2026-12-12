"""The default roles get their concept permissions on new installs and, safely, on existing ones (#1957).

The seed (DEFAULT_ROLE_PERMISSIONS and data/settings.yaml) must agree, mirroring
business-glossary: DGO Admin, Steward Read/Write, Consumer and Producer Read-only on
semantic-models; DGO Admin and Steward Read/Write on term-mapping. The migration
ab4_consumer_semantic_read grants the same levels only to a row that still equals a
seeded definition of its role.
"""
import importlib.util
import json
import logging
from pathlib import Path

import pytest
import yaml
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text

from src.common.features import ACCESS_LEVEL_ORDER, FeatureAccessLevel, get_feature_config
from src.controller.settings_manager import DEFAULT_ROLE_PERMISSIONS

BACKEND = Path(__file__).resolve().parents[3]
_MIGRATION = BACKEND / 'alembic' / 'versions' / 'ab4_consumer_semantic_read.py'

DGO, STEWARD, CONSUMER, PRODUCER = 'Data Governance Officer', 'Data Steward', 'Data Consumer', 'Data Producer'
ROLES = (DGO, STEWARD, CONSUMER, PRODUCER)

# The decided seed (#1957): mirror business-glossary. Producer has no term-mapping.
EXPECTED_GRANTS = {
    DGO: {'semantic-models': 'Admin', 'term-mapping': 'Admin'},
    STEWARD: {'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'},
    CONSUMER: {'semantic-models': 'Read-only'},
    PRODUCER: {'semantic-models': 'Read-only'},
}


def _migration():
    spec = importlib.util.spec_from_file_location('ab4_consumer_semantic_read', _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _yaml_role(role):
    roles = yaml.safe_load((BACKEND / 'src' / 'data' / 'settings.yaml').read_text())['roles']
    return next(r for r in roles if r['name'] == role)


def _seeder_fallback(allowed_levels):
    """The level ensure_default_roles_exist stores for a feature the seed doesn't name."""
    if FeatureAccessLevel.NONE in allowed_levels:
        return FeatureAccessLevel.NONE.value
    return min(allowed_levels, key=lambda lvl: ACCESS_LEVEL_ORDER.get(lvl, 0)).value


def _seeded_row(seed):
    """What the seeder stores for ``seed`` (a migration snapshot): every known feature,
    with unnamed ones at the seeder's fallback, derived from features.py (not from the
    migration's own _NO_NONE_FALLBACK)."""
    return {
        feature: seed.get(feature, _seeder_fallback(config.get('allowed_levels', [])))
        for feature, config in get_feature_config().items()
    }


def _yaml_seeded_row(role=CONSUMER):
    """What the seeder stored for ``role`` from settings.yaml before #1957."""
    return _seeded_row(_migration()._SEED_YAML[role])


def _code_seeded_row(role=CONSUMER):
    return _seeded_row(_migration()._SEED_CODE[role])


def _without_grants(row, role):
    """The row as it was before #1957's grants: the granted features at 'None'."""
    return {**row, **{f: 'None' for f in EXPECTED_GRANTS[role]}}


# --- The seed ---------------------------------------------------------------

@pytest.mark.parametrize('role', ROLES)
def test_new_installs_seed_the_concept_grants_in_code_and_yaml(role):
    yaml_fp = _yaml_role(role)['feature_permissions']
    for feature, level in EXPECTED_GRANTS[role].items():
        assert DEFAULT_ROLE_PERMISSIONS[role][feature].value == level
        assert yaml_fp[feature] == level


@pytest.mark.parametrize('role', ROLES)
def test_the_concept_grants_mirror_business_glossary(role):
    glossary = _yaml_role(role)['feature_permissions']['business-glossary']
    assert EXPECTED_GRANTS[role]['semantic-models'] == glossary


def test_the_producer_gets_no_term_mapping():
    assert 'term-mapping' not in _yaml_role(PRODUCER)['feature_permissions']
    assert 'term-mapping' not in DEFAULT_ROLE_PERMISSIONS[PRODUCER]
    assert 'term-mapping' not in _migration().GRANTS[PRODUCER]


def test_the_migration_grants_are_the_seeded_levels():
    assert _migration().GRANTS == EXPECTED_GRANTS


@pytest.mark.parametrize('role', ROLES)
def test_the_yaml_snapshot_is_todays_yaml_without_the_grants(role):
    # The snapshot is settings.yaml as it was before #1957: today's yaml minus the grants.
    yaml_fp = dict(_yaml_role(role)['feature_permissions'])
    for feature in EXPECTED_GRANTS[role]:
        yaml_fp.pop(feature)
    assert _migration()._SEED_YAML[role] == yaml_fp


@pytest.mark.parametrize('role', ROLES)
def test_the_code_snapshot_is_the_code_default(role):
    code = {f: lvl.value for f, lvl in DEFAULT_ROLE_PERMISSIONS[role].items()}
    assert _migration()._SEED_CODE[role] == code


def test_the_migration_fallback_is_the_seeders_for_features_without_none():
    expected = {
        feature: _seeder_fallback(config.get('allowed_levels', []))
        for feature, config in get_feature_config().items()
        if FeatureAccessLevel.NONE not in config.get('allowed_levels', [])
    }

    assert _migration()._NO_NONE_FALLBACK == expected


def test_the_level_ranks_are_the_access_level_order():
    expected = {lvl.value: rank for lvl, rank in ACCESS_LEVEL_ORDER.items()}

    assert _migration()._LEVEL_RANK == expected


# --- Matching -----------------------------------------------------------------

@pytest.mark.parametrize('role', ROLES)
def test_a_yaml_seeded_row_matches_and_gets_the_grants(role):
    mig = _migration()
    row = _yaml_seeded_row(role)

    for feature in EXPECTED_GRANTS[role]:
        assert row[feature] == 'None'
    assert mig.matches_seeded_definition(role, row)
    assert mig.pending(role, row) == EXPECTED_GRANTS[role]
    assert mig.granted(role, row) == {**row, **EXPECTED_GRANTS[role]}


@pytest.mark.parametrize('role', ROLES)
def test_a_code_seeded_row_matches_and_has_the_grants_already(role):
    mig = _migration()
    row = _code_seeded_row(role)

    assert mig.matches_seeded_definition(role, row)
    assert mig.pending(role, row) == {}


def test_the_consumer_seeds_differ_only_in_semantic_models_for_todays_features():
    # So a code-seeded consumer row at semantic-models 'None' is the yaml-seeded row, and is granted.
    mig = _migration()
    code_row, yaml_row = _code_seeded_row(CONSUMER), _yaml_seeded_row(CONSUMER)

    assert {f for f in code_row if code_row[f] != yaml_row[f]} == {'semantic-models'}
    assert mig.matches_seeded_definition(CONSUMER, {**code_row, 'semantic-models': 'None'})


@pytest.mark.parametrize('role', (DGO, STEWARD, PRODUCER))
def test_a_code_seeded_row_with_the_grants_taken_away_is_an_admins_change(role):
    # Unlike the consumer's, these code and yaml seeds also differ in access-grants, so a
    # code-seeded row at 'None' for the concept features was set there by an admin.
    mig = _migration()
    row = _without_grants(_code_seeded_row(role), role)

    assert not mig.matches_seeded_definition(role, row)


@pytest.mark.parametrize('role', ROLES)
def test_a_row_seeded_before_the_implicit_features_lost_none_matches(role):
    # Before 4849ee91 settings.yaml didn't name these two and they allowed NONE
    mig = _migration()
    row = {**_yaml_seeded_row(role), 'process-workflows': 'None', 'access-grants': 'None'}

    assert mig.matches_seeded_definition(role, row)


@pytest.mark.parametrize('role', ROLES)
def test_none_is_not_taken_as_seeded_for_a_feature_the_seed_names_higher(role):
    # comments: the seed says Read/Write; 'None' there is an admin's change
    assert not _migration().matches_seeded_definition(role, {**_yaml_seeded_row(role), 'comments': 'None'})


@pytest.mark.parametrize('role', ROLES)
def test_an_empty_row_is_not_matched(role):
    assert not _migration().matches_seeded_definition(role, {})


@pytest.mark.parametrize('role', ROLES)
def test_features_a_row_lacks_are_not_compared(role):
    row = {k: v for k, v in _yaml_seeded_row(role).items() if k not in ('datasets', 'data-catalog')}

    assert _migration().matches_seeded_definition(role, row)


@pytest.mark.parametrize('role', ROLES)
@pytest.mark.parametrize('change', [
    {'data-products': 'None'},     # an admin took a permission away
    {'teams': 'Admin'},            # an admin raised one
])
def test_an_admin_changed_row_is_not_matched(role, change):
    assert not _migration().matches_seeded_definition(role, {**_yaml_seeded_row(role), **change})


def test_an_admin_set_consumer_semantic_models_is_not_matched():
    mig = _migration()

    assert not mig.matches_seeded_definition(CONSUMER, {**_yaml_seeded_row(CONSUMER), 'compliance': 'Read-only'})
    assert not mig.matches_seeded_definition(CONSUMER, {**_yaml_seeded_row(CONSUMER), 'semantic-models': 'Read/Write'})


def test_another_roles_seed_does_not_match():
    # A role's row is compared with its own definitions only
    mig = _migration()

    assert not mig.matches_seeded_definition(STEWARD, _yaml_seeded_row(PRODUCER))
    assert not mig.matches_seeded_definition(PRODUCER, _yaml_seeded_row(CONSUMER))


def test_unreadable_permissions_do_not_parse():
    mig = _migration()

    assert mig._parse('not json') is None
    assert mig._parse(json.dumps(['x'])) is None
    assert mig._parse(None) == {}


# --- upgrade() ----------------------------------------------------------------

def _run_upgrade(rows):
    """Run the migration's upgrade on an app_roles table holding ``rows``; return the stored rows."""
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, feature_permissions TEXT)"))
        for role_id, (name, fp) in rows.items():
            conn.execute(
                text("INSERT INTO app_roles VALUES (:id, :name, :fp)"),
                {'id': role_id, 'name': name, 'fp': fp if isinstance(fp, str) else json.dumps(fp)},
            )
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        stored = conn.execute(text("SELECT id, feature_permissions FROM app_roles")).fetchall()
    return {role_id: fp for role_id, fp in stored}


@pytest.mark.parametrize('role', ROLES)
def test_upgrade_grants_an_unchanged_row(role, caplog):
    seeded = _yaml_seeded_row(role)
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'r': (role, seeded)})

    assert json.loads(stored['r']) == {**seeded, **EXPECTED_GRANTS[role]}
    assert caplog.records == []


def test_upgrade_leaves_the_producers_term_mapping_at_none():
    stored = _run_upgrade({'p': (PRODUCER, _yaml_seeded_row(PRODUCER))})

    assert json.loads(stored['p'])['term-mapping'] == 'None'
    assert json.loads(stored['p'])['semantic-models'] == 'Read-only'


@pytest.mark.parametrize('role', ROLES)
def test_upgrade_skips_and_logs_a_changed_row(role, caplog):
    changed = {**_yaml_seeded_row(role), 'data-products': 'None'}
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'changed': (role, changed)})

    assert json.loads(stored['changed']) == changed
    [record] = caplog.records
    message = record.getMessage()
    assert message.startswith(f"{role} role changed differs from its seeded definition")
    assert 'Concept Browser to ' + EXPECTED_GRANTS[role]['semantic-models'] in message
    assert ('Term Mapping' in message) == ('term-mapping' in EXPECTED_GRANTS[role])


@pytest.mark.parametrize('role', ROLES)
def test_upgrade_skips_and_logs_empty_or_unreadable_rows(role, caplog):
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'broken': (role, 'not json'), 'empty': (role, '')})

    assert stored == {'broken': 'not json', 'empty': ''}
    messages = [r.getMessage() for r in caplog.records]
    for role_id in ('broken', 'empty'):
        assert any(m.startswith(f"{role} role {role_id}:") and 'empty or not readable' in m for m in messages)


@pytest.mark.parametrize('role', ROLES)
def test_upgrade_leaves_a_code_seeded_row_alone_without_logging(role, caplog):
    row = _code_seeded_row(role)
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'r': (role, row)})

    assert json.loads(stored['r']) == row
    assert caplog.records == []


@pytest.mark.parametrize('role', ROLES)
def test_upgrade_leaves_an_already_granted_row_alone_without_logging(role, caplog):
    # Granted by ac1 or by hand: nothing to add, even though the row isn't a seeded one any more
    row = {**_yaml_seeded_row(role), **EXPECTED_GRANTS[role], 'data-products': 'None'}
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'r': (role, row)})

    assert json.loads(stored['r']) == row
    assert caplog.records == []


def test_upgrade_leaves_a_higher_admin_grant_alone_without_logging(caplog):
    rows = {
        'c': (CONSUMER, {**_yaml_seeded_row(CONSUMER), 'semantic-models': 'Read/Write'}),
        's': (STEWARD, {**_yaml_seeded_row(STEWARD), 'semantic-models': 'Admin', 'term-mapping': 'Admin'}),
    }
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade(rows)

    assert {k: json.loads(v) for k, v in stored.items()} == {k: fp for k, (_, fp) in rows.items()}
    assert caplog.records == []


@pytest.mark.parametrize('role', (DGO, STEWARD))
def test_upgrade_skips_a_row_an_admin_granted_one_concept_feature_of_two(role, caplog):
    # semantic-models granted by hand, term-mapping still None: not a seeded row, so not completed
    row = {**_yaml_seeded_row(role), 'semantic-models': EXPECTED_GRANTS[role]['semantic-models']}
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'r': (role, row)})

    assert json.loads(stored['r']) == row
    [record] = caplog.records
    message = record.getMessage()
    assert 'differs from its seeded definition' in message
    assert 'Term Mapping to ' in message and 'Concept Browser' not in message


@pytest.mark.parametrize('role', ROLES)
@pytest.mark.parametrize('value', [['Read-only'], {'level': 'Read-only'}, 3, None, 'Bogus'])
def test_upgrade_skips_and_logs_a_malformed_concept_value_as_unrecognized(role, caplog, value):
    row = {**_yaml_seeded_row(role), 'semantic-models': value}
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'r': (role, row)})

    assert json.loads(stored['r']) == row
    [record] = caplog.records
    message = record.getMessage()
    assert message.startswith(f"{role} role r holds an unrecognized value for semantic-models")
    assert 'differs from its seeded definition' not in message


def test_unrecognized_lists_only_granted_features_with_a_non_level_value():
    mig = _migration()
    row = {**_yaml_seeded_row(STEWARD), 'semantic-models': 'Bogus', 'term-mapping': 'None', 'teams': 7}

    assert mig.unrecognized(STEWARD, row) == {'semantic-models': 'Bogus'}
    assert mig.unrecognized(PRODUCER, {k: v for k, v in _yaml_seeded_row(PRODUCER).items()
                                       if k != 'semantic-models'}) == {}


@pytest.mark.parametrize('role', ROLES)
@pytest.mark.parametrize('kept', [
    ('semantic-models',),                                    # only the concept feature
    ('semantic-models', 'comments', 'process-workflows'),    # a few, all agreeing with a seed
])
def test_a_partial_row_is_not_matched_and_is_skipped(role, kept, caplog):
    # The features it holds agree with the seed, but the seeder writes every known feature
    mig = _migration()
    row = {k: v for k, v in _yaml_seeded_row(role).items() if k in kept}

    assert not mig.matches_seeded_definition(role, row)
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'r': (role, row)})
    assert json.loads(stored['r']) == row
    assert 'differs from its seeded definition' in caplog.records[0].getMessage()


@pytest.mark.parametrize('role', ROLES)
@pytest.mark.parametrize('missing', ['data-domains', 'data-products', 'data-contracts', 'teams', 'projects'])
def test_a_row_without_a_core_feature_is_not_matched(role, missing):
    row = {k: v for k, v in _yaml_seeded_row(role).items() if k != missing}

    assert not _migration().matches_seeded_definition(role, row)


def test_the_core_features_are_known_features_in_every_seed():
    mig = _migration()
    known = get_feature_config()
    for feature in mig._CORE_FEATURES:
        assert feature in known
        for role in ROLES:
            assert feature in mig._SEED_CODE[role] and feature in mig._SEED_YAML[role]


def test_upgrade_handles_every_role_in_one_pass_and_leaves_others_alone(caplog):
    other = _yaml_seeded_row(CONSUMER)  # same levels, a role this migration doesn't touch
    rows = {role: (role, _yaml_seeded_row(role)) for role in ROLES}
    rows['security'] = ('Security Officer', other)
    rows['changed-steward'] = (STEWARD, {**_yaml_seeded_row(STEWARD), 'teams': 'Admin'})
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade(rows)

    for role in ROLES:
        assert json.loads(stored[role]) == {**rows[role][1], **EXPECTED_GRANTS[role]}
    assert json.loads(stored['security']) == other
    assert json.loads(stored['changed-steward']) == rows['changed-steward'][1]
    assert [r.getMessage().split(' differs ')[0] for r in caplog.records] == ['Data Steward role changed-steward']


def test_upgrade_without_the_roles_table_does_nothing():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        tables = conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")).fetchall()

    assert tables == []
