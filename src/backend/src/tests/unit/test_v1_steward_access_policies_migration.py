"""Upgraded installs give the seeded Data Steward access-policies Read/Write, as fresh ones do.

v1_access_policies grants the seeded level to a Data Steward row that still equals a
seeded definition (the rule of ab3/ab4); a row an admin changed is left alone.
"""
import importlib.util
import json
import logging
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine, text

from src.common.features import FeatureAccessLevel
from src.controller.settings_manager import DEFAULT_ROLE_PERMISSIONS

BACKEND = Path(__file__).resolve().parents[3]
_MIGRATION = BACKEND / 'alembic' / 'versions' / 'v1_access_policies.py'

# Steward keys this test doesn't compare with the snapshots: access-policies is the grant,
# the others are owned by other 1.2 PRs (ODRL retires entitlements*, #1537 raises compliance,
# #1975 the concept features, ARF adds authority-resolution), so the test holds whichever
# of them is merged.
_NOT_COMPARED = {
    'access-policies', 'entitlements', 'entitlements-sync', 'authority-resolution',
    'semantic-models', 'term-mapping', 'compliance',
}


def _migration():
    spec = importlib.util.spec_from_file_location(_MIGRATION.stem, _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _yaml_steward_fp():
    roles = yaml.safe_load((BACKEND / 'src' / 'data' / 'settings.yaml').read_text())['roles']
    return next(r for r in roles if r['name'] == 'Data Steward')['feature_permissions']


def _code_steward_fp():
    return {k: v.value for k, v in DEFAULT_ROLE_PERMISSIONS['Data Steward'].items()}


def _without(fp, keys=_NOT_COMPARED):
    return {k: v for k, v in fp.items() if k not in keys}


# --- The grant is what a fresh install seeds ----------------------------------------------

def test_the_grant_is_the_seeded_steward_level_in_code_and_yaml():
    mig = _migration()
    assert mig.GRANT_LEVEL == FeatureAccessLevel.READ_WRITE.value
    assert DEFAULT_ROLE_PERMISSIONS['Data Steward']['access-policies'] == FeatureAccessLevel.READ_WRITE
    assert _yaml_steward_fp()['access-policies'] == mig.GRANT_LEVEL


def test_the_snapshots_are_todays_seed_without_access_policies():
    # Today's seed is development's plus access-policies (and other 1.2 PRs' keys)
    mig = _migration()
    assert _without(_code_steward_fp()) == _without(mig._SEED_CODE)
    assert _without(_yaml_steward_fp()) == _without(mig._SEED_YAML)
    assert 'access-policies' not in mig._SEED_CODE and 'access-policies' not in mig._SEED_YAML


# --- Which rows match a seeded definition ---------------------------------------------------

@pytest.mark.parametrize('index', [0, 1, 2])
def test_each_seeded_definition_matches(index):
    mig = _migration()
    assert mig.steward_matches_seeded_definition(dict(mig.STEWARD_SEEDED_DEFINITIONS[index]))


@pytest.mark.parametrize('extra', [
    {'compliance': 'Read/Write'},                                       # ab3 (#1537)
    {'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'},    # ab4 (#1957)
    {'authority-resolution': 'Read/Write'},                             # ak4 (ARF)
    {'authority-resolution': 'None'},
    {'access-policies': 'None'},
    {'compliance': 'Read/Write', 'authority-resolution': 'Read/Write',
     'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'},
])
def test_keys_other_migrations_write_still_match(extra):
    # A yaml-seeded row without concept grants, after other 1.2 migrations ran first
    mig = _migration()
    assert mig.steward_matches_seeded_definition({**mig.STEWARD_SEEDED_DEFINITIONS[2], **extra})


@pytest.mark.parametrize('change', [
    {'data-products': 'Read-only'},      # a permission taken away
    {'security-features': 'Admin'},      # a permission added
    {'compliance': 'Admin'},             # not the level ab3 gives
    {'authority-resolution': 'Admin'},   # not the level ak4 gives
])
def test_an_admin_changed_row_does_not_match(change):
    mig = _migration()
    assert not mig.steward_matches_seeded_definition({**mig.STEWARD_SEEDED_DEFINITIONS[0], **change})


def test_features_a_row_lacks_are_not_compared():
    mig = _migration()
    row = {k: v for k, v in mig.STEWARD_SEEDED_DEFINITIONS[0].items() if k != 'data-catalog'}
    assert mig.steward_matches_seeded_definition(row)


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


def _code_seeded_row():
    # What development's seeder stored from the code default: access-grants at its lowest level
    return {**_migration()._SEED_CODE, 'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write',
            'access-grants': 'Read-only'}


def test_a_seeded_steward_gets_access_policies_read_write(conn):
    mig = _migration()
    _add(conn, 'code', 'Data Steward', _code_seeded_row())
    mig.grant_steward_access_policies(conn)
    assert _fp(conn, 'code') == {**_code_seeded_row(), 'access-policies': 'Read/Write'}


def test_a_yaml_seeded_steward_after_ab3_and_ak4_gets_it_too(conn):
    mig = _migration()
    row = {**mig._SEED_YAML, 'compliance': 'Read/Write', 'authority-resolution': 'Read/Write'}
    _add(conn, 'yaml', 'Data Steward', row)
    mig.grant_steward_access_policies(conn)
    assert _fp(conn, 'yaml') == {**row, 'access-policies': 'Read/Write'}


def test_an_admin_changed_steward_is_left_alone_and_logged(conn, caplog):
    mig = _migration()
    row = {**_code_seeded_row(), 'data-products': 'Read-only'}
    _add(conn, 'edited', 'Data Steward', row)
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        mig.grant_steward_access_policies(conn)
    assert _fp(conn, 'edited') == row
    assert 'was changed by an admin' in caplog.text


@pytest.mark.parametrize('level', ['Read/Write', 'Admin'])
def test_a_steward_already_at_the_grant_or_above_is_unchanged(conn, level):
    mig = _migration()
    row = {**_code_seeded_row(), 'access-policies': level}
    _add(conn, 'has', 'Data Steward', row)
    mig.grant_steward_access_policies(conn)
    assert _fp(conn, 'has') == row


def test_other_roles_and_unreadable_rows_are_unchanged(conn):
    mig = _migration()
    _add(conn, 'consumer', 'Data Consumer', {'data-products': 'Read-only'})
    _add(conn, 'broken', 'Data Steward', 'not json')
    mig.grant_steward_access_policies(conn)
    assert _fp(conn, 'consumer') == {'data-products': 'Read-only'}
    assert conn.execute(text("SELECT feature_permissions FROM app_roles WHERE id = 'broken'")).scalar() == 'not json'


def test_no_roles_table_is_a_no_op():
    engine = create_engine('sqlite://')
    with engine.begin() as connection:
        _migration().grant_steward_access_policies(connection)
