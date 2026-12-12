"""Data Steward gets compliance Read/Write for new installs and, safely, for existing ones (#1537).

The seed (DEFAULT_ROLE_PERMISSIONS and data/settings.yaml) must agree. The migration
ab3_steward_compliance_rw grants the same level only to a Data Steward row that still
equals a seeded definition.
"""
import importlib.util
import json
from pathlib import Path

import yaml

from src.common.features import FeatureAccessLevel
from src.controller.settings_manager import DEFAULT_ROLE_PERMISSIONS

BACKEND = Path(__file__).resolve().parents[3]
_MIGRATION = BACKEND / 'alembic' / 'versions' / 'ab3_steward_compliance_rw.py'


def _migration():
    spec = importlib.util.spec_from_file_location('ab3_steward_compliance_rw', _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _yaml_steward():
    roles = yaml.safe_load((BACKEND / 'src' / 'data' / 'settings.yaml').read_text())['roles']
    return next(r for r in roles if r['name'] == 'Data Steward')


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
    code_row = {k: v.value for k, v in DEFAULT_ROLE_PERMISSIONS['Data Steward'].items()}
    code_row = {**code_row, 'compliance': 'Read-only', 'access-grants': 'Read-only'}

    assert mig.matches_seeded_definition(code_row)
    assert mig.granted(code_row)['compliance'] == 'Read/Write'


def test_a_row_equal_to_either_seed_matches_and_gets_the_grant():
    # The rows as installs seeded them before #1537: compliance Read-only
    mig = _migration()
    code_row = {k: v.value for k, v in DEFAULT_ROLE_PERMISSIONS['Data Steward'].items()}
    code_row = {**code_row, 'compliance': 'Read-only', 'access-grants': 'Read-only',
                'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'}
    yaml_row = {k: v for k, v in _yaml_steward()['feature_permissions'].items()}
    yaml_row = {**yaml_row, 'compliance': 'Read-only',
                'semantic-models': 'Read/Write', 'term-mapping': 'Read/Write'}

    for row in (code_row, yaml_row):
        assert mig.matches_seeded_definition(row)
        assert mig.granted(row)['compliance'] == 'Read/Write'


def test_a_yaml_seeded_row_without_concept_grants_matches():
    mig = _migration()
    row = dict(_yaml_steward()['feature_permissions'])
    row['compliance'] = 'Read-only'

    assert 'semantic-models' not in row
    assert mig.matches_seeded_definition(row)


def test_features_a_row_lacks_are_not_compared():
    mig = _migration()
    row = {k: v for k, v in mig.SEEDED_DEFINITIONS[0].items() if v != 'None'}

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
