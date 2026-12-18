"""Upgraded installs give the seeded roles access-policies, as fresh ones do.

v1_access_policies grants the seeded level to a row of Data Steward (Read/Write), Data
Governance Officer and Security Officer (Admin) that still equals a seeded definition of
its role (the rule of ab3/ab4); a row an admin changed is left alone.
"""
import importlib.util
import json
import logging
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine, inspect as sa_inspect, text

from src.common.features import ACCESS_LEVEL_ORDER, FeatureAccessLevel, get_feature_config
from src.controller.settings_manager import DEFAULT_ROLE_PERMISSIONS

BACKEND = Path(__file__).resolve().parents[3]
_MIGRATION = BACKEND / 'alembic' / 'versions' / 'v1_access_policies.py'

ROLES = ('Data Steward', 'Data Governance Officer', 'Security Officer')

# Keys this test doesn't compare with the snapshots: access-policies is the grant, the others
# are owned by other 1.2 PRs (ODRL retires entitlements*, #1537 raises compliance, #1975 the
# concept features, ARF adds authority-resolution, #731 adds compliance-template-values), so
# the test holds whichever of them is merged.
_NOT_COMPARED = {
    'access-policies', 'entitlements', 'entitlements-sync', 'authority-resolution',
    'semantic-models', 'term-mapping', 'compliance', 'compliance-template-values',
}
# Per role: ab5_officer_projects_read gives the Security Officer projects and data-domains.
_NOT_COMPARED_FOR_ROLE = {'Security Officer': {'projects', 'data-domains'}}

# Features added after this migration: no row it reads was seeded with them, so the rows
# modelled here leave them out (#731's compliance-template-values allows no NONE, so the
# seeder would store it at Read-only, which the migration's snapshot doesn't know).
_ADDED_AFTER = {'compliance-template-values'}


