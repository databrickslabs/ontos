"""A bulk import row whose tag check fails in the database doesn't take the next rows with it (#1502 review).

The tag value check reads the database before the row's own savepoint. On PostgreSQL a
failed statement aborts the whole transaction, so without a savepoint around the check
every following row failed too ("current transaction is aborted"). SQLite doesn't abort
the transaction, so this runs only on Postgres.

The module **auto-skips** without a Postgres URL. It reads the same ``*_TEST_PG_URL``
variables as the other Postgres tests. It builds the app's tables in its own schema and
drops it afterwards.
"""

import os
import uuid
from collections.abc import Iterator
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, pool, text
from sqlalchemy.orm import Session, sessionmaker

import src.db_models  # noqa: F401  (registers every table on Base.metadata)
from src.common.database import Base
from src.controller.asset_bulk_manager import AssetBulkManager
from src.controller.tags_manager import TagsManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.tags import TagNamespaceDb

_PG_URL = (
    os.environ.get('SEARCH_TEST_PG_URL')
    or os.environ.get('SCHEDULER_TEST_PG_URL')
    or os.environ.get('UC_BULK_IMPORT_TEST_PG_URL')
    or os.environ.get('MIGRATION_TEST_PG_URL')
)


@pytest.fixture()
def session() -> Iterator[Session]:
    if not _PG_URL:
        pytest.skip('No *_TEST_PG_URL set: the aborted transaction only happens on Postgres')
    try:
        probe = create_engine(_PG_URL)
        with probe.connect() as c:
            c.execute(text('SELECT 1'))
        probe.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f'Postgres not reachable: {e}')
    admin = create_engine(_PG_URL)
    schema = f'asset_import_it_{uuid.uuid4().hex[:8]}'
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        _PG_URL, poolclass=pool.NullPool, connect_args={'options': f'-csearch_path={schema}'},
    )
    try:
        Base.metadata.create_all(bind=engine)
        with sessionmaker(bind=engine)() as s:
            yield s
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_a_failed_tag_check_fails_only_its_row(session):
    asset_type = AssetTypeDb(name=f'Type {uuid.uuid4().hex[:8]}', category='data')
    session.add_all([asset_type, TagNamespaceDb(name='default', description='Default system namespace')])
    session.flush()
    csv_bytes = (
        "name,asset_type,status\n"
        f"broken,{asset_type.name},draft\n"
        f"fine,{asset_type.name},draft\n"
    ).encode('utf-8')
    real_check = TagsManager.check_assigned_values
    calls = {'n': 0}

    def check(self, db, tags, **kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            db.execute(text('SELECT * FROM no_such_table'))  # a database error on the first row
        return real_check(self, db, tags, **kwargs)

    with patch.object(TagsManager, 'check_assigned_values', check):
        result = AssetBulkManager().execute_import(
            session, file_bytes=csv_bytes, filename='assets.csv', current_user_id='alice@example.com',
        )

    assert result.errors == 1, result.error_messages
    assert result.created == 1, result.error_messages
    assert [a.name for a in session.query(AssetDb).filter(AssetDb.asset_type_id == asset_type.id)] == ['fine']


def test_a_failed_namespace_check_fails_only_its_row(session):
    """The namespace and name checks read the database too: in the same savepoint."""
    asset_type = AssetTypeDb(name=f'Type {uuid.uuid4().hex[:8]}', category='data')
    session.add_all([asset_type, TagNamespaceDb(name='default', description='Default system namespace')])
    session.flush()
    csv_bytes = (
        "name,asset_type,status\n"
        f"broken,{asset_type.name},draft\n"
        f"fine,{asset_type.name},draft\n"
    ).encode('utf-8')
    real_check = TagsManager.unknown_tag_namespaces
    calls = {'n': 0}

    def check(self, db, tags):
        calls['n'] += 1
        if calls['n'] == 1:
            db.execute(text('SELECT * FROM no_such_table'))
        return real_check(self, db, tags)

    with patch.object(TagsManager, 'unknown_tag_namespaces', check):
        result = AssetBulkManager().execute_import(
            session, file_bytes=csv_bytes, filename='assets.csv', current_user_id='alice@example.com',
        )

    assert result.errors == 1, result.error_messages
    assert result.created == 1, result.error_messages
    assert [a.name for a in session.query(AssetDb).filter(AssetDb.asset_type_id == asset_type.id)] == ['fine']
