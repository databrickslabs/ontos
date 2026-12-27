"""Every real demo pack loads into Postgres at the head, and clears again.

``test_real_packs_parse_cleanly`` only parses the packs, and the demo-data route tests
load an empty pack, so a pack that drifted from the schema (a renamed column, a new
NOT NULL column, a dropped table) was only noticed when someone loaded it. Here each
preset goes through the real routes on a fresh install at the head (create_all + stamp,
the way startup builds one, with the asset types startup syncs): ``POST /api/settings/demo-data/load`` must run every
statement, every row of the pack must be there, and ``DELETE /api/settings/demo-data``
(dry run, then for real) must remove them all.

The module **auto-skips** without a Postgres URL. Point ``MIGRATION_TEST_PG_URL`` (or one
of the other ``*_TEST_PG_URL`` variables) at a throwaway database. Each test builds the
app's tables in its own schema and drops it afterwards.
"""

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, pool, text
from sqlalchemy.orm import sessionmaker

import src.db_models  # noqa: F401  (registers every table on Base.metadata)
from src.app import app
from src.common import dependencies
from src.common.database import Base, get_db
from src.common.manager_dependencies import get_audit_manager
from src.routes.settings_routes import DEMO_DATA_PRESETS
from src.controller.tags_manager import TagsManager
from src.tests.alembic_twins import script_directory
from src.utils.startup_tasks import ensure_default_tag_namespace
from src.utils.demo_data_sql import parse_demo_inserts

_PG_URL = (
    os.environ.get('MIGRATION_TEST_PG_URL')
    or os.environ.get('UC_BULK_IMPORT_TEST_PG_URL')
    or os.environ.get('SCHEDULER_TEST_PG_URL')
    or os.environ.get('SEARCH_TEST_PG_URL')
)
DATA_DIR = Path(src.db_models.__file__).resolve().parent.parent / 'data'


def _check_pg_or_skip() -> None:
    if not _PG_URL:
        pytest.skip('No *_TEST_PG_URL set: the demo packs are loaded into Postgres')
    try:
        eng = create_engine(_PG_URL)
        with eng.connect() as c:
            c.execute(text('SELECT 1'))
        eng.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f'Postgres not reachable: {e}')


@pytest.fixture()
def pg_engine() -> Iterator:
    """A fresh install at the head in its own schema, built the way startup builds one."""
    _check_pg_or_skip()
    admin = create_engine(_PG_URL)
    schema = f'demo_packs_it_{uuid.uuid4().hex[:8]}'
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        _PG_URL,
        poolclass=pool.NullPool,
        connect_args={'options': f'-csearch_path={schema}'},
    )
    try:
        Base.metadata.create_all(bind=engine)
        with engine.begin() as conn:
            conn.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'))
            conn.execute(text('INSERT INTO alembic_version VALUES (:v)'),
                         {'v': script_directory().get_current_head()})
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture()
def pg_client(client: TestClient, pg_engine) -> Iterator[TestClient]:
    """The admin test client, with the routes' sessions on the Postgres schema."""
    factory = sessionmaker(bind=pg_engine, autocommit=False, autoflush=False)

    def _get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    # The packs refer to the asset types startup syncs from the ontology (Table, Stream, ...)
    with factory() as session:
        result = app.state.ontology_schema_manager.sync_asset_types(session)
        session.commit()
    assert not result.errors, result.errors
    # ... and the default tag namespace startup creates, which their tags are filed under
    with factory() as session:
        ensure_default_tag_namespace(session, TagsManager())

    # Both get_db dependencies: database.get_db, and dependencies.get_db behind DBSessionDep
    overrides = {get_db: _get_db, dependencies.get_db: _get_db, get_audit_manager: lambda: MagicMock()}
    previous = {dep: app.dependency_overrides.get(dep) for dep in overrides}
    app.dependency_overrides.update(overrides)
    try:
        yield client
    finally:
        for dep, before in previous.items():
            if before is None:
                app.dependency_overrides.pop(dep, None)
            else:
                app.dependency_overrides[dep] = before


def _pack_rows(preset: str) -> dict[tuple[str, str], list[str]]:
    """(table, key column) -> the key of every row the pack inserts.

    The key is the first column of the INSERT (see ``parse_demo_inserts``); in a
    junction table (``project_teams.project_id``) it repeats, once per row.
    """
    rows: dict[tuple[str, str], list[str]] = {}
    for ins in parse_demo_inserts((DATA_DIR / f'demo_data_{preset}.sql').read_text(encoding='utf-8')):
        rows.setdefault((ins.table, ins.pk_column), []).extend(ins.pk_values)
    return rows


def _counts(engine, rows) -> dict[str, tuple[int, int]]:
    """'table.column' -> (rows with a key of the pack, all rows of the table)."""
    counts = {}
    with engine.connect() as conn:
        for (table, column), keys in rows.items():
            counts[f'{table}.{column}'] = tuple(conn.execute(
                text(f'SELECT count(*) FILTER (WHERE "{column}"::text = ANY(:keys)), count(*) '
                     f'FROM "{table}"'),
                {'keys': list(set(keys))},
            ).one())
    return counts


@pytest.mark.parametrize('preset', DEMO_DATA_PRESETS)
def test_pack_loads_and_clears_on_postgres(pg_client: TestClient, pg_engine, preset: str):
    rows = _pack_rows(preset)
    assert rows, f'demo_data_{preset}.sql inserts nothing'
    before = _counts(pg_engine, rows)  # e.g. the synced asset types: they stay

    res = pg_client.post(f'/api/settings/demo-data/load?preset={preset}')
    assert res.status_code == 200, res.text
    body = res.json()
    assert body['status'] == 'success' and body['statements_failed'] == 0, body['failures']

    loaded = _counts(pg_engine, rows)
    missing = {
        key: (loaded[key][0], len(rows[tuple(key.split('.', 1))]))
        for key in loaded if loaded[key][0] != len(rows[tuple(key.split('.', 1))])
    }
    assert not missing, f'rows of the pack not loaded (found, in the pack): {missing}'

    dry = pg_client.delete('/api/settings/demo-data?dry_run=true')
    assert dry.status_code == 200, dry.text
    assert dry.json()['status'] == 'dry_run' and dry.json()['blocking'] == []
    assert dry.json()['would_delete'], 'the dry run lists nothing to delete'

    res = pg_client.delete('/api/settings/demo-data')
    assert res.status_code == 200, res.text
    assert res.json()['status'] == 'success'

    after = _counts(pg_engine, rows)
    left = {key: n for key, (n, _) in after.items() if n}
    assert not left, f'rows of the pack left after the clear: {left}'
    others = {key: (before[key][1], after[key][1]) for key in after if after[key][1] != before[key][1]}
    assert not others, f'rows outside the pack changed by the load and clear (before, after): {others}'
