"""The seeded default roles get compliance-template-values on existing installs, safely (#731).

The seed (DEFAULT_ROLE_PERMISSIONS and data/settings.yaml) gives a fresh install DGO,
Steward and Producer Read/Write and Consumer and Security Officer Read-only. The startup
backfill updates only Admin, so o5_compliance_values_grant grants the same levels to a
stored row that still equals a seeded definition of its role, and leaves a changed row alone.

The last section runs the real Alembic upgrade from development's head (o4's parent) to
the head, on SQLite and, when one is configured, on Postgres.
"""
import importlib.util
import json
import logging
import os
import uuid
from pathlib import Path

import pytest
import yaml
from alembic import context
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, pool, text

from src.common.features import ACCESS_LEVEL_ORDER, FeatureAccessLevel, get_feature_config
from src.controller.settings_manager import DEFAULT_ROLE_PERMISSIONS

BACKEND = Path(__file__).resolve().parents[3]
_VERSIONS = BACKEND / 'alembic' / 'versions'
_FEATURE = 'compliance-template-values'

DGO, STEWARD, CONSUMER, PRODUCER, SECURITY = (
    'Data Governance Officer', 'Data Steward', 'Data Consumer', 'Data Producer', 'Security Officer')
ROLES = (DGO, STEWARD, CONSUMER, PRODUCER, SECURITY)

EXPECTED_GRANTS = {
    DGO: 'Read/Write', STEWARD: 'Read/Write', PRODUCER: 'Read/Write',
    CONSUMER: 'Read-only', SECURITY: 'Read-only',
}
# Seed keys other unmerged 1.2 PRs own (ARF's authority-resolution): left out of the
# snapshot comparisons so the tests hold whichever is merged.
_OTHER_PRS_KEYS = {'authority-resolution'}
_AK4_LEVELS = {DGO: 'Admin', STEWARD: 'Read/Write', CONSUMER: 'Read-only', PRODUCER: 'Read-only',
               SECURITY: 'Read-only'}


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _migration():
    return _load(_VERSIONS / 'o5_compliance_values_grant.py')


def _yaml_role(role):
    roles = yaml.safe_load((BACKEND / 'src' / 'data' / 'settings.yaml').read_text())['roles']
    return next(r for r in roles if r['name'] == role)


def _without(fp, *keys):
    return {k: v for k, v in fp.items() if k not in set(keys) | _OTHER_PRS_KEYS}


def _seeder_fallback(allowed_levels):
    """The level ensure_default_roles_exist stores for a feature the seed doesn't name."""
    if FeatureAccessLevel.NONE in allowed_levels:
        return FeatureAccessLevel.NONE.value
    return min(allowed_levels, key=lambda lvl: ACCESS_LEVEL_ORDER.get(lvl, 0)).value


# The features #731 adds: compliance-template-values and the template-definition page.
_FEATURES_731 = {_FEATURE, 'settings-compliance-templates'}


def _features_before():
    """The features development had before #731."""
    return {f: c for f, c in get_feature_config().items() if f not in _FEATURES_731}


def _seeded_row(seed):
    """What development's seeder stored for ``seed``: every feature it knew, unnamed ones at
    the seeder's fallback, derived from features.py."""
    return {
        feature: seed.get(feature, _seeder_fallback(config.get('allowed_levels', [])))
        for feature, config in _features_before().items()
    }


def _yaml_seeded_row(role):
    return _seeded_row(_migration()._SEED_YAML[role])


def _code_seeded_row(role):
    return _seeded_row(_migration()._SEED_CODE[role])


# --- The seed and the snapshots ----------------------------------------------

@pytest.mark.parametrize('role', ROLES)
def test_the_grants_are_the_seeded_levels_in_code_and_yaml(role):
    assert _migration().GRANTS[role] == EXPECTED_GRANTS[role]
    assert DEFAULT_ROLE_PERMISSIONS[role][_FEATURE].value == EXPECTED_GRANTS[role]
    assert _yaml_role(role)['feature_permissions'][_FEATURE] == EXPECTED_GRANTS[role]


def test_only_the_seeded_non_admin_roles_are_granted():
    assert set(_migration().GRANTS) == set(DEFAULT_ROLE_PERMISSIONS)


@pytest.mark.parametrize('role', ROLES)
def test_the_code_snapshot_is_the_code_default_without_the_grant(role):
    code = {f: lvl.value for f, lvl in DEFAULT_ROLE_PERMISSIONS[role].items()}
    assert _without(_migration()._SEED_CODE[role]) == _without(code, _FEATURE)


