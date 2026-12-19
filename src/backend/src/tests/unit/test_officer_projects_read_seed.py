"""The seeded Security Officer reads projects and data domains, on new installs and, safely, on existing ones.

The Security Officer has access-policies Admin; the access-policy form scopes a policy to a
project and data domains, so the role needs to read both (/api/projects/summary,
/api/data-domains). The seed (DEFAULT_ROLE_PERMISSIONS and data/settings.yaml) grants
projects and data-domains Read-only. The migration ab5_officer_projects_read grants the same
levels only to a Security Officer row that still equals a seeded definition.
"""
import importlib.util
import json
import logging
from pathlib import Path

import pytest
import yaml
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from src.common.features import ACCESS_LEVEL_ORDER, FeatureAccessLevel, get_feature_config
from src.controller.settings_manager import DEFAULT_ROLE_PERMISSIONS

BACKEND = Path(__file__).resolve().parents[3]
_VERSIONS = BACKEND / 'alembic' / 'versions'
_MIGRATION = _VERSIONS / 'ab5_officer_projects_read.py'
_V1 = _VERSIONS / 'v1_access_policies.py'

ROLE = 'Security Officer'
EXPECTED_GRANTS = {'projects': 'Read-only', 'data-domains': 'Read-only'}

# Seed keys other 1.2 PRs own: ODRL (access-policies; entitlements* retired) and ARF
# (authority-resolution). The snapshot tests leave them out, so they hold whichever of
# those PRs is merged.
_OTHER_PRS_KEYS = {'access-policies', 'entitlements', 'entitlements-sync', 'authority-resolution',
                   'compliance-template-values'}
# Features #731 adds after this revision (its o5 grants compliance-template-values, so it's
# also an other PR's seed key above). A row stored before ab5 runs never holds them: the
# seeder runs after the migrations.
_LATER_FEATURES = {'compliance-template-values', 'settings-compliance-templates'}
_LOG = 'alembic.runtime.migration'


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _migration():
    return _load(_MIGRATION)


def _own_keys(fp):
    return {k: v for k, v in fp.items() if k not in _OTHER_PRS_KEYS}


def _yaml_role(name=ROLE):
    roles = yaml.safe_load((BACKEND / 'src' / 'data' / 'settings.yaml').read_text())['roles']
    return next(r for r in roles if r['name'] == name)


def _seeder_fallback(allowed_levels):
    """The level ensure_default_roles_exist stores for a feature the seed doesn't name."""
    if FeatureAccessLevel.NONE in allowed_levels:
        return FeatureAccessLevel.NONE.value
    return min(allowed_levels, key=lambda lvl: ACCESS_LEVEL_ORDER.get(lvl, 0)).value


def _seeded_row(seed):
    """What the seeder stores for ``seed``: every known feature, unnamed ones at the
    seeder's fallback, derived from features.py (not from the migration's own table)."""
    return {
        feature: seed.get(feature, _seeder_fallback(config.get('allowed_levels', [])))
        for feature, config in get_feature_config().items() if feature not in _LATER_FEATURES
    }


def _yaml_seeded_row():
    """What the seeder stored for the Security Officer from settings.yaml before this change."""
    return _seeded_row(_migration()._SEED_YAML)


def _code_seeded_row():
    return _seeded_row(_migration()._SEED_CODE)


# --- The seed ---------------------------------------------------------------

def test_new_installs_seed_the_grants_in_code_and_yaml():
    code = {k: v.value for k, v in DEFAULT_ROLE_PERMISSIONS[ROLE].items()}
    yml = _yaml_role()['feature_permissions']
    for feature, level in EXPECTED_GRANTS.items():
        assert code[feature] == level
        assert yml[feature] == level


def test_the_migration_grants_are_the_seeded_levels():
    assert _migration().GRANTS == EXPECTED_GRANTS


def test_the_grants_are_allowed_levels():
    config = get_feature_config()
    for feature, level in EXPECTED_GRANTS.items():
        assert FeatureAccessLevel(level) in config[feature]['allowed_levels']


def test_the_yaml_snapshot_is_todays_yaml_without_the_grants():
    yml = _yaml_role()['feature_permissions']
    today = {k: v for k, v in yml.items() if k not in EXPECTED_GRANTS}
    assert _own_keys(today) == _own_keys(_migration()._SEED_YAML)