def _migration():
    spec = importlib.util.spec_from_file_location(_MIGRATION.stem, _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _yaml_fp(role):
    roles = yaml.safe_load((BACKEND / 'src' / 'data' / 'settings.yaml').read_text())['roles']
    return next(r for r in roles if r['name'] == role)['feature_permissions']


def _code_fp(role):
    return {k: v.value for k, v in DEFAULT_ROLE_PERMISSIONS[role].items()}


def _without(fp, keys=_NOT_COMPARED):
    return {k: v for k, v in fp.items() if k not in keys}


# --- The grant is what a fresh install seeds ----------------------------------------------

@pytest.mark.parametrize('role', ROLES)
def test_the_grant_is_the_seeded_level_in_code_and_yaml(role):
    mig = _migration()
    assert mig._GRANT_LEVELS[role] == DEFAULT_ROLE_PERMISSIONS[role]['access-policies'].value
    assert _yaml_fp(role)['access-policies'] == mig._GRANT_LEVELS[role]


@pytest.mark.parametrize('role', ROLES)
def test_the_snapshots_are_todays_seed_without_access_policies(role):
    # Today's seed is development's plus access-policies (and other 1.2 PRs' keys)
    mig = _migration()
    keys = _NOT_COMPARED | _NOT_COMPARED_FOR_ROLE.get(role, set())
    assert _without(_code_fp(role), keys) == _without(mig._SEED_CODE[role], keys)
    assert _without(_yaml_fp(role), keys) == _without(mig._SEED_YAML[role], keys)
    assert 'access-policies' not in mig._SEED_CODE[role] and 'access-policies' not in mig._SEED_YAML[role]


# --- Which rows match a seeded definition ---------------------------------------------------

def _as_the_seeder_wrote(desired):
    """The row ensure_default_roles_exist stores for a role definition: every known feature,
    the desired level when it's allowed, else NONE, else the lowest allowed level."""
    row = {}
    for feature, config in get_feature_config().items():
        if feature in _ADDED_AFTER:
            continue
        allowed = config.get('allowed_levels', [])
        level = FeatureAccessLevel(desired.get(feature, FeatureAccessLevel.NONE.value))
        if level not in allowed:
            level = (FeatureAccessLevel.NONE if FeatureAccessLevel.NONE in allowed
                     else min(allowed, key=lambda lvl: ACCESS_LEVEL_ORDER.get(lvl, 0)))
        row[feature] = level.value
    return row


def _seeder_row(role, seed, concepts):
    mig = _migration()
    desired = dict(mig._SEED_CODE[role] if seed == 'code' else mig._SEED_YAML[role])
    if concepts:
        desired.update(mig._CONCEPT_GRANTS.get(role, {}))
    return _as_the_seeder_wrote(desired)


@pytest.mark.parametrize('role, seed, concepts', [
    ('Data Steward', 'code', True), ('Data Steward', 'yaml', True),
    ('Data Steward', 'yaml', False), ('Data Steward', 'code', False),
    ('Data Governance Officer', 'code', True), ('Data Governance Officer', 'yaml', True),
    ('Data Governance Officer', 'yaml', False), ('Data Governance Officer', 'code', False),
    ('Security Officer', 'code', False), ('Security Officer', 'yaml', False),
])
def test_a_row_as_the_seeder_wrote_it_matches(role, seed, concepts):
    # development's definitions, stored as the seeder stores them (access-policies, unknown
    # to development, comes out as 'None'), with or without the ac1/ac2 concept grants
    mig = _migration()
    row = _seeder_row(role, seed, concepts)
    assert row.get('access-policies', 'None') == 'None'
    assert mig.matches_seeded_definition(role, row)
    assert mig.granted(role, row)['access-policies'] == mig._GRANT_LEVELS[role]


@pytest.mark.parametrize('extra', [
    {'compliance': 'Read/Write'},                                       # ab3 (#1537)
    {'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'},    # ab4 (#1957)
    {'authority-resolution': 'Read/Write'},                             # ak4 (ARF)
    {'authority-resolution': 'None'},
    {'access-policies': 'None'},
    {'compliance': 'Read/Write', 'authority-resolution': 'Read/Write',
     'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'},
])
def test_keys_other_migrations_write_still_match_the_steward(extra):
    # A yaml-seeded row without concept grants, after other 1.2 migrations ran first
    mig = _migration()
    assert mig.matches_seeded_definition('Data Steward', {**mig._seeded_definitions('Data Steward')[2], **extra})


@pytest.mark.parametrize('role, extra', [
    ('Data Governance Officer', {'authority-resolution': 'Admin'}),    # ak4 (ARF)
    ('Data Governance Officer', {'authority-resolution': 'None'}),
    ('Security Officer', {'authority-resolution': 'Read-only'}),       # ak4 (ARF)
    ('Security Officer', {'authority-resolution': 'None'}),
])
def test_ak4_keys_match_at_the_level_ak4_gives_each_role(role, extra):
    mig = _migration()
    assert mig.matches_seeded_definition(role, {**mig._seeded_definitions(role)[2], **extra})


@pytest.mark.parametrize('role, change', [
    ('Data Steward', {'data-products': 'Read-only'}),      # a permission taken away
    ('Data Steward', {'security-features': 'Admin'}),      # a permission added
    ('Data Steward', {'compliance': 'Admin'}),             # not the level ab3 gives
    ('Data Steward', {'authority-resolution': 'Admin'}),   # not the level ak4 gives
    ('Data Governance Officer', {'data-products': 'Read/Write'}),
    ('Data Governance Officer', {'security-features': 'Read-only'}),
    ('Data Governance Officer', {'compliance': 'Read/Write'}),  # ab3 is the Steward's, not the DGO's
    ('Security Officer', {'security-features': 'Read-only'}),
    ('Security Officer', {'authority-resolution': 'Admin'}),   # ak4 gives Read-only, not Admin
    ('Security Officer', {'compliance': 'Admin'}),
])
def test_an_admin_changed_row_does_not_match(role, change):
    mig = _migration()
    assert not mig.matches_seeded_definition(role, {**mig._seeded_definitions(role)[0], **change})


def test_features_a_row_lacks_are_not_compared():
    mig = _migration()
    row = {k: v for k, v in mig._seeded_definitions('Data Steward')[0].items() if k != 'data-catalog'}
    assert mig.matches_seeded_definition('Data Steward', row)


# --- The upgrade on a database --------------------------------------------------------------

@pytest.fixture
def conn():
    engine = create_engine('sqlite://')
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, feature_permissions TEXT)"
        ))
        yield connection


def _add(conn, role_id, name, fp):
    raw = fp if isinstance(fp, str) else json.dumps(fp)
    conn.execute(text("INSERT INTO app_roles VALUES (:id, :name, :fp)"), {'id': role_id, 'name': name, 'fp': raw})


def _fp(conn, role_id):
    return json.loads(conn.execute(text("SELECT feature_permissions FROM app_roles WHERE id = :id"),
                                   {'id': role_id}).scalar())


