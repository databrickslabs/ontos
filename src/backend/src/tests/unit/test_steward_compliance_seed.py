"""Data Steward gets compliance Read/Write for new installs and, safely, for existing ones (#1537).

The seed (DEFAULT_ROLE_PERMISSIONS and data/settings.yaml) must agree. The migration
ab3_steward_compliance_rw grants the same level only to a Data Steward row that still
equals a seeded definition.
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

from src.common.features import FeatureAccessLevel
from src.controller.settings_manager import DEFAULT_ROLE_PERMISSIONS

BACKEND = Path(__file__).resolve().parents[3]
_VERSIONS = BACKEND / 'alembic' / 'versions'
_MIGRATION = _VERSIONS / 'ab3_steward_compliance_rw.py'
# ARF's migration that adds authority-resolution to the default roles. Used when it's in
# the tree; otherwise _ak4_stand_in does the same to the Data Steward row.
_AK4 = _VERSIONS / 'ak4_authority_resolution_grants.py'

# Data Steward seed keys other 1.2 PRs own: ODRL (access-policies; entitlements* retired),
# ARF (authority-resolution), #1975 (the concept features in settings.yaml) and #731
# (compliance-template-values). The tests built from today's seed leave them out and compare
# only what #1537 owns, so they hold whichever of those PRs is merged.
_OTHER_PRS_KEYS = {
    'access-policies', 'entitlements', 'entitlements-sync', 'authority-resolution',
    'semantic-models', 'term-mapping', 'compliance-template-values',
}


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _migration():
    return _load(_MIGRATION)


def _own_keys(fp):
    return {k: v for k, v in fp.items() if k not in _OTHER_PRS_KEYS}


def _yaml_steward():
    roles = yaml.safe_load((BACKEND / 'src' / 'data' / 'settings.yaml').read_text())['roles']
    return next(r for r in roles if r['name'] == 'Data Steward')


def _yaml_steward_fp():
    return _own_keys(_yaml_steward()['feature_permissions'])


def _code_steward_fp():
    return _own_keys({k: v.value for k, v in DEFAULT_ROLE_PERMISSIONS['Data Steward'].items()})


def test_new_installs_seed_compliance_read_write_in_code_and_yaml():
    assert DEFAULT_ROLE_PERMISSIONS['Data Steward']['compliance'] == FeatureAccessLevel.READ_WRITE
    assert _yaml_steward()['feature_permissions']['compliance'] == 'Read/Write'


def test_the_migration_grant_is_the_seeded_level():
    mig = _migration()
    assert mig.GRANT_LEVEL == FeatureAccessLevel.READ_WRITE.value == 'Read/Write'


def test_a_code_seeded_row_matches_including_the_no_none_fallback():
    # What ensure_default_roles_exist stored before #1537: every feature the code
    # definition names, and access-grants (no NONE allowed) at its lowest level
    mig = _migration()
    code_row = {**_code_steward_fp(), 'compliance': 'Read-only', 'access-grants': 'Read-only'}

    assert mig.matches_seeded_definition(code_row)
    assert mig.granted(code_row)['compliance'] == 'Read/Write'


def test_a_row_equal_to_either_seed_matches_and_gets_the_grant():
    # The rows as installs seeded them before #1537: compliance Read-only
    mig = _migration()
    code_row = {**_code_steward_fp(), 'compliance': 'Read-only', 'access-grants': 'Read-only',
                'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'}
    yaml_row = {**_yaml_steward_fp(), 'compliance': 'Read-only',
                'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'}

    for row in (code_row, yaml_row):
        assert mig.matches_seeded_definition(row)
        assert mig.granted(row)['compliance'] == 'Read/Write'


def test_a_yaml_seeded_row_without_concept_grants_matches():
    mig = _migration()
    row = {**_yaml_steward_fp(), 'compliance': 'Read-only'}

    assert mig.matches_seeded_definition(row)


def test_features_a_row_lacks_are_not_compared():
    mig = _migration()
    row = {k: v for k, v in mig.SEEDED_DEFINITIONS[0].items() if k != 'data-catalog'}

    assert mig.matches_seeded_definition(row)


def test_an_admin_changed_steward_row_is_not_matched():
    mig = _migration()
    row = dict(mig.SEEDED_DEFINITIONS[0])
    row['data-products'] = 'Read-only'  # an admin took a permission away

    assert not mig.matches_seeded_definition(row)


def test_an_admin_added_permission_is_not_matched():
    mig = _migration()
    row = dict(mig.SEEDED_DEFINITIONS[0])
    row['security-features'] = 'Admin'

    assert not mig.matches_seeded_definition(row)


def test_unreadable_permissions_do_not_parse():
    mig = _migration()

    assert mig._parse('not json') is None
    assert mig._parse(json.dumps(['x'])) is None
    assert mig._parse(None) == {}


# --- Keys other migrations own (order independence) ----------------------------

def _pre_1537_yaml_row():
    """The Data Steward row an install seeded from settings.yaml before #1537."""
    return dict(_migration().SEEDED_DEFINITIONS[2])


