"""Real PostgreSQL migration and locking checks in a disposable, isolated schema."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import MetaData, create_engine, inspect, text
from sqlalchemy.orm import Session

from src.common.knowledge_execution import _publication_lock
from src.db_models.knowledge_publications import (
    KnowledgePublicationDb,
    KnowledgePublicationEventDb,
    KnowledgePublicationRevisionDb,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("KNOWLEDGE_TEST_POSTGRES_DSN"), reason="Set a disposable PostgreSQL test DSN"
)


@pytest.fixture
def postgres():
    engine = create_engine(os.environ["KNOWLEDGE_TEST_POSTGRES_DSN"])
    schema = "knowledge_test_" + uuid4().hex
    with engine.connect() as connection:
        connection.execute(text("CREATE SCHEMA " + schema))
        connection.execute(text("SET search_path TO " + schema))
        connection.commit()
        yield engine, connection, schema
        connection.rollback()
        connection.execute(text("SET search_path TO public"))
        connection.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        connection.commit()
    engine.dispose()


def migration():
    path = (
        Path(__file__).resolve().parents[3]
        / "alembic"
        / "versions"
        / "kp1_knowledge_publications.py"
    )
    spec = importlib.util.spec_from_file_location("knowledge_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_postgres_upgrade_model_parity_roundtrip_and_existing_data(postgres):
    _, connection, _ = postgres
    connection.execute(text("CREATE TABLE existing_validation (id integer primary key, note text)"))
    connection.execute(text("INSERT INTO existing_validation VALUES (1, 'existing test data')"))
    connection.commit()
    module = migration()
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        module.upgrade()
    connection.commit()
    names = {
        "knowledge_publications",
        "knowledge_publication_revisions",
        "knowledge_publication_events",
    }
    assert names <= set(inspect(connection).get_table_names())
    metadata = MetaData()
    for model in (
        KnowledgePublicationDb,
        KnowledgePublicationRevisionDb,
        KnowledgePublicationEventDb,
    ):
        model.__table__.to_metadata(metadata)
    compare = MigrationContext.configure(
        connection,
        opts={
            "compare_type": True,
            "include_object": lambda obj, name, kind, reflected, compare_to: (
                name != "existing_validation" if kind == "table" else True
            ),
        },
    )
    assert compare_metadata(compare, metadata) == []
    with Session(bind=connection) as db:
        row = KnowledgePublicationDb(
            account_id="account", domain="domains/test", created_by="owner@example.org"
        )
        db.add(row)
        db.flush()
        db.add(
            KnowledgePublicationRevisionDb(
                publication_id=row.id, revision=1, config={}, plan={}, plan_hash="a" * 64
            )
        )
        db.flush()
        assert (
            db.query(KnowledgePublicationRevisionDb).filter_by(publication_id=row.id).count() == 1
        )
        db.commit()
    with Operations.context(context):
        module.downgrade()
    connection.commit()
    assert not names.intersection(inspect(connection).get_table_names())
    assert (
        connection.execute(text("SELECT note FROM existing_validation")).scalar()
        == "existing test data"
    )
    with Operations.context(context):
        module.upgrade()
    connection.commit()
    assert names <= set(inspect(connection).get_table_names())


def test_postgres_advisory_lock_survives_commits_and_supports_connection_bound_sessions(postgres):
    engine, connection, _ = postgres
    key = str(uuid4())
    with Session(bind=connection) as first, Session(bind=engine) as second:
        with _publication_lock(first, key) as held:
            assert held is not None
            first.commit()
            held()
            with _publication_lock(second, key) as blocked:
                assert blocked is None
        with _publication_lock(second, key) as acquired:
            assert acquired is not None


def _upgrade_feature_branch(connection, target):
    from alembic.config import Config
    from alembic.runtime.environment import EnvironmentContext
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[3] / "alembic"))
    script = ScriptDirectory.from_config(config)
    with EnvironmentContext(
        config, script, fn=lambda revisions, context: script._upgrade_revs(target, revisions)
    ) as environment:
        environment.configure(connection=connection, transactional_ddl=True)
        with environment.begin_transaction():
            environment.run_migrations()
    connection.commit()
    return script


@pytest.mark.parametrize("existing_head", ["kp1_knowledge_publications", "b8_metadata_generation"])
def test_independent_feature_heads_upgrade_to_one_head_and_preserve_data(postgres, existing_head):
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    _, connection, _ = postgres
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[3] / "alembic"))
    script = ScriptDirectory.from_config(config)
    # Both new branches add independent tables without prior-table foreign keys.
    # Stamp their common parent in a disposable schema; this is not a claim
    # about executing the complete historical migration chain from an empty DB.
    MigrationContext.configure(connection).stamp(script, "v81_drop_retired_entitlements")
    connection.commit()
    _upgrade_feature_branch(connection, existing_head)
    if existing_head == "kp1_knowledge_publications":
        connection.execute(
            text(
                "INSERT INTO knowledge_publications "
                "(id, account_id, domain, created_by, current_revision, status, owned_links) "
                "VALUES ('retained-publication', 'account', 'domains/test', 'reviewer@example.org', "
                "1, 'draft', '{}')"
            )
        )
        table, identity = "knowledge_publications", "retained-publication"
    else:
        connection.execute(
            text(
                "INSERT INTO metagen_runs (id, user_id, selection, options) "
                "VALUES ('retained-generation', 'reviewer@example.org', '{}', '{}')"
            )
        )
        table, identity = "metagen_runs", "retained-generation"
    connection.commit()
    script = _upgrade_feature_branch(connection, "head")
    assert script.get_heads() == ["kp2_merge_metagen_publications"]
    assert MigrationContext.configure(connection).get_current_heads() == (
        "kp2_merge_metagen_publications",
    )
    assert {"knowledge_publications", "metagen_runs"} <= set(inspect(connection).get_table_names())
    assert (
        connection.execute(
            text(f"SELECT count(*) FROM {table} WHERE id = :id"), {"id": identity}
        ).scalar()
        == 1
    )
    connection.commit()
    # Repeating the upgrade does not replay either table-creation migration.
    _upgrade_feature_branch(connection, "head")
    assert (
        connection.execute(
            text(f"SELECT count(*) FROM {table} WHERE id = :id"), {"id": identity}
        ).scalar()
        == 1
    )
