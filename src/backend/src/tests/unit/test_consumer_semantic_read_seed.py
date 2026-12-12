"""Data Consumer gets semantic-models Read-only for new installs and, safely, for existing ones (#1957).

The seed (DEFAULT_ROLE_PERMISSIONS and data/settings.yaml) must agree. The migration
ab4_consumer_semantic_read grants the same level only to a Data Consumer row that
still equals a seeded definition.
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


def _migration():
    spec = importlib.util.spec_from_file_location('ab4_consumer_semantic_read', _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _yaml_consumer():
    roles = yaml.safe_load((BACKEND / 'src' / 'data' / 'settings.yaml').read_text())['roles']
    return next(r for r in roles if r['name'] == 'Data Consumer')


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


def _yaml_seeded_row():
    """What the seeder stored from settings.yaml before #1957."""
    return _seeded_row(_migration()._SEED_YAML)


def test_new_installs_seed_semantic_models_read_only_in_code_and_yaml():
    assert DEFAULT_ROLE_PERMISSIONS['Data Consumer']['semantic-models'] == FeatureAccessLevel.READ_ONLY
    assert _yaml_consumer()['feature_permissions']['semantic-models'] == 'Read-only'


def test_the_migration_grant_is_the_seeded_level():
    mig = _migration()
    assert mig.GRANT_LEVEL == FeatureAccessLevel.READ_ONLY.value == 'Read-only'


def test_a_yaml_seeded_row_matches_and_gets_the_grant():
    mig = _migration()
    row = _yaml_seeded_row()

    assert row['semantic-models'] == 'None'
    assert mig.matches_seeded_definition(row)
    assert mig.granted(row) == {**row, 'semantic-models': 'Read-only'}


def test_the_migration_fallback_is_the_seeders_for_features_without_none():
    expected = {
        feature: _seeder_fallback(config.get('allowed_levels', []))
        for feature, config in get_feature_config().items()
        if FeatureAccessLevel.NONE not in config.get('allowed_levels', [])
    }

    assert _migration()._NO_NONE_FALLBACK == expected


def test_a_code_seeded_row_matches_and_reads_concepts_already():
    mig = _migration()
    row = _seeded_row(mig._SEED_CODE)

    assert row['semantic-models'] == 'Read-only'
    assert mig.matches_seeded_definition(row)


def test_upgrade_leaves_a_code_seeded_row_alone_without_logging(caplog):
    row = _seeded_row(_migration()._SEED_CODE)
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'c': ('Data Consumer', row)})

    assert json.loads(stored['c']) == row
    assert caplog.records == []


def test_the_seeds_differ_only_in_semantic_models_for_todays_features():
    # So a code-seeded row at semantic-models 'None' is the yaml-seeded row, and is granted.
    mig = _migration()
    code_row, yaml_row = _seeded_row(mig._SEED_CODE), _yaml_seeded_row()

    assert {f for f in code_row if code_row[f] != yaml_row[f]} == {'semantic-models'}
    assert mig.matches_seeded_definition({**code_row, 'semantic-models': 'None'})


@pytest.mark.parametrize('value', [['Read-only'], {'level': 'Read-only'}, 3])
def test_upgrade_skips_and_logs_a_malformed_semantic_models_value(caplog, value):
    row = {**_yaml_seeded_row(), 'semantic-models': value}
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'c': ('Data Consumer', row)})

    assert json.loads(stored['c']) == row
    assert any('was changed by an admin' in r.getMessage() for r in caplog.records)


def test_a_row_seeded_before_the_implicit_features_lost_none_matches():
    # Before 4849ee91 settings.yaml didn't name these two and they allowed NONE
    mig = _migration()
    row = {**_yaml_seeded_row(), 'process-workflows': 'None', 'access-grants': 'None'}

    assert mig.matches_seeded_definition(row)


def test_none_is_not_taken_as_seeded_for_a_feature_the_seed_names_higher():
    # comments: the seed says Read/Write; 'None' there is an admin's change
    mig = _migration()

    assert not mig.matches_seeded_definition({**_yaml_seeded_row(), 'comments': 'None'})


def test_an_empty_row_is_not_matched():
    assert not _migration().matches_seeded_definition({})


def test_features_a_row_lacks_are_not_compared():
    mig = _migration()
    row = {k: v for k, v in _yaml_seeded_row().items() if k not in ('datasets', 'data-catalog')}

    assert mig.matches_seeded_definition(row)


@pytest.mark.parametrize('change', [
    {'data-products': 'None'},          # an admin took a permission away
    {'compliance': 'Read-only'},        # an admin added one
    {'semantic-models': 'Read/Write'},  # an admin set the feature itself
])
def test_an_admin_changed_consumer_row_is_not_matched(change):
    mig = _migration()

    assert not mig.matches_seeded_definition({**_yaml_seeded_row(), **change})


def test_unreadable_permissions_do_not_parse():
    mig = _migration()

    assert mig._parse('not json') is None
    assert mig._parse(json.dumps(['x'])) is None
    assert mig._parse(None) == {}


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


def test_upgrade_grants_an_unchanged_row_and_skips_and_logs_a_changed_one(caplog):
    seeded = _yaml_seeded_row()
    changed = {**seeded, 'data-products': 'None'}
    steward = {**seeded}  # same levels, other role: not touched
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({
            'seeded': ('Data Consumer', seeded),
            'changed': ('Data Consumer', changed),
            'broken': ('Data Consumer', 'not json'),
            'empty': ('Data Consumer', ''),
            'steward': ('Data Steward', steward),
        })

    assert json.loads(stored['seeded']) == {**seeded, 'semantic-models': 'Read-only'}
    assert json.loads(stored['changed']) == changed
    assert stored['broken'] == 'not json'
    assert stored['empty'] == ''
    assert json.loads(stored['steward']) == steward
    messages = [r.getMessage() for r in caplog.records]
    assert any('changed' in m and 'was changed by an admin' in m for m in messages)
    for role_id in ('broken', 'empty'):
        assert any(role_id in m and 'empty or not readable' in m for m in messages)


def test_upgrade_leaves_an_already_granted_row_alone_without_logging(caplog):
    row = {**_yaml_seeded_row(), 'semantic-models': 'Read-only'}
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'c': ('Data Consumer', row)})

    assert json.loads(stored['c']) == row
    assert caplog.records == []


def test_the_levels_that_read_already_are_those_at_or_above_read_only():
    mig = _migration()
    expected = {lvl.value for lvl, rank in ACCESS_LEVEL_ORDER.items()
                if rank >= ACCESS_LEVEL_ORDER[FeatureAccessLevel.READ_ONLY]}

    assert mig._READS_ALREADY == expected


def test_upgrade_leaves_a_higher_admin_grant_alone_without_logging(caplog):
    row = {**_yaml_seeded_row(), 'semantic-models': 'Read/Write'}
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'c': ('Data Consumer', row)})

    assert json.loads(stored['c']) == row
    assert caplog.records == []


def test_upgrade_without_the_roles_table_does_nothing():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        tables = conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")).fetchall()

    assert tables == []