@pytest.mark.parametrize('role', ROLES)
def test_the_yaml_snapshot_is_settings_yaml_without_the_grant(role):
    assert _without(_migration()._SEED_YAML[role]) == _without(_yaml_role(role)['feature_permissions'], _FEATURE)


def test_the_snapshots_are_the_older_seeds_after_the_earlier_grants():
    # ab4's and v1's snapshots of the older seeds, with ab3/ab4/v1/ab5's grants applied and
    # v81's retired keys dropped, are this migration's snapshots: no unchanged older row is missed.
    ab4 = _load(_VERSIONS / 'ab4_consumer_semantic_read.py')
    v1 = _load(_VERSIONS / 'v1_access_policies.py')
    ab5 = _load(_VERSIONS / 'ab5_officer_projects_read.py')
    mig = _migration()
    retired = {'entitlements', 'entitlements-sync'}
    for role in ROLES:
        for kind in ('_SEED_CODE', '_SEED_YAML'):
            older = (getattr(ab4, kind).get(role) or getattr(v1, kind)[role])
            after = {k: v for k, v in older.items() if k not in retired}
            after.update(ab4.GRANTS.get(role, {}))
            if role == STEWARD:
                after['compliance'] = 'Read/Write'  # ab3
            if role in v1._GRANT_LEVELS:
                after['access-policies'] = v1._GRANT_LEVELS[role]
            if role == ab5.ROLE:
                after.update(ab5.GRANTS)
            assert after == getattr(mig, kind)[role], (role, kind)


def test_the_fallback_is_the_seeders_for_features_without_none():
    expected = {
        feature: _seeder_fallback(config.get('allowed_levels', []))
        for feature, config in _features_before().items()
        if FeatureAccessLevel.NONE not in config.get('allowed_levels', [])
    }
    assert _migration()._NO_NONE_FALLBACK == expected


def test_the_level_ranks_are_the_access_level_order():
    assert _migration()._LEVEL_RANK == {lvl.value: rank for lvl, rank in ACCESS_LEVEL_ORDER.items()}


def test_the_core_features_are_known_features():
    known = get_feature_config()
    assert all(feature in known for feature in _migration()._CORE_FEATURES)


# --- Matching -----------------------------------------------------------------

@pytest.mark.parametrize('role', ROLES)
def test_seeded_rows_match_and_get_the_grant(role):
    mig = _migration()
    for row in (_yaml_seeded_row(role), _code_seeded_row(role)):
        assert _FEATURE not in row
        assert mig.matches_seeded_definition(role, row)
        assert not mig.has_grant(role, row)
        assert mig.granted(role, row) == {**row, _FEATURE: EXPECTED_GRANTS[role]}


@pytest.mark.parametrize('role', ROLES)
def test_a_row_seeded_before_the_implicit_features_lost_none_matches(role):
    row = {**_yaml_seeded_row(role), 'process-workflows': 'None', 'access-grants': 'None'}
    assert _migration().matches_seeded_definition(role, row)


@pytest.mark.parametrize('role', ROLES)
@pytest.mark.parametrize('change', [
    {'teams': 'Admin'},            # an admin raised one
    {'comments': 'None'},          # an admin took one away
    {'data-catalog': 'Full'},
])
def test_an_admin_changed_row_is_not_matched(role, change):
    assert not _migration().matches_seeded_definition(role, {**_yaml_seeded_row(role), **change})


@pytest.mark.parametrize('role', (DGO, STEWARD, PRODUCER))
def test_a_row_holding_the_feature_below_the_grant_is_an_admins_change(role):
    mig = _migration()
    row = {**_yaml_seeded_row(role), _FEATURE: 'Read-only'}
    assert not mig.has_grant(role, row)
    assert not mig.matches_seeded_definition(role, row)


@pytest.mark.parametrize('role', ROLES)
@pytest.mark.parametrize('value', ['None', None, 'Bogus', ['Read-only']])
def test_a_row_holding_the_feature_at_none_or_a_non_level_is_not_granted(role, value, caplog):
    # Only a row without the key is the seed's; any value it holds was written by someone
    row = {**_yaml_seeded_row(role), _FEATURE: value}
    assert not _migration().matches_seeded_definition(role, row)
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'r': (role, row)})
    assert json.loads(stored['r']) == row
    assert 'differs from its seeded definition' in caplog.text


