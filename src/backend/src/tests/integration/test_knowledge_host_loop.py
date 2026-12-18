"""Actual job main, real DB/authorization/composer, with host-loop ownership.

The Lakebase transport uses an owned file SQLite database copied from fixture
rows; the schema marker represents its current model schema. Separate tests
cover real Alembic upgrades. Only Workspace and database transport change.
"""

import asyncio
import threading
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import create_engine, event, text, update
from sqlalchemy.orm import Session

from src.common.database import Base
from src.db_models.assets import AssetDb
from src.db_models.knowledge_publications import KnowledgePublicationDb, KnowledgePublicationEventDb
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo
from src.tests.knowledge_service_fixtures import config_for, create_confirm, queue
from src.tests.knowledge_service_fixtures import service_context as service_context
from src.workflows.knowledge_page_sync import knowledge_page_sync as worker


@pytest.mark.parametrize("mode", ["indirect", "manual", "direct"])
@pytest.mark.parametrize("host_loop", [False, True])
@pytest.mark.parametrize("refused", [False, True])
def test_job_main_owns_sync_lifecycle_with_or_without_host_loop(
    service_context, monkeypatch, tmp_path, mode, host_loop, refused
):
    from databricks import sdk

    from src.common import config as app_config
    from src.workflows.compliance_checks import compliance_checks as bootstrap

    ctx = service_context
    config = config_for(ctx)
    config["delivery_modes"] = [mode]
    record = create_confirm(ctx, config)
    queue(ctx, record)
    url = "sqlite:///" + str(tmp_path / "job.sqlite")
    seed = create_engine(url)
    Base.metadata.create_all(seed)
    with seed.begin() as conn:
        for table in Base.metadata.sorted_tables:
            rows = [dict(row) for row in ctx.db.execute(table.select()).mappings()]
            if rows:
                conn.execute(table.insert(), rows)
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(64) PRIMARY KEY)"))
        conn.execute(text("INSERT INTO alembic_version VALUES ('kp2_merge_metagen_publications')"))
        if refused:
            conn.execute(
                update(AssetDb)
                .where(AssetDb.id == UUID(ctx.asset_id))
                .values(properties={"publication_content_classification": "restricted"})
            )
    seed.dispose()
    parent_thread = threading.get_ident()
    calls = []
    engines = []

    def observe(name):
        def record_event(*args, **kwargs):
            calls.append((name, threading.get_ident()))

        return record_event

    def workspace_client(**kwargs):
        calls.append(("client", threading.get_ident()))
        return ctx.sp

    def database_transport(**kwargs):
        calls.append(("engine", threading.get_ident()))
        engine = create_engine(url)
        for name in ("connect", "checkout", "checkin", "commit", "rollback", "engine_disposed"):
            event.listen(engine, name, observe(name))
        engines.append(engine)
        return engine

    def session_transaction(session, transaction):
        if engines and session.bind is engines[0]:
            calls.append(("session_transaction", threading.get_ident()))

    event.listen(Session, "after_transaction_create", session_transaction)
    monkeypatch.setattr(sdk, "WorkspaceClient", workspace_client)
    monkeypatch.setattr(bootstrap, "create_engine_from_params", database_transport)
    # Register restoration for real runtime initialization's process settings.
    monkeypatch.setattr(app_config, "_settings", app_config._settings)
    monkeypatch.setattr(app_config, "_config_manager", app_config._config_manager)
    monkeypatch.setenv("DATABRICKS_HOST", ctx.sp.config.host)
    monkeypatch.setenv("DATABRICKS_WAREHOUSE_ID", "")
    monkeypatch.setenv("APP_AUDIT_LOG_DIR", str(tmp_path))
    argv = [
        "--publication_id",
        record["id"],
        "--backend_source_path",
        str(Path(__file__).resolve().parents[3]),
        "--lakebase_instance_name",
        "fixture",
        "--postgres_host",
        "fixture.invalid",
        "--postgres_db",
        "fixture",
    ]

    async def host():
        worker.main(argv)

    try:
        if refused:
            with pytest.raises(RuntimeError, match="did not complete"):
                asyncio.run(host()) if host_loop else worker.main(argv)
        else:
            asyncio.run(host()) if host_loop else worker.main(argv)
    finally:
        event.remove(Session, "after_transaction_create", session_transaction)
    threads = {ident for _, ident in calls}
    assert len(threads) == 1
    assert (parent_thread not in threads) is host_loop
    assert {name for name, _ in calls} >= {
        "client",
        "engine",
        "connect",
        "checkout",
        "checkin",
        "session_transaction",
        "commit",
        "rollback",
        "engine_disposed",
    }
    assert sum(name == "engine_disposed" for name, _ in calls) == 1
    assert sum(name == "checkout" for name, _ in calls) == sum(
        name == "checkin" for name, _ in calls
    )
    verify = create_engine(url)
    try:
        with Session(verify) as db:
            row = db.get(KnowledgePublicationDb, record["id"])
            revision = repo.revision(db, row)
            assert (
                row.status
                == revision.status
                == (
                    "failed"
                    if refused
                    else {"indirect": "exported", "manual": "awaiting_ack", "direct": "succeeded"}[
                        mode
                    ]
                )
            )
            if not refused:
                assert revision.checkpoint["modes"][mode]["status"] == row.status
            else:
                failure = (
                    db.query(KnowledgePublicationEventDb)
                    .filter_by(publication_id=row.id, action="execution_failed")
                    .one()
                )
                assert failure.details["exception_class"] == "HTTPException"
                assert failure.details["stage"] == "validation"
                assert failure.details["failure_frames"]
                assert "Reviewed governed source text" not in str(failure.details)
    finally:
        verify.dispose()
    assert len(ctx.transport.writes) == (1 if mode == "direct" and not refused else 0)