@pytest.mark.parametrize('extra', [
    {'authority-resolution': 'Read/Write'},          # ak4 (ARF)
    {'authority-resolution': 'None'},
    {'access-policies': 'Read/Write'},               # ODRL
    {'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'},  # ab4 (#1975)
    {'authority-resolution': 'Read/Write', 'access-policies': 'Read/Write',
     'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'},
])
def test_keys_other_migrations_add_still_match(extra):
    mig = _migration()
    for row in (_pre_1537_yaml_row(), dict(mig.SEEDED_DEFINITIONS[0])):
        assert mig.matches_seeded_definition({**row, **extra})


@pytest.mark.parametrize('value', [[], {'x': 1}, 3])
def test_a_malformed_value_for_a_key_owned_elsewhere_is_not_matched(value):
    row = {**_pre_1537_yaml_row(), 'authority-resolution': value}

    assert not _migration().matches_seeded_definition(row)


@pytest.mark.parametrize('level', ['Full', 'Admin'])
def test_upgrade_leaves_compliance_above_the_grant_alone_without_logging(level, caplog):
    row = {**_pre_1537_yaml_row(), 'compliance': level}
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _upgrade_only(row)

    assert stored['compliance'] == level
    assert caplog.text == ''


@pytest.mark.parametrize('change', [
    {'entitlements': 'Admin'},           # never seeded for the steward
    {'access-policies': 'Admin'},        # above ODRL's seed
])
def test_other_keys_at_levels_no_migration_sets_are_an_admins_change(change):
    assert not _migration().matches_seeded_definition({**_pre_1537_yaml_row(), **change})


def test_authority_resolution_above_ak4s_level_is_an_admins_change():
    mig = _migration()
    row = {**_pre_1537_yaml_row(), 'authority-resolution': 'Admin'}

    assert not mig.matches_seeded_definition(row)


def _ak4_stand_in(conn):
    """What ak4_authority_resolution_grants does to the Data Steward row."""
    for role_id, raw in conn.execute(
        text("SELECT id, feature_permissions FROM app_roles WHERE name = 'Data Steward'")
    ).fetchall():
        fp = json.loads(raw)
        if fp.get('authority-resolution') in (None, 'None'):
            fp['authority-resolution'] = 'Read/Write'
        conn.execute(text("UPDATE app_roles SET feature_permissions = :fp WHERE id = :id"),
                     {'fp': json.dumps(fp), 'id': role_id})


def _upgrade_with_ak4_first(row):
    return _run(row, ak4_first=True)


def _upgrade_only(row):
    return _run(row, ak4_first=False)


def _run(row, *, ak4_first):
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, feature_permissions TEXT)"))
        conn.execute(text("INSERT INTO app_roles VALUES ('s1', 'Data Steward', :fp)"), {'fp': json.dumps(row)})
        with Operations.context(MigrationContext.configure(conn)):
            if ak4_first and _AK4.exists():
                _load(_AK4).upgrade()
            elif ak4_first:
                _ak4_stand_in(conn)
            _migration().upgrade()
        return json.loads(conn.execute(text("SELECT feature_permissions FROM app_roles")).scalar_one())


@pytest.mark.parametrize('seeded', ['code', 'yaml'])
def test_upgrade_after_ak4_still_grants_compliance(seeded, caplog):
    # An upgraded install where Alembic applies ARF's ak4 before ab3: the row now holds
    # authority-resolution, and must still be taken as seeded.
    mig = _migration()
    row = dict(mig.SEEDED_DEFINITIONS[0 if seeded == 'code' else 2])
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _upgrade_with_ak4_first(row)

    assert stored['authority-resolution'] == 'Read/Write'
    assert stored['compliance'] == 'Read/Write'
    assert 'changed by an admin' not in caplog.text


def test_upgrade_after_ak4_still_skips_an_admin_changed_row(caplog):
    row = {**_pre_1537_yaml_row(), 'data-products': 'Read-only'}
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _upgrade_with_ak4_first(row)

    assert stored['compliance'] == 'Read-only'
    assert 'changed by an admin' in caplog.text