@pytest.mark.parametrize('role', ROLES)
def test_a_row_at_or_above_the_grant_has_it(role):
    mig = _migration()
    for level in ('Read/Write', 'Admin'):
        assert mig.has_grant(role, {**_yaml_seeded_row(role), _FEATURE: level})
    assert mig.has_grant(role, {_FEATURE: 'Read-only'}) == (EXPECTED_GRANTS[role] == 'Read-only')


@pytest.mark.parametrize('role', ROLES)
def test_an_empty_or_partial_row_is_not_matched(role):
    mig = _migration()
    assert not mig.matches_seeded_definition(role, {})
    for missing in mig._CORE_FEATURES:
        row = {k: v for k, v in _yaml_seeded_row(role).items() if k != missing}
        assert not mig.matches_seeded_definition(role, row)


@pytest.mark.parametrize('role', ROLES)
def test_features_a_row_lacks_are_not_compared(role):
    # A row seeded by an older release lacks the features added since
    row = {k: v for k, v in _yaml_seeded_row(role).items() if k not in ('datasets', 'access-policies')}
    assert _migration().matches_seeded_definition(role, row)


def test_another_roles_seed_does_not_match():
    mig = _migration()
    assert not mig.matches_seeded_definition(STEWARD, _yaml_seeded_row(PRODUCER))
    assert not mig.matches_seeded_definition(PRODUCER, _yaml_seeded_row(CONSUMER))
    assert not mig.matches_seeded_definition(SECURITY, _yaml_seeded_row(DGO))


@pytest.mark.parametrize('role', ROLES)
def test_authority_resolution_from_arf_still_matches(role):
    mig = _migration()
    row = _yaml_seeded_row(role)
    assert mig.matches_seeded_definition(role, {**row, 'authority-resolution': _AK4_LEVELS[role]})
    assert mig.matches_seeded_definition(role, {**row, 'authority-resolution': 'None'})
    assert not mig.matches_seeded_definition(role, {**row, 'authority-resolution': 'Full'})


def test_a_legacy_security_feature_id_is_compared_under_its_current_name():
    mig = _migration()
    legacy = {('security' if k == 'security-features' else k): v for k, v in _yaml_seeded_row(DGO).items()}
    assert mig.matches_seeded_definition(DGO, legacy)
    assert not mig.matches_seeded_definition(DGO, {**legacy, 'security': 'Read-only'})


def test_unreadable_permissions_do_not_parse():
    mig = _migration()
    assert mig._parse('not json') is None
    assert mig._parse(json.dumps(['x'])) is None
    assert mig._parse(None) == {}


# --- upgrade() ----------------------------------------------------------------

def _run_upgrade(rows, updated_at=False):
    """Run the migration's upgrade on an app_roles table holding ``rows``; return the stored rows."""
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        extra = ", updated_at TIMESTAMP" if updated_at else ""
        conn.execute(text(f"CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, feature_permissions TEXT{extra})"))
        for role_id, (name, fp) in rows.items():
            conn.execute(
                text("INSERT INTO app_roles (id, name, feature_permissions) VALUES (:id, :name, :fp)"),
                {'id': role_id, 'name': name, 'fp': fp if isinstance(fp, str) else json.dumps(fp)},
            )
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        cols = "id, feature_permissions" + (", updated_at" if updated_at else "")
        stored = conn.execute(text(f"SELECT {cols} FROM app_roles")).fetchall()
    if updated_at:
        return {r[0]: (r[1], r[2]) for r in stored}
    return {role_id: fp for role_id, fp in stored}


def test_upgrade_grants_every_unchanged_row_and_leaves_the_rest(caplog):
    rows = {role: (role, _yaml_seeded_row(role)) for role in ROLES}
    rows['code-producer'] = (PRODUCER, _code_seeded_row(PRODUCER))
    rows['changed-steward'] = (STEWARD, {**_yaml_seeded_row(STEWARD), 'teams': 'Admin'})
    rows['custom'] = ('Analysts', _yaml_seeded_row(CONSUMER))
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = {k: json.loads(v) for k, v in _run_upgrade(rows).items()}

    for role in ROLES:
        assert stored[role] == {**rows[role][1], _FEATURE: EXPECTED_GRANTS[role]}
    assert stored['code-producer'][_FEATURE] == 'Read/Write'
    assert stored['changed-steward'] == rows['changed-steward'][1]
    assert stored['custom'] == rows['custom'][1]
    [record] = caplog.records
    message = record.getMessage()
    assert message.startswith('Data Steward role changed-steward differs from its seeded definition')
    assert 'set Compliance Template Values to Read/Write' in message