def _code_seeded_row(role):
    # What development's seeder stored from the code default, with the concept grants
    return _seeder_row(role, 'code', True)


def test_a_seeded_steward_gets_access_policies_read_write(conn):
    mig = _migration()
    _add(conn, 'code', 'Data Steward', _code_seeded_row('Data Steward'))
    mig.grant_access_policies(conn)
    assert _fp(conn, 'code') == {**_code_seeded_row('Data Steward'), 'access-policies': 'Read/Write'}


def test_a_yaml_seeded_steward_after_ab3_and_ak4_gets_it_too(conn):
    mig = _migration()
    row = {**_seeder_row('Data Steward', 'yaml', False), 'compliance': 'Read/Write', 'authority-resolution': 'Read/Write'}
    _add(conn, 'yaml', 'Data Steward', row)
    mig.grant_access_policies(conn)
    assert _fp(conn, 'yaml') == {**row, 'access-policies': 'Read/Write'}


def test_an_untouched_schema_grants_all_three_seeded_roles(conn):
    mig = _migration()
    _add(conn, 'steward', 'Data Steward', _code_seeded_row('Data Steward'))
    _add(conn, 'dgo', 'Data Governance Officer', _code_seeded_row('Data Governance Officer'))
    _add(conn, 'so', 'Security Officer', _seeder_row('Security Officer', 'yaml', False))
    mig.grant_access_policies(conn)
    assert _fp(conn, 'steward')['access-policies'] == 'Read/Write'
    assert _fp(conn, 'dgo')['access-policies'] == 'Admin'
    assert _fp(conn, 'so')['access-policies'] == 'Admin'


def test_an_admin_edited_dgo_is_left_alone_and_logged(conn, caplog):
    mig = _migration()
    row = {**_code_seeded_row('Data Governance Officer'), 'data-products': 'Read/Write'}
    _add(conn, 'edited', 'Data Governance Officer', row)
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        mig.grant_access_policies(conn)
    assert _fp(conn, 'edited') == row
    assert 'Data Governance Officer role edited was changed by an admin' in caplog.text
    assert 'set Access Policies to Admin' in caplog.text


def test_an_admin_changed_steward_is_left_alone_and_logged(conn, caplog):
    mig = _migration()
    row = {**_code_seeded_row('Data Steward'), 'data-products': 'Read-only'}
    _add(conn, 'edited', 'Data Steward', row)
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        mig.grant_access_policies(conn)
    assert _fp(conn, 'edited') == row
    assert 'was changed by an admin' in caplog.text


@pytest.mark.parametrize('role, level', [
    ('Data Steward', 'Read/Write'), ('Data Steward', 'Admin'),
    ('Data Governance Officer', 'Admin'), ('Security Officer', 'Admin'),
])
def test_a_role_already_at_the_grant_or_above_is_unchanged(conn, role, level):
    mig = _migration()
    row = {**_code_seeded_row(role), 'access-policies': level}
    _add(conn, 'has', role, row)
    mig.grant_access_policies(conn)
    assert _fp(conn, 'has') == row


def test_other_roles_and_unreadable_rows_are_unchanged(conn):
    mig = _migration()
    _add(conn, 'consumer', 'Data Consumer', {'data-products': 'Read-only'})
    _add(conn, 'broken', 'Data Steward', 'not json')
    mig.grant_access_policies(conn)
    assert _fp(conn, 'consumer') == {'data-products': 'Read-only'}
    assert conn.execute(text("SELECT feature_permissions FROM app_roles WHERE id = 'broken'")).scalar() == 'not json'


def test_the_grant_stamps_updated_at():
    engine = create_engine('sqlite://')
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, feature_permissions TEXT, updated_at TIMESTAMP)"
        ))
        connection.execute(text("INSERT INTO app_roles VALUES ('s', 'Data Steward', :fp, '2000-01-01 00:00:00')"),
                           {'fp': json.dumps(_code_seeded_row('Data Steward'))})
        _migration().grant_access_policies(connection)
        stamped = connection.execute(text("SELECT updated_at FROM app_roles WHERE id = 's'")).scalar()
    assert not str(stamped).startswith('2000-')


def test_no_roles_table_is_a_no_op():
    engine = create_engine('sqlite://')
    with engine.begin() as connection:
        _migration().grant_access_policies(connection)
        assert not sa_inspect(connection).has_table('app_roles')