def test_the_code_snapshot_is_the_code_default_without_the_grants():
    code = {k: v.value for k, v in DEFAULT_ROLE_PERMISSIONS[ROLE].items() if k not in EXPECTED_GRANTS}
    assert _own_keys(code) == _own_keys(_migration()._SEED_CODE)


def test_the_snapshots_do_not_hold_the_grants():
    mig = _migration()
    for feature in EXPECTED_GRANTS:
        assert feature not in mig._SEED_CODE and feature not in mig._SEED_YAML


def test_the_migration_fallback_is_the_seeders_for_features_without_none():
    config = get_feature_config()
    for feature, level in _migration()._NO_NONE_FALLBACK.items():
        assert _seeder_fallback(config[feature]['allowed_levels']) == level


def test_the_level_ranks_are_the_access_level_order():
    ranks = _migration()._LEVEL_RANK
    assert set(ranks) == {lvl.value for lvl in FeatureAccessLevel}
    for lvl in FeatureAccessLevel:
        assert ranks[lvl.value] == ACCESS_LEVEL_ORDER[lvl]


def test_the_core_features_are_known_features():
    config = get_feature_config()
    for feature in _migration()._CORE_FEATURES:
        assert feature in config


def test_the_revision_id_fits_alembic_version():
    assert len(_migration().revision) <= 32


# --- Which rows match a seeded definition -----------------------------------

@pytest.mark.parametrize('seeded', [_yaml_seeded_row, _code_seeded_row], ids=['yaml', 'code'])
def test_a_seeded_row_matches_and_gets_the_grants(seeded):
    mig = _migration()
    row = seeded()
    assert row['projects'] == 'None' and row['data-domains'] == 'None'
    assert mig.matches_seeded_definition(row)
    assert mig.pending(row) == EXPECTED_GRANTS
    assert mig.granted(row) == {**row, **EXPECTED_GRANTS}


def test_a_row_seeded_before_the_implicit_features_lost_none_matches():
    mig = _migration()
    row = {**_yaml_seeded_row(), 'process-workflows': 'None', 'access-grants': 'None'}
    assert mig.matches_seeded_definition(row)


def test_none_is_not_taken_as_seeded_for_another_feature_the_seed_names():
    assert not _migration().matches_seeded_definition({**_yaml_seeded_row(), 'compliance': 'None'})


def test_an_empty_row_is_not_matched():
    assert not _migration().matches_seeded_definition({})


@pytest.mark.parametrize('missing', ['data-domains', 'data-products', 'data-contracts', 'teams', 'projects'])
def test_a_row_without_a_core_feature_is_not_matched(missing):
    row = _yaml_seeded_row()
    del row[missing]
    assert not _migration().matches_seeded_definition(row)


def test_features_a_row_lacks_are_not_compared():
    row = _yaml_seeded_row()
    for feature in ('master-data', 'term-mapping', 'datasets'):
        row.pop(feature, None)
    assert _migration().matches_seeded_definition(row)


@pytest.mark.parametrize('change', [
    {'compliance': 'Admin'},
    {'data-products': 'Read-only'},
    {'security-features': 'Read-only'},
    {'teams': 'Read-only'},
    {'projects': 'Read/Write'},
])
def test_an_admin_changed_row_is_not_matched(change):
    assert not _migration().matches_seeded_definition({**_yaml_seeded_row(), **change})


def test_another_roles_seed_does_not_match():
    consumer = _yaml_role('Data Consumer')['feature_permissions']
    assert not _migration().matches_seeded_definition(_seeded_row(consumer))


@pytest.mark.parametrize('added', [
    {'access-policies': 'Admin'},           # v1_access_policies
    {'access-policies': 'None'},
    {'authority-resolution': 'Read-only'},  # ARF's ak4
    {'authority-resolution': 'None'},
    {'access-policies': 'Admin', 'authority-resolution': 'Read-only'},
])
def test_keys_other_migrations_add_still_match(added):
    assert _migration().matches_seeded_definition({**_yaml_seeded_row(), **added})


def test_a_row_without_the_retired_entitlements_still_matches():
    # ODRL retires entitlements and entitlements-sync and drops them from stored rows
    row = {**_yaml_seeded_row(), 'access-policies': 'Admin'}
    row.pop('entitlements', None)
    row.pop('entitlements-sync', None)
    assert _migration().matches_seeded_definition(row)