def test_upgrade_stamps_updated_at_on_a_granted_row_only():
    stored = _run_upgrade({
        'p': (PRODUCER, _yaml_seeded_row(PRODUCER)),
        'changed': (PRODUCER, {**_yaml_seeded_row(PRODUCER), 'teams': 'Admin'}),
    }, updated_at=True)
    assert stored['p'][1] is not None
    assert stored['changed'][1] is None


def test_upgrade_never_lowers_or_overrides_an_admins_level(caplog):
    rows = {
        'low': (PRODUCER, {**_yaml_seeded_row(PRODUCER), _FEATURE: 'Read-only'}),
        'high': (CONSUMER, {**_yaml_seeded_row(CONSUMER), _FEATURE: 'Admin'}),
        'same': (STEWARD, {**_yaml_seeded_row(STEWARD), _FEATURE: 'Read/Write', 'teams': 'Admin'}),
    }
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = {k: json.loads(v) for k, v in _run_upgrade(rows).items()}

    assert stored == {k: fp for k, (_, fp) in rows.items()}
    # Only the row below its grant is reported; the others already have it
    assert [r.getMessage().split(' differs ')[0] for r in caplog.records] == ['Data Producer role low']


def test_upgrade_skips_and_logs_empty_or_unreadable_rows(caplog):
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        stored = _run_upgrade({'broken': (CONSUMER, 'not json'), 'empty': (CONSUMER, '')})

    assert stored == {'broken': 'not json', 'empty': ''}
    assert len([r for r in caplog.records if 'empty or not readable' in r.getMessage()]) == 2


def test_upgrade_is_idempotent():
    rows = {role: (role, _yaml_seeded_row(role)) for role in ROLES}
    once = _run_upgrade(rows)
    twice = _run_upgrade({k: (rows[k][0], v) for k, v in once.items()})
    assert once == twice


def test_upgrade_without_the_roles_table_does_nothing():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()
        assert conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")).fetchall() == []


# --- The real upgrade from development's head ----------------------------------

_PG_URL = (
    os.environ.get('MIGRATION_TEST_PG_URL')
    or os.environ.get('SEARCH_TEST_PG_URL')
    or os.environ.get('UC_BULK_IMPORT_TEST_PG_URL')
)
_COMPLIANCE_TABLES = ('compliance_template_values', 'compliance_template_fields', 'compliance_templates')


def _script():
    from alembic.config import Config
    config = Config(str(BACKEND / 'alembic.ini'))
    config.set_main_option('script_location', str(BACKEND / 'alembic'))
    return config, ScriptDirectory.from_config(config)


def _dev_head(script):
    """Development's head: the revision #731's first migration sits on."""
    return script.get_revision('o4_compliance_templates').down_revision


def _pg_engine():
    try:
        admin = create_engine(_PG_URL)
        with admin.connect() as c:
            c.execute(text('SELECT 1'))
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f'Postgres not reachable: {e}')
    schema = f'o5_grant_it_{uuid.uuid4().hex[:8]}'
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(_PG_URL, isolation_level='AUTOCOMMIT', poolclass=pool.NullPool,
                           connect_args={'options': f'-csearch_path={schema}'})

    def drop():
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()
    return engine, schema, drop


@pytest.fixture(params=['sqlite', 'postgres'])
def dev_db(request, tmp_path):
    """A database at development's head: today's schema without #731's tables, stamped."""
    import src.db_models  # noqa: F401  (registers every table on Base.metadata)
    from src.common.database import Base

    config, script = _script()
    if request.param == 'sqlite':
        engine, schema, drop = create_engine(f'sqlite:///{tmp_path}/o5.db'), None, None
    else:
        if not _PG_URL:
            pytest.skip('No *_TEST_PG_URL set')
        engine, schema, drop = _pg_engine()
    try:
        tables = [t for name, t in Base.metadata.tables.items() if name not in _COMPLIANCE_TABLES]
        Base.metadata.create_all(bind=engine, tables=tables)
        with engine.begin() as conn:
            conn.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'))
            conn.execute(text('INSERT INTO alembic_version VALUES (:v)'), {'v': _dev_head(script)})
        yield engine, schema, config, script
    finally:
        if drop:
            drop()
        else:
            engine.dispose()


def _insert_role(conn, role_id, name, fp):
    conn.execute(text(
        "INSERT INTO app_roles (id, name, assigned_groups, assigned_users, feature_permissions, "
        "home_sections, hidden_nav_features, approval_privileges, is_admin, can_adopt_entity_ids) "
        "VALUES (:id, :name, '[]', '[]', :fp, '[]', '[]', '{}', :admin, false)"),
        {'id': role_id, 'name': name, 'fp': json.dumps(fp), 'admin': name == 'Admin'})


