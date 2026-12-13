"""v81_drop_retired_entitlements removes the stored entitlements and entitlements-sync role keys
and hidden-nav ids.

Only those ids go; other keys and rows that don't have them are left as they are.
"""
import importlib.util
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from src.common.features import RETIRED_FEATURE_IDS

BACKEND = Path(__file__).resolve().parents[3]
_MIGRATION = BACKEND / 'alembic' / 'versions' / 'v81_drop_retired_entitlements.py'


def _migration():
    spec = importlib.util.spec_from_file_location(_MIGRATION.stem, _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def roles_db():
    engine = create_engine('sqlite://')
    try:
        with engine.connect() as conn:
            conn.execute(text(
                "CREATE TABLE app_roles (id TEXT PRIMARY KEY, name TEXT, "
                "feature_permissions TEXT, hidden_nav_features TEXT)"
            ))
            yield conn
    finally:
        engine.dispose()


def _add(conn, role_id, name, fp, hidden=None):
    raw = fp if isinstance(fp, str) else json.dumps(fp)
    hidden_raw = None if hidden is None else (hidden if isinstance(hidden, str) else json.dumps(hidden))
    conn.execute(
        text("INSERT INTO app_roles VALUES (:id, :name, :fp, :hn)"),
        {'id': role_id, 'name': name, 'fp': raw, 'hn': hidden_raw},
    )


def _raw(conn, role_id, column='feature_permissions'):
    return conn.execute(text(f"SELECT {column} FROM app_roles WHERE id = :id"),
                        {'id': role_id}).scalar()


def test_the_migration_follows_the_head_and_names_the_two_retired_keys():
    mig = _migration()
    assert mig.revision == 'v81_drop_retired_entitlements'
    assert mig.down_revision == 'v8_access_drift_reports'
    assert set(mig.RETIRED_FEATURE_IDS) == {'entitlements', 'entitlements-sync'}


def test_the_frozen_ids_match_the_runtime_constant():
    # The migration can't import app code, so it keeps its own copy; this keeps the two in step.
    assert set(_migration().RETIRED_FEATURE_IDS) == set(RETIRED_FEATURE_IDS)


def test_the_two_retired_keys_are_removed_and_everything_else_is_kept(roles_db):
    mig = _migration()
    _add(roles_db, 'admin', 'Admin', {
        'access-policies': 'Admin', 'entitlements': 'Admin', 'entitlements-sync': 'Admin',
        'data-products': 'Admin',
    })
    _add(roles_db, 'consumer', 'Data Consumer', {'entitlements': 'None', 'data-products': 'Read-only'})

    mig._drop_retired_keys(roles_db)

    assert json.loads(_raw(roles_db, 'admin')) == {'access-policies': 'Admin', 'data-products': 'Admin'}
    assert json.loads(_raw(roles_db, 'consumer')) == {'data-products': 'Read-only'}


def test_rows_without_the_retired_keys_are_not_rewritten(roles_db):
    mig = _migration()
    untouched = '{"data-products":"Read-only","access-policies":"None"}'  # deliberately not json.dumps' spacing
    _add(roles_db, 'clean', 'Data Steward', untouched)

    mig._drop_retired_keys(roles_db)

    assert _raw(roles_db, 'clean') == untouched


def test_unreadable_rows_are_left_alone(roles_db, caplog):
    mig = _migration()
    _add(roles_db, 'broken', 'Data Steward', 'not json')
    _add(roles_db, 'list', 'Data Steward', '["entitlements"]')

    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        mig._drop_retired_keys(roles_db)

    assert _raw(roles_db, 'broken') == 'not json'
    assert _raw(roles_db, 'list') == '["entitlements"]'
    assert 'retired keys left unchanged' in caplog.text


def test_running_it_twice_changes_nothing_more(roles_db):
    mig = _migration()
    _add(roles_db, 'dgo', 'Data Governance Officer', {'entitlements-sync': 'Admin', 'compliance': 'Admin'})

    mig._drop_retired_keys(roles_db)
    once = _raw(roles_db, 'dgo')
    mig._drop_retired_keys(roles_db)

    assert _raw(roles_db, 'dgo') == once
    assert json.loads(once) == {'compliance': 'Admin'}


def test_no_roles_table_is_a_no_op():
    mig = _migration()
    engine = create_engine('sqlite://')
    try:
        with engine.connect() as conn:
            mig._drop_retired_keys(conn)
    finally:
        engine.dispose()


def test_the_retired_hidden_nav_ids_are_removed_and_others_kept(roles_db):
    mig = _migration()
    _add(roles_db, 'viewer', 'Viewer', '{}', hidden=['entitlements', 'data-products', 'entitlements-sync'])
    _add(roles_db, 'clean', 'Data Steward', '{}', hidden=['data-products'])

    mig._drop_retired_nav_ids(roles_db)

    assert json.loads(_raw(roles_db, 'viewer', 'hidden_nav_features')) == ['data-products']
    assert _raw(roles_db, 'clean', 'hidden_nav_features') == json.dumps(['data-products'])


def test_hidden_nav_is_idempotent_and_skips_unreadable_rows(roles_db, caplog):
    mig = _migration()
    _add(roles_db, 'viewer', 'Viewer', '{}', hidden=['entitlements'])
    _add(roles_db, 'broken', 'Data Steward', '{}', hidden='not json')
    _add(roles_db, 'empty', 'Data Steward', '{}', hidden=None)

    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        mig._drop_retired_nav_ids(roles_db)
    once = _raw(roles_db, 'viewer', 'hidden_nav_features')
    mig._drop_retired_nav_ids(roles_db)

    assert _raw(roles_db, 'viewer', 'hidden_nav_features') == once == '[]'
    assert _raw(roles_db, 'broken', 'hidden_nav_features') == 'not json'
    assert _raw(roles_db, 'empty', 'hidden_nav_features') is None
    assert 'retired ids left unchanged' in caplog.text


def test_upgrade_in_offline_mode_emits_nothing(monkeypatch):
    mig = _migration()

    def no_bind():
        raise AssertionError("offline mode must not read the database")

    monkeypatch.setattr(mig, 'context', SimpleNamespace(is_offline_mode=lambda: True))
    monkeypatch.setattr(mig.op, 'get_bind', no_bind)

    mig.upgrade()