def test_entitlements_an_admin_lowered_is_an_admins_change():
    assert not _migration().matches_seeded_definition({**_yaml_seeded_row(), 'entitlements': 'Read-only'})


@pytest.mark.parametrize('change', [{'authority-resolution': 'Admin'}, {'access-policies': 'Read-only'}])
def test_a_key_owned_elsewhere_at_another_level_is_an_admins_change(change):
    assert not _migration().matches_seeded_definition({**_yaml_seeded_row(), **change})


def test_a_legacy_security_feature_id_is_compared_under_its_current_name():
    row = _yaml_seeded_row()
    row['security'] = row.pop('security-features')
    assert _migration().matches_seeded_definition(row)


@pytest.mark.parametrize('legacy, current, matches', [
    ('Admin', 'Admin', True), ('Read-only', 'Admin', False), ('Admin', 'Read-only', False),
])
def test_a_row_with_both_security_ids_matches_only_when_they_agree(legacy, current, matches):
    row = {**_yaml_seeded_row(), 'security': legacy, 'security-features': current}
    assert _migration().matches_seeded_definition(row) is matches


def test_unreadable_permissions_do_not_parse():
    mig = _migration()
    assert mig._parse('not json') is None
    assert mig._parse(json.dumps(['x'])) is None
    assert mig._parse(None) == {}


def test_unrecognized_lists_only_granted_features_with_a_non_level_value():
    mig = _migration()
    row = {**_yaml_seeded_row(), 'projects': ['Read-only'], 'compliance': 'Bogus'}
    assert mig.unrecognized(row) == {'projects': ['Read-only']}


# --- upgrade() ----------------------------------------------------------------

def _run(rows, *steps):
    """Run ``steps`` (migration modules' upgrade) on an app_roles table holding ``rows``."""
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, feature_permissions TEXT)"))
        for role_id, (name, fp) in rows.items():
            conn.execute(
                text("INSERT INTO app_roles VALUES (:id, :name, :fp)"),
                {'id': role_id, 'name': name, 'fp': fp if isinstance(fp, str) else json.dumps(fp)},
            )
        with Operations.context(MigrationContext.configure(conn)):
            for step in steps or (_migration().upgrade,):
                step(conn)
        stored = conn.execute(text("SELECT id, feature_permissions FROM app_roles")).fetchall()
    return {role_id: fp for role_id, fp in stored}


def _ab5(conn):
    _migration().upgrade()


def _v1_grant(conn):
    # v1's backfill only (its table DDL needs Postgres-era tables this test doesn't make)
    _load(_V1).grant_access_policies(conn)


@pytest.mark.parametrize('seeded', [_yaml_seeded_row, _code_seeded_row], ids=['yaml', 'code'])
def test_upgrade_grants_an_unchanged_row(seeded, caplog):
    row = seeded()
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run({'so': (ROLE, row)}, _ab5)
    assert json.loads(stored['so']) == {**row, **EXPECTED_GRANTS}
    assert caplog.records == []


def test_upgrade_after_v1_grants_access_policies_and_the_pickers(caplog):
    # An install upgraded from 1.1: v1 runs first (it's earlier in the chain), then ab5
    row = _yaml_seeded_row()
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = json.loads(_run({'so': (ROLE, row)}, _v1_grant, _ab5)['so'])
    assert stored == {**row, 'access-policies': 'Admin', **EXPECTED_GRANTS}
    assert caplog.records == []


def test_upgrade_skips_and_logs_a_changed_row(caplog):
    row = {**_yaml_seeded_row(), 'compliance': 'Admin'}
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run({'so': (ROLE, row)}, _ab5)
    assert json.loads(stored['so']) == row
    assert len(caplog.records) == 1
    msg = caplog.records[0].getMessage()
    assert 'differs from its seeded definition' in msg
    assert 'Projects to Read-only and Data Domains to Read-only' in msg


@pytest.mark.parametrize('raw', ['{}', 'not json', '[1]', ''])
def test_upgrade_skips_and_logs_empty_or_unreadable_rows(raw, caplog):
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run({'so': (ROLE, raw)}, _ab5)
    assert stored['so'] == raw
    assert len(caplog.records) == 1
    assert 'empty or not readable' in caplog.records[0].getMessage()


