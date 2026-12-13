"""v81_drop_retired_entitlements removes the stored entitlements and entitlements-sync role keys.

Only those two keys go; other keys and rows that don't have them are left as they are.
"""
import importlib.util
import json
import logging
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

BACKEND = Path(__file__).resolve().parents[3]
_MIGRATION = BACKEND / 'alembic' / 'versions' / 'v81_drop_retired_entitlements.py'


def _migration():
    spec = importlib.util.spec_from_file_location(_MIGRATION.stem, _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migration_follows_the_head_and_names_the_two_retired_keys():
    mig = _migration()
    assert mig.revision == 'v81_drop_retired_entitlements'
    assert mig.down_revision == 'v8_access_drift_reports'
    assert set(mig.RETIRED_FEATURE_IDS) == {'entitlements', 'entitlements-sync'}


def test_the_revision_is_the_single_head():
    config = Config(str(BACKEND / 'alembic.ini'))
    config.set_main_option('script_location', str(BACKEND / 'alembic'))
    assert ScriptDirectory.from_config(config).get_heads() == ['v81_drop_retired_entitlements']


def _roles_db():
    engine = create_engine('sqlite://')
    conn = engine.connect()
    conn.execute(text("CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, feature_permissions TEXT)"))
    return conn


def _add(conn, role_id, name, fp):
    raw = fp if isinstance(fp, str) else json.dumps(fp)
    conn.execute(text("INSERT INTO app_roles VALUES (:id, :name, :fp)"), {'id': role_id, 'name': name, 'fp': raw})


def _raw(conn, role_id):
    return conn.execute(text("SELECT feature_permissions FROM app_roles WHERE id = :id"),
                        {'id': role_id}).scalar()


def test_the_two_retired_keys_are_removed_and_everything_else_is_kept():
    mig = _migration()
    conn = _roles_db()
    _add(conn, 'admin', 'Admin', {
        'access-policies': 'Admin', 'entitlements': 'Admin', 'entitlements-sync': 'Admin',
        'data-products': 'Admin',
    })
    _add(conn, 'consumer', 'Data Consumer', {'entitlements': 'None', 'data-products': 'Read-only'})

    mig._drop_retired_keys(conn)

    assert json.loads(_raw(conn, 'admin')) == {'access-policies': 'Admin', 'data-products': 'Admin'}
    assert json.loads(_raw(conn, 'consumer')) == {'data-products': 'Read-only'}


def test_rows_without_the_retired_keys_are_not_rewritten():
    mig = _migration()
    conn = _roles_db()
    untouched = '{"data-products":"Read-only","access-policies":"None"}'  # deliberately not json.dumps' spacing
    _add(conn, 'clean', 'Data Steward', untouched)

    mig._drop_retired_keys(conn)

    assert _raw(conn, 'clean') == untouched


def test_unreadable_rows_are_left_alone(caplog):
    mig = _migration()
    conn = _roles_db()
    _add(conn, 'broken', 'Data Steward', 'not json')
    _add(conn, 'list', 'Data Steward', '["entitlements"]')

    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        mig._drop_retired_keys(conn)

    assert _raw(conn, 'broken') == 'not json'
    assert _raw(conn, 'list') == '["entitlements"]'
    assert 'retired keys left unchanged' in caplog.text


def test_running_it_twice_changes_nothing_more():
    mig = _migration()
    conn = _roles_db()
    _add(conn, 'dgo', 'Data Governance Officer', {'entitlements-sync': 'Admin', 'compliance': 'Admin'})

    mig._drop_retired_keys(conn)
    once = _raw(conn, 'dgo')
    mig._drop_retired_keys(conn)

    assert _raw(conn, 'dgo') == once
    assert json.loads(once) == {'compliance': 'Admin'}


def test_no_roles_table_is_a_no_op():
    mig = _migration()
    engine = create_engine('sqlite://')
    with engine.connect() as conn:
        mig._drop_retired_keys(conn)
