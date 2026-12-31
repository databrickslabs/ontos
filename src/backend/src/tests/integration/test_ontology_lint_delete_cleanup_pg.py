"""Deleting a semantic model when the clean-up of its lint decisions fails, on Postgres.

On Postgres a failed statement aborts the transaction: without a savepoint around the
clean-up, the model delete that follows would fail too. SQLite does not abort, so this
runs only on Postgres.

The module **auto-skips** without a Postgres URL. It reads the same ``*_TEST_PG_URL``
variables as the other Postgres tests, ``SEARCH_TEST_PG_URL`` included (CI sets
``SCHEDULER_TEST_PG_URL``). It builds the app's tables in its own schema and drops it
afterwards.
"""

import os
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, pool, text
from sqlalchemy.orm import Session, sessionmaker

import src.db_models  # noqa: F401  (registers every table on Base.metadata)
from src.common.database import Base
from src.controller.semantic_models_manager import SemanticModelsManager
from src.db_models.semantic_models import SemanticModelDb
from src.models.semantic_models import SemanticModelCreate
from src.repositories import ontology_lint_repository

# The Postgres URL variables the other Postgres tests read: a local run sets one of them.
PG_URL_VARS = (
    'ONTOLOGY_LINT_TEST_PG_URL',
    'SCHEDULER_TEST_PG_URL',
    'UC_BULK_IMPORT_TEST_PG_URL',
    'MIGRATION_TEST_PG_URL',
    'SEARCH_TEST_PG_URL',
)


def pg_url() -> str | None:
    """The first of ``PG_URL_VARS`` that is set."""
    for name in PG_URL_VARS:
        if os.environ.get(name):
            return os.environ[name]
    return None


_PG_URL = pg_url()

TTL = """
@prefix : <http://example.com/lint#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
:A a owl:Class .
"""


@pytest.fixture()
def sessions() -> Iterator[sessionmaker]:
    if not _PG_URL:
        pytest.skip('No *_TEST_PG_URL set: the delete clean-up is checked on Postgres')
    admin = create_engine(_PG_URL)
    try:
        with admin.connect() as c:
            c.execute(text('SELECT 1'))
    except Exception as e:  # pragma: no cover - environment dependent
        admin.dispose()
        pytest.skip(f'Postgres not reachable: {e}')
    schema = f'lint_delete_it_{uuid.uuid4().hex[:8]}'
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        _PG_URL, poolclass=pool.NullPool, connect_args={'options': f'-csearch_path={schema}'},
    )
    try:
        Base.metadata.create_all(bind=engine)
        yield sessionmaker(bind=engine, autoflush=False)
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_a_failed_decision_clean_up_does_not_undo_the_model_delete(
    sessions, tmp_path, monkeypatch
):
    (tmp_path / 'taxonomies').mkdir()
    db: Session = sessions()
    try:
        manager = SemanticModelsManager(db=db, data_dir=tmp_path)
        created = manager.create(SemanticModelCreate(
            name='lint-delete', format='rdfs', content_text=TTL, original_filename='a.ttl',
        ), 'ann@x')

        def failing_clean_up(session, model_iri):
            session.execute(text('SELECT * FROM no_such_table'))

        monkeypatch.setattr(
            ontology_lint_repository.ontology_lint_repo, 'delete_for_model', failing_clean_up,
        )
        assert manager.delete(created.id) is True
    finally:
        db.close()
    with sessions() as check:
        assert check.get(SemanticModelDb, created.id) is None