def test_upgrade_leaves_an_already_granted_row_alone_without_logging(caplog):
    row = {**_yaml_seeded_row(), **EXPECTED_GRANTS}
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run({'so': (ROLE, row)}, _ab5)
    assert json.loads(stored['so']) == row
    assert caplog.records == []


def test_upgrade_leaves_a_higher_admin_grant_alone_without_logging(caplog):
    # An admin already gave projects Read/Write and data-domains Read-only: nothing pending
    row = {**_yaml_seeded_row(), 'projects': 'Read/Write', 'data-domains': 'Read-only'}
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run({'so': (ROLE, row)}, _ab5)
    assert json.loads(stored['so']) == row
    assert caplog.records == []


def test_upgrade_skips_a_row_an_admin_granted_one_of_the_two(caplog):
    # projects granted by hand, data-domains still None: the row isn't a seeded one
    row = {**_yaml_seeded_row(), 'projects': 'Read/Write'}
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run({'so': (ROLE, row)}, _ab5)
    assert json.loads(stored['so']) == row
    assert len(caplog.records) == 1
    assert 'Data Domains to Read-only' in caplog.records[0].getMessage()


@pytest.mark.parametrize('value', [['Read-only'], {'level': 'Read-only'}, 3, None, 'Bogus'])
def test_upgrade_skips_and_logs_a_malformed_value_as_unrecognized(value, caplog):
    row = {**_yaml_seeded_row(), 'data-domains': value}
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run({'so': (ROLE, row)}, _ab5)
    assert json.loads(stored['so']) == row
    assert len(caplog.records) == 1
    assert 'unrecognized value for data-domains' in caplog.records[0].getMessage()


def test_upgrade_leaves_other_roles_alone(caplog):
    consumer = _seeded_row(_yaml_role('Data Consumer')['feature_permissions'])
    steward = _seeded_row({**_yaml_role('Data Steward')['feature_permissions'], 'projects': 'None'})
    rows = {'so': (ROLE, _yaml_seeded_row()), 'c': ('Data Consumer', consumer), 's': ('Data Steward', steward)}
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run(rows, _ab5)
    assert json.loads(stored['so'])['projects'] == 'Read-only'
    assert json.loads(stored['c']) == consumer
    assert json.loads(stored['s']) == steward
    assert caplog.records == []


def test_upgrade_handles_more_than_one_security_officer_row(caplog):
    rows = {'a': (ROLE, _yaml_seeded_row()), 'b': (ROLE, {**_yaml_seeded_row(), 'compliance': 'Admin'})}
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run(rows, _ab5)
    assert json.loads(stored['a'])['data-domains'] == 'Read-only'
    assert json.loads(stored['b'])['data-domains'] == 'None'
    assert len(caplog.records) == 1


def test_upgrade_is_idempotent(caplog):
    with caplog.at_level(logging.WARNING, logger=_LOG):
        stored = _run({'so': (ROLE, _yaml_seeded_row())}, _ab5, _ab5)
    assert json.loads(stored['so']) == {**_yaml_seeded_row(), **EXPECTED_GRANTS}
    assert caplog.records == []


def test_upgrade_without_the_roles_table_does_nothing():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        assert inspect(conn).get_table_names() == []


def test_upgrade_stamps_updated_at_on_a_granted_row_only():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, "
                          "feature_permissions TEXT, updated_at TEXT)"))
        for role_id, fp in (('a', _yaml_seeded_row()), ('b', {**_yaml_seeded_row(), 'compliance': 'Admin'})):
            conn.execute(text("INSERT INTO app_roles VALUES (:id, :name, :fp, 'old')"),
                         {'id': role_id, 'name': ROLE, 'fp': json.dumps(fp)})
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        stamped = dict(conn.execute(text("SELECT id, updated_at FROM app_roles")).fetchall())
    assert stamped['a'] != 'old'
    assert stamped['b'] == 'old'


def test_v1_always_runs_before_this_revision():
    # v1's matcher doesn't know ab5's grants; that's fine only because v1 is an ancestor
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    cfg = Config()
    cfg.set_main_option('script_location', str(BACKEND / 'alembic'))
    script = ScriptDirectory.from_config(cfg)
    ancestors = {rev.revision for rev in script.iterate_revisions(_migration().revision, 'base')}
    assert 'v1_access_policies' in ancestors


def test_downgrade_is_a_no_op():
    _migration().downgrade()