# The top of development's own chain. The head merges in other chains (ARF's, ap1), whose
# migrations create tables this fixture already built from today's models; o5 is tested on
# its own chain, as a development install runs it.
_DEV_CHAIN_HEAD = 'o6_compliance_value_is_default'


def _upgrade_to_head(engine, schema, config, script):
    def steps(rev, _context):
        return script._upgrade_revs(_DEV_CHAIN_HEAD, rev)

    with engine.connect() as conn, EnvironmentContext(config, script, fn=steps, destination_rev=_DEV_CHAIN_HEAD):
        context.configure(connection=conn, transactional_ddl=False, transaction_per_migration=False,
                          version_table_schema=schema)
        context.run_migrations()
        if conn.in_transaction():
            conn.commit()


def test_upgrade_from_developments_head_grants_the_seeded_roles(dev_db):
    engine, schema, config, script = dev_db
    # Role names are unique, so the changed row is the install's only Producer
    rows = {role: _yaml_seeded_row(role) for role in ROLES if role != PRODUCER}
    changed = {**_yaml_seeded_row(PRODUCER), 'teams': 'Admin'}
    admin = {f: 'Admin' for f in _features_before()}
    with engine.begin() as conn:
        for role, fp in rows.items():
            _insert_role(conn, role, role, fp)
        _insert_role(conn, 'changed', PRODUCER, changed)
        _insert_role(conn, 'admin', 'Admin', admin)

    _upgrade_to_head(engine, schema, config, script)

    with engine.connect() as conn:
        assert conn.execute(text('SELECT version_num FROM alembic_version')).scalars().all() == [_DEV_CHAIN_HEAD]
        stored = {i: json.loads(fp) for i, fp in conn.execute(text('SELECT id, feature_permissions FROM app_roles'))}
    for role in rows:
        assert stored[role] == {**rows[role], _FEATURE: EXPECTED_GRANTS[role]}
    assert stored['changed'] == changed
    assert stored['admin'] == admin  # the startup backfill handles Admin
    assert set(_COMPLIANCE_TABLES) <= set(inspect(engine).get_table_names())


@pytest.mark.parametrize('kind', ['_SEED_YAML', '_SEED_CODE'])
def test_a_security_officer_row_seeded_before_ab5_gets_both_grants(dev_db, kind):
    # ab5_officer_projects_read (#2115) is an ancestor of o4: it raises a seeded Security
    # Officer row to projects and data-domains Read-only first, and that row must still be
    # taken as seeded here (o5's snapshot carries ab5's grant).
    engine, schema, config, script = dev_db
    ab5 = _load(_VERSIONS / 'ab5_officer_projects_read.py')
    start = script.get_revision(ab5.revision).down_revision
    with engine.begin() as conn:
        # Back to ab5's parent: b9 (between ab5 and o4) adds this column
        conn.execute(text('ALTER TABLE metagen_suggestions DROP COLUMN review_comment'))
        conn.execute(text('UPDATE alembic_version SET version_num = :v'), {'v': start})
        # ab5's snapshot leaves out access-policies; v1 (an older ancestor) has granted it
        v1 = _load(_VERSIONS / 'v1_access_policies.py')
        seed = {**getattr(ab5, kind), 'access-policies': v1._GRANT_LEVELS[SECURITY]}
        _insert_role(conn, 'so', SECURITY, _seeded_row(seed))

    _upgrade_to_head(engine, schema, config, script)

    with engine.connect() as conn:
        row = json.loads(conn.execute(text("SELECT feature_permissions FROM app_roles WHERE id = 'so'")).scalar_one())
    assert row['projects'] == row['data-domains'] == 'Read-only'
    assert row.get(_FEATURE) == EXPECTED_GRANTS[SECURITY]


def test_a_security_officer_row_ab5_skipped_still_matches():
    # A row ab5 didn't raise (its matcher took it as changed) keeps projects and
    # data-domains at None; where it equals o5's snapshot otherwise, o5 still grants it.
    mig = _migration()
    for seed in (mig._SEED_YAML[SECURITY], mig._SEED_CODE[SECURITY]):
        row = {**_seeded_row(seed), 'projects': 'None', 'data-domains': 'None'}
        assert mig.matches_seeded_definition(SECURITY, row)
        assert not mig.matches_seeded_definition(SECURITY, {**row, 'projects': 'Read/Write'})
