"""Unit tests for MetadataGenerationManager (Generation Runs + ingest).

Runs against the in-memory ``db_session``; the Jobs API and the SQL warehouse
are mocked. Covers: launching the job, the active-run limit, status refresh
from the Jobs API, idempotent ingest with fill-gaps filtering, supersession of
older pending suggestions, cancel and delete rules.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from databricks.sdk.service.sql import StatementState

from src.controller.metadata_generation_manager import (
    WORKFLOW_ID,
    ActiveRunLimitError,
    JobNotEnabledError,
    MetadataGenerationManager,
    OverlappingRunError,
    selection_to_table_names,
)
from src.db_models.metadata_generation import DescriptionSuggestionDb
from src.db_models.workflow_installations import WorkflowInstallationDb
from src.models.metadata_generation import SelectionItem, StartRunRequest

RESULT_COLUMNS = ["object_type", "table_fqn", "column_name", "base_text", "proposed_text"]


def _settings():
    return SimpleNamespace(
        LLM_ENABLED=True,
        LLM_ENDPOINT="my-endpoint",
        DATABRICKS_CATALOG="app_ontos",
        DATABRICKS_SCHEMA="app_ontos",
        DATABRICKS_WAREHOUSE_ID="wh-1",
        DATABRICKS_VOLUME=None,
    )


class FakeUserUC:
    """The caller's own (OBO) UC client: sees exactly ``tables`` (``cat.sch.tbl``) and their parents."""

    def __init__(self, tables):
        from databricks.sdk.errors import NotFound

        self.visible = {t.lower() for t in tables}
        visible = self.visible

        def _schemas_of(catalog):
            return sorted({t.split(".")[1] for t in visible if t.split(".")[0] == catalog.lower()})

        def get_table(full_name):
            if full_name.lower() not in visible:
                raise NotFound(f"Table {full_name} not found")
            return SimpleNamespace(full_name=full_name)

        def get_schema(full_name):
            catalog, schema = full_name.lower().split(".")
            if schema not in _schemas_of(catalog):
                raise NotFound(f"Schema {full_name} not found")
            return SimpleNamespace(full_name=full_name)

        def get_catalog(name):
            if not _schemas_of(name):
                raise NotFound(f"Catalog {name} not found")
            return SimpleNamespace(name=name)

        def list_tables(catalog_name, schema_name):
            prefix = f"{catalog_name}.{schema_name}.".lower()
            return [SimpleNamespace(name=t[len(prefix):]) for t in sorted(visible) if t.startswith(prefix)]

        self.tables = SimpleNamespace(get=get_table, list=list_tables)
        self.schemas = SimpleNamespace(
            get=get_schema, list=lambda catalog_name: [SimpleNamespace(name=n) for n in _schemas_of(catalog_name)],
        )
        self.catalogs = SimpleNamespace(get=get_catalog)


# What the test user can read; the results the tests ingest are for these tables
USER_UC = FakeUserUC([
    "main.sales.orders", "main.sales.order", "main.hr.people", "main.sales_eu.orders",
])


def _ws_returning(rows):
    """Workspace client whose statement execution returns ``rows`` in one chunk."""
    ws = MagicMock()
    ws.statement_execution.execute_statement.return_value = SimpleNamespace(
        statement_id="st-1",
        status=SimpleNamespace(state=StatementState.SUCCEEDED, error=None),
        manifest=SimpleNamespace(
            schema=SimpleNamespace(columns=[SimpleNamespace(name=c) for c in RESULT_COLUMNS]),
            total_chunk_count=1,
        ),
        result=SimpleNamespace(data_array=rows),
    )
    return ws


def _jobs(job_run_id=111):
    jobs = MagicMock()
    jobs.run_job.return_value = job_run_id
    jobs.get_job_parameter_names.return_value = None  # definition unknown: launch
    return jobs


class SyncExecutor:
    """Runs submitted work immediately, so background ingests are deterministic."""

    def submit(self, fn, *args, **kwargs):
        fn(*args, **kwargs)


def _manager(jobs=None, ws=None):
    return MetadataGenerationManager(
        settings=_settings(),
        jobs_manager=jobs or _jobs(),
        # A bare mock lists no tables, so the table limit passes
        workspace_client_factory=lambda: ws if ws is not None else MagicMock(),
        ingest_executor=SyncExecutor(),
    )


@pytest.fixture(autouse=True)
def all_tables_writable(monkeypatch):
    """The pre-flight writability check is covered in test_metadata_generation_settings.py."""
    monkeypatch.setattr(MetadataGenerationManager, "_unwritable_tables", lambda self, fqns, **kwargs: {})


@pytest.fixture(autouse=True)
def rollback_keeps_fixture_data(db_session, monkeypatch):
    """A real Session.rollback() would discard the harness's outer transaction
    (and every row the test created); record calls instead."""
    rollback = MagicMock()
    monkeypatch.setattr(db_session, "rollback", rollback)
    return rollback


@pytest.fixture(autouse=True)
def background_session(db_session, monkeypatch):
    """Background ingests open their own session; hand them the test session."""
    session = MagicMock(wraps=db_session)
    session.close = MagicMock()
    monkeypatch.setattr("src.common.database.get_session_factory", lambda: (lambda: session))
    return session


def _created_ago(db_session, run, minutes):
    """Order runs explicitly (SQLite's second-resolution timestamps would tie)."""
    from datetime import datetime, timedelta, timezone

    db_session.query(type(run)).filter_by(id=run.id).update(
        {"created_at": datetime.now(timezone.utc) - timedelta(minutes=minutes)}, synchronize_session=False
    )
    db_session.commit()
    db_session.refresh(run)


def _backdate(db_session, run, **delta):
    from datetime import datetime, timedelta, timezone

    db_session.query(type(run)).filter_by(id=run.id).update(
        {"updated_at": datetime.now(timezone.utc) - timedelta(**delta)}, synchronize_session=False
    )
    db_session.commit()
    db_session.refresh(run)


def _request(**kwargs):
    return StartRunRequest(selection=[SelectionItem(type="schema", fqn="main.sales")], **kwargs)


@pytest.fixture
def installation(db_session):
    inst = WorkflowInstallationDb(workflow_id=WORKFLOW_ID, name="Metadata Generation", job_id=42)
    db_session.add(inst)
    db_session.flush()
    return inst


def test_selection_to_table_names_validates_depth():
    assert selection_to_table_names([
        {"type": "catalog", "fqn": "main"},
        {"type": "schema", "fqn": "main.sales"},
        {"type": "table", "fqn": "main.sales.orders"},
    ]) == ["main", "main.sales", "main.sales.orders"]
    with pytest.raises(ValueError):
        selection_to_table_names([{"type": "table", "fqn": "main.sales"}])


def test_registers_poller_handler():
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    jobs.register_run_terminated_handler.assert_called_once_with(WORKFLOW_ID, manager.handle_job_terminated)
    jobs.register_poll_cycle_handler.assert_called_once_with(manager.sweep_active_runs)


def test_start_run_launches_job_with_app_schema_and_default_model(db_session, installation):
    jobs = _jobs(job_run_id=777)
    run = _manager(jobs=jobs).start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request(comment_style="concise"))

    assert run.status == "running"
    assert run.job_run_id == "777"
    assert run.options["model"] == "my-endpoint"
    assert run.options["allow_data"] is False
    params = jobs.run_job.call_args.kwargs["job_parameters"]
    assert params["ontos_run_id"] == run.id
    # Exactly the caller's tables, not the schema the app's service principal would expand
    assert params["table_names"] == '["main.sales.order","main.sales.orders"]'
    assert params["output_catalog"] == "app_ontos"
    assert params["comment_style"] == "concise"
    assert params["allow_data"] == "false"
    assert jobs.run_job.call_args.kwargs["job_id"] == 42


def test_start_run_requires_installed_job(db_session):
    with pytest.raises(JobNotEnabledError):
        _manager().start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())


def test_start_run_limits_active_runs_per_user(db_session, installation):
    manager = _manager()
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    with pytest.raises(ActiveRunLimitError):
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    # Another user is not blocked (on objects no active run covers)
    other = StartRunRequest(selection=[SelectionItem(type="schema", fqn="main.hr")])
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="b@x.com", request=other)


def test_start_run_marks_run_failed_when_job_launch_fails(db_session, installation):
    jobs = _jobs()
    jobs.run_job.side_effect = RuntimeError("boom")
    manager = _manager(jobs=jobs)
    with pytest.raises(RuntimeError):
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run = manager.list_runs(db_session, "a@x.com")[0]
    assert run.status == "failed"
    assert run.error == "Failed to start the background job"


def test_refresh_ingests_on_success_with_fill_gaps_filter(db_session, installation):
    ws = _ws_returning([
        ["table", "main.sales.orders", None, None, "Customer orders."],
        ["column", "main.sales.orders", "id", None, "Order id."],
        # Already described: skipped unless regenerate_existing
        ["column", "main.sales.orders", "amount", "Total amount", "Order amount."],
        # Empty proposal: skipped
        ["column", "main.sales.orders", "note", None, "  "],
    ])
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    jobs.get_job_status.return_value = {"life_cycle_state": "RUNNING", "result_state": None}
    assert manager.refresh_run(db_session, run).status == "running"

    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}
    run = manager.refresh_run(db_session, run)

    assert run.status == "completed"
    assert run.suggestion_count == 2
    suggestions = manager.list_suggestions(db_session, run.id)
    assert [(s.object_type, s.column_name) for s in suggestions] == [("table", None), ("column", "id")]
    assert all(s.status == "pending" for s in suggestions)
    sql_kwargs = ws.statement_execution.execute_statement.call_args.kwargs
    assert "`app_ontos`.`app_ontos`.`metagen_results`" in sql_kwargs["statement"]
    assert sql_kwargs["parameters"][0].value == run.id


def test_regenerate_existing_keeps_described_objects(db_session, installation):
    ws = _ws_returning([["column", "main.sales.orders", "amount", "Total amount", "Order amount."]])
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request(regenerate_existing=True))
    manager.ingest_results(db_session, run)

    [sug] = manager.list_suggestions(db_session, run.id)
    assert sug.base_text == "Total amount"
    assert sug.proposed_text == "Order amount."


def test_ingest_is_idempotent(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Customer orders."]])
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, run)
    manager.ingest_results(db_session, run)

    assert manager.count_suggestions(db_session, run.id) == 1
    assert ws.statement_execution.execute_statement.call_count == 1


def test_newer_run_supersedes_older_pending_suggestions(db_session, installation):
    rows = [["table", "main.sales.orders", None, None, "Customer orders."]]
    manager = _manager(ws=_ws_returning(rows))
    first = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    _created_ago(db_session, first, minutes=10)
    manager.ingest_results(db_session, first)
    second = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, second)

    assert manager.counts(db_session, first.id) == {"superseded": 1}
    assert manager.counts(db_session, second.id) == {"pending": 1}


def test_poller_handler_marks_failed_and_cancelled(db_session, installation):
    jobs = _jobs(job_run_id=900)
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.handle_job_terminated(db_session, 900, "FAILED")
    assert run.status == "failed"
    assert "FAILED" in run.error

    jobs.run_job.return_value = 901
    run2 = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.handle_job_terminated(db_session, 901, "CANCELED")
    assert run2.status == "cancelled"
    # Unknown job runs are ignored
    manager.handle_job_terminated(db_session, 12345, "SUCCESS")


def test_ingest_failure_marks_run_failed(db_session, installation):
    ws = MagicMock()
    ws.statement_execution.execute_statement.side_effect = RuntimeError("warehouse down")
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    # Transient failures leave the successful run retryable...
    for attempt in (1, 2):
        manager.ingest_results(db_session, run)
        assert (run.status, run.ingest_attempts, run.error) == ("running", attempt, None)
        manager.ingest_results(db_session, run)  # within the retry delay: skipped
        assert run.ingest_attempts == attempt
        _backdate(db_session, run, minutes=5)
    # ...until the attempts are used up
    manager.ingest_results(db_session, run)
    assert run.status == "failed"
    assert run.error == "Failed to read the generated descriptions"
    assert ws.statement_execution.execute_statement.call_count == 3


def test_ingest_retry_succeeds_after_transient_failure(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    good = ws.statement_execution.execute_statement.return_value
    ws.statement_execution.execute_statement.side_effect = [RuntimeError("warehouse throttled"), good]
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}

    manager.refresh_run(db_session, run)
    assert run.status == "running"
    manager.refresh_run(db_session, run)  # too soon: backing off
    assert ws.statement_execution.execute_statement.call_count == 1
    _backdate(db_session, run, minutes=2)
    manager.refresh_run(db_session, run)  # the next poll after the delay retries
    assert (run.status, run.suggestion_count) == ("completed", 1)


def test_cancel_and_delete_rules(db_session, installation):
    jobs = _jobs(job_run_id=555)
    manager = _manager(jobs=jobs, ws=_ws_returning([["table", "main.sales.orders", None, None, "Orders."]]))
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    with pytest.raises(ValueError):
        manager.delete_run(db_session, run)

    manager.cancel_run(db_session, run)
    jobs.cancel_run.assert_called_once_with(555)
    assert run.status == "cancelled"
    with pytest.raises(ValueError):
        manager.cancel_run(db_session, run)

    manager.delete_run(db_session, run)
    assert manager.get_run(db_session, run.id) is None


def test_delete_blocked_while_suggestions_in_open_review(db_session, installation):
    manager = _manager(ws=_ws_returning([["table", "main.sales.orders", None, None, "Orders."]]))
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, run)
    sug = db_session.query(DescriptionSuggestionDb).filter_by(run_id=run.id).one()
    sug.review_request_id = "review-1"
    db_session.flush()

    with pytest.raises(ValueError, match="open review"):
        manager.delete_run(db_session, run)


def test_jobs_manager_run_terminated_handler_dispatch():
    from src.controller.jobs_manager import JobsManager

    jobs = JobsManager(db=MagicMock(), ws_client=MagicMock())
    handler = MagicMock()
    jobs.register_run_terminated_handler(WORKFLOW_ID, handler)
    db = MagicMock()

    jobs._notify_run_terminated(WORKFLOW_ID, 5, "SUCCESS", db)
    handler.assert_called_once_with(db, 5, "SUCCESS")

    # Other workflows are ignored; a failing handler is contained
    jobs._notify_run_terminated("other", 6, "SUCCESS", db)
    handler.side_effect = RuntimeError("boom")
    jobs._notify_run_terminated(WORKFLOW_ID, 7, "FAILED", db)
    db.rollback.assert_called_once()


def test_start_run_rejects_malformed_selection_before_job_check(db_session):
    bad = StartRunRequest(selection=[SelectionItem(type="table", fqn="main.sales")])
    with pytest.raises(ValueError, match="not a valid table"):
        _manager().start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=bad)


def test_output_schema_follows_app_volume(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    manager._settings.DATABRICKS_VOLUME = "/Volumes/prod_cat/prod_schema/app_files"
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    params = jobs.run_job.call_args.kwargs["job_parameters"]
    assert (params["output_catalog"], params["output_schema"]) == ("prod_cat", "prod_schema")


def test_output_schema_ignores_local_volume_path(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    manager._settings.DATABRICKS_VOLUME = "/tmp/ontos-volume"
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    params = jobs.run_job.call_args.kwargs["job_parameters"]
    assert (params["output_catalog"], params["output_schema"]) == ("app_ontos", "app_ontos")


def _statement(state, rows=None, chunks=1, error=None):
    return SimpleNamespace(
        statement_id="st-1",
        status=SimpleNamespace(state=state, error=SimpleNamespace(message=error) if error else None),
        manifest=SimpleNamespace(
            schema=SimpleNamespace(columns=[SimpleNamespace(name=c) for c in RESULT_COLUMNS]),
            total_chunk_count=chunks,
        ),
        result=SimpleNamespace(data_array=rows or []),
    )


def test_ingest_skips_when_another_worker_holds_the_claim(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.status = "ingesting"  # claimed by the other poller moments ago
    db_session.commit()

    assert manager.ingest_results(db_session, run) == 0
    ws.statement_execution.execute_statement.assert_not_called()
    assert run.status == "ingesting"


def test_stale_ingest_claim_is_taken_over(db_session, installation):
    from datetime import datetime, timedelta, timezone

    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.status = "ingesting"
    db_session.commit()
    db_session.query(type(run)).filter_by(id=run.id).update(
        {"updated_at": datetime.now(timezone.utc) - timedelta(hours=1)}, synchronize_session=False
    )
    db_session.commit()

    assert manager.ingest_results(db_session, run) == 1
    assert run.status == "completed"


def test_start_run_rejects_selection_overlapping_an_active_run(db_session, installation):
    manager = _manager()
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())  # main.sales
    overlapping = StartRunRequest(selection=[SelectionItem(type="table", fqn="main.sales.orders")])
    with pytest.raises(OverlappingRunError) as exc_info:
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="b@x.com", request=overlapping)
    # Another user's run isn't named: only the caller's own object is
    assert exc_info.value.code == "metadata_generation_overlapping_run"
    assert exc_info.value.params == {"fqn": "main.sales.orders"}
    # A disjoint selection is fine; a name sharing only a prefix is not an overlap
    disjoint = StartRunRequest(selection=[SelectionItem(type="schema", fqn="main.sales_eu")])
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="b@x.com", request=disjoint)


def test_selections_overlap():
    from src.controller.metadata_generation_manager import selections_overlap

    assert selections_overlap("main", "main.sales.orders")
    assert selections_overlap("Main.Sales", "main.sales")
    assert not selections_overlap("main.sales", "main.sales_eu")
    assert not selections_overlap("main.sales.orders", "main.sales.order")


def test_fetch_results_polls_until_succeeded(db_session, installation, monkeypatch):
    monkeypatch.setattr("src.controller.metadata_generation_manager.time.sleep", lambda s: None)
    ws = MagicMock()
    ws.statement_execution.execute_statement.return_value = _statement(StatementState.PENDING)
    ws.statement_execution.get_statement.side_effect = [
        _statement(StatementState.RUNNING),
        _statement(StatementState.SUCCEEDED, rows=[["table", "main.sales.orders", None, None, "Orders."]]),
    ]
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    assert manager.ingest_results(db_session, run) == 1
    assert ws.statement_execution.get_statement.call_count == 2


def test_fetch_results_failed_statement_fails_run(db_session, installation):
    ws = MagicMock()
    ws.statement_execution.execute_statement.return_value = _statement(StatementState.FAILED, error="TABLE_OR_VIEW_NOT_FOUND")
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    manager.ingest_results(db_session, run)
    assert (run.status, run.ingest_attempts) == ("running", 1)  # retried on the next refresh
    assert manager.count_suggestions(db_session, run.id) == 0


def test_fetch_results_reads_all_chunks(db_session, installation):
    ws = MagicMock()
    ws.statement_execution.execute_statement.return_value = _statement(
        StatementState.SUCCEEDED, rows=[["table", "main.sales.orders", None, None, "Orders."]], chunks=3,
    )
    ws.statement_execution.get_statement_result_chunk_n.side_effect = [
        SimpleNamespace(data_array=[["column", "main.sales.orders", "id", None, "Order id."]]),
        SimpleNamespace(data_array=[["column", "main.sales.orders", "amount", None, "Amount."]]),
    ]
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    assert manager.ingest_results(db_session, run) == 3
    indexes = [c.args[1] for c in ws.statement_execution.get_statement_result_chunk_n.call_args_list]
    assert indexes == [1, 2]


def test_refresh_fails_skipped_run_with_life_cycle_state(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.get_job_status.return_value = {"life_cycle_state": "SKIPPED", "result_state": None}

    manager.refresh_run(db_session, run)
    assert run.status == "failed"
    assert "SKIPPED" in run.error


def test_store_failure_rolls_back_partial_suggestions(db_session, installation, monkeypatch):
    ws = _ws_returning([
        ["table", "main.sales.orders", None, None, "Orders."],
        ["column", "main.sales.orders", "id", None, "Order id."],
    ])
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    # Row left behind by an interrupted earlier attempt
    db_session.add(DescriptionSuggestionDb(
        run_id=run.id, object_type="table", table_fqn="main.sales.orders", proposed_text="Earlier.",
    ))
    db_session.commit()

    def boom(*args, **kwargs):
        raise RuntimeError("db hiccup")

    # Fails after the old rows were deleted and the new ones added
    monkeypatch.setattr(
        "src.controller.metadata_generation_manager.metagen_suggestions_repo.supersede_pending_for_targets", boom,
    )
    assert manager.ingest_results(db_session, run) == 0

    assert (run.status, run.ingest_attempts) == ("running", 1)
    rows = manager.list_suggestions(db_session, run.id)
    assert [r.proposed_text for r in rows] == ["Earlier."]  # nothing half-written, nothing lost
    assert manager.list_runs(db_session, "a@x.com")[0].id == run.id  # session still usable


def test_start_run_recovers_abandoned_ingest_before_applying_limits(db_session, installation):
    from datetime import datetime, timedelta, timezone

    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    stuck = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    # The worker that claimed the ingest died an hour ago; the poller already notified
    stuck.status = "ingesting"
    db_session.commit()
    db_session.query(type(stuck)).filter_by(id=stuck.id).update(
        {"updated_at": datetime.now(timezone.utc) - timedelta(hours=1)}, synchronize_session=False
    )
    db_session.commit()
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}

    # Same user, same objects: neither the per-user limit nor the overlap check blocks
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    db_session.refresh(stuck)
    assert stuck.status == "completed"
    assert stuck.suggestion_count == 1


def test_ingest_reads_results_from_app_volume_schema(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    manager = _manager(ws=ws)
    manager._settings.DATABRICKS_VOLUME = "/Volumes/prod_cat/prod_schema/app_files"
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, run)

    statement = ws.statement_execution.execute_statement.call_args.kwargs["statement"]
    assert "`prod_cat`.`prod_schema`.`metagen_results`" in statement


def test_refresh_can_defer_ingest(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}
    deferred = []

    manager.refresh_run(db_session, run, defer_ingest=deferred.append)
    assert deferred == [run.id]
    assert run.status == "running"
    ws.statement_execution.execute_statement.assert_not_called()

    # Failures are still finished inline
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "FAILED"}
    manager.refresh_run(db_session, run, defer_ingest=deferred.append)
    assert run.status == "failed" and deferred == [run.id]


def test_refresh_skips_jobs_api_while_ingest_claim_is_fresh(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.status = "ingesting"
    db_session.commit()

    manager.refresh_run(db_session, run)
    jobs.get_job_status.assert_not_called()


def test_ingest_run_by_id_uses_its_own_session(db_session, installation, monkeypatch):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    session = MagicMock(wraps=db_session)
    session.close = MagicMock()
    monkeypatch.setattr("src.common.database.get_session_factory", lambda: (lambda: session))

    manager.ingest_run_by_id(run.id)
    assert run.status == "completed"
    session.close.assert_called_once()


def test_suggestions_in_review_are_not_superseded(db_session, installation):
    rows = [["table", "main.sales.orders", None, None, "Orders."]]
    manager = _manager(ws=_ws_returning(rows))
    first = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, first)
    db_session.query(DescriptionSuggestionDb).filter_by(run_id=first.id).update({"review_request_id": "r1"})
    db_session.commit()

    second = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, second)
    assert manager.counts(db_session, first.id) == {"pending": 1}


def test_supersede_matches_columns_exactly(db_session, installation):
    first_rows = [["column", "main.sales.orders", "id", None, "Order id."]]
    manager = _manager(ws=_ws_returning(first_rows))
    first = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, first)

    manager._ws_factory = lambda: _ws_returning([["column", "main.sales.orders", "amount", None, "Amount."]])
    second = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, second)
    assert manager.counts(db_session, first.id) == {"pending": 1}


def test_refresh_polls_jobs_api_when_ingest_claim_is_stale(db_session, installation):
    from datetime import datetime, timedelta, timezone

    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.status = "ingesting"
    db_session.commit()
    db_session.query(type(run)).filter_by(id=run.id).update(
        {"updated_at": datetime.now(timezone.utc) - timedelta(hours=1)}, synchronize_session=False
    )
    db_session.commit()
    db_session.refresh(run)
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}

    manager.refresh_run(db_session, run)
    jobs.get_job_status.assert_called_once()
    assert run.status == "completed"


@pytest.mark.parametrize("case", ["ingest_raises", "run_missing"])
def test_ingest_run_by_id_always_closes_its_session(db_session, installation, monkeypatch, case):
    manager = _manager()
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    session = MagicMock(wraps=db_session)
    session.close = MagicMock()
    monkeypatch.setattr("src.common.database.get_session_factory", lambda: (lambda: session))
    ingest = MagicMock(side_effect=RuntimeError("boom"))
    monkeypatch.setattr(manager, "ingest_results", ingest)

    manager.ingest_run_by_id(run.id if case == "ingest_raises" else "missing")  # never raises
    session.close.assert_called_once()
    assert ingest.called is (case == "ingest_raises")


def test_start_run_defers_finished_runs_and_does_not_count_them(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    finished = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}
    deferred = []

    # Same user, same objects: the finished run doesn't block, and isn't ingested inline
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request(), defer_ingest=deferred.append)
    assert deferred == [finished.id]
    ws.statement_execution.execute_statement.assert_not_called()


def test_orphaned_pending_run_is_failed_after_timeout(db_session, installation):
    from datetime import datetime, timedelta, timezone

    jobs = _jobs()
    jobs.run_job.side_effect = SystemExit  # process died between commit and launch
    manager = _manager(jobs=jobs)
    with pytest.raises(SystemExit):
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    orphan = manager.list_runs(db_session, "a@x.com")[0]
    assert (orphan.status, orphan.job_run_id) == ("pending", None)

    # Fresh: still pending (the launch may be in progress)
    manager.refresh_run(db_session, orphan)
    assert orphan.status == "pending"

    db_session.query(type(orphan)).filter_by(id=orphan.id).update(
        {"created_at": datetime.now(timezone.utc) - timedelta(hours=1)}, synchronize_session=False
    )
    db_session.commit()
    db_session.refresh(orphan)
    jobs.run_job.side_effect = None
    jobs.run_job.return_value = 5
    # The next start finds and fails the orphan instead of being blocked by it
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    db_session.refresh(orphan)
    assert orphan.status == "failed"
    assert orphan.error == "The background job was never started"


def test_failed_refresh_rolls_back_before_start_continues(db_session, installation, monkeypatch):
    manager = _manager()
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    # Not wrapping the real rollback: under the test harness it would undo the fixture's data
    rollback = MagicMock()
    monkeypatch.setattr(db_session, "rollback", rollback)
    monkeypatch.setattr(manager, "refresh_run", MagicMock(side_effect=RuntimeError("jobs api down")))

    other = StartRunRequest(selection=[SelectionItem(type="schema", fqn="main.hr")])
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="b@x.com", request=other)
    rollback.assert_called_once()


def test_poll_cycle_sweep_retries_a_failed_ingest(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    good = ws.statement_execution.execute_statement.return_value
    ws.statement_execution.execute_statement.side_effect = [RuntimeError("warehouse throttled"), good]
    jobs = _jobs(job_run_id=321)
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}

    manager.handle_job_terminated(db_session, 321, "SUCCESS")  # the one-off notification fails
    db_session.refresh(run)
    assert run.status == "running"
    _backdate(db_session, run, minutes=2)
    sweep = jobs.register_poll_cycle_handler.call_args.args[0]
    sweep(db_session)  # next poller cycle, past the retry delay
    db_session.refresh(run)
    assert run.status == "completed"


def test_poller_success_ingests_on_the_executor_not_inline(db_session, installation):
    submitted = []
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    jobs = _jobs(job_run_id=444)
    manager = MetadataGenerationManager(
        settings=_settings(), jobs_manager=jobs, workspace_client_factory=lambda: ws,
        ingest_executor=SimpleNamespace(submit=lambda fn, *a: submitted.append((fn, a))),
    )
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    manager.handle_job_terminated(db_session, 444, "SUCCESS")
    assert submitted == [(manager._run_queued_ingest, (run.id,))]
    ws.statement_execution.execute_statement.assert_not_called()


def test_cancelled_run_stays_cancelled_when_job_later_terminates(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    jobs = _jobs(job_run_id=900)
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.cancel_run(db_session, run)

    for state in ("SUCCESS", "FAILED"):
        manager.handle_job_terminated(db_session, 900, state)
        assert run.status == "cancelled"
    ws.statement_execution.execute_statement.assert_not_called()


def test_retry_backoff_doubles_per_attempt(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.get_job_status.return_value = {"life_cycle_state": "RUNNING", "result_state": None}
    run.ingest_attempts = 2  # second retry waits 2 minutes
    db_session.commit()

    _backdate(db_session, run, seconds=90)
    manager.refresh_run(db_session, run)
    jobs.get_job_status.assert_not_called()
    _backdate(db_session, run, seconds=150)
    manager.refresh_run(db_session, run)
    jobs.get_job_status.assert_called_once()


def test_fetch_results_pages_through_large_runs(db_session, installation, monkeypatch):
    monkeypatch.setattr("src.controller.metadata_generation_manager.RESULTS_PAGE_SIZE", 2)
    ws = MagicMock()
    ws.statement_execution.execute_statement.side_effect = [
        _statement(StatementState.SUCCEEDED, rows=[
            ["table", "main.sales.orders", None, None, "Orders."],
            ["column", "main.sales.orders", "amount", None, "Amount."],
        ]),
        _statement(StatementState.SUCCEEDED, rows=[["column", "main.sales.orders", "id", None, "Order id."]]),
    ]
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    assert manager.ingest_results(db_session, run) == 3
    statements = [c.kwargs["statement"] for c in ws.statement_execution.execute_statement.call_args_list]
    assert "ORDER BY table_fqn, column_name NULLS FIRST LIMIT 2 OFFSET 0" in statements[0]
    assert statements[1].endswith("LIMIT 2 OFFSET 2")


def test_list_and_count_suggestions_filter_by_status(db_session, installation):
    rows = [
        ["table", "main.sales.orders", None, None, "Orders."],
        ["column", "main.sales.orders", "id", None, "Order id."],
    ]
    manager = _manager(ws=_ws_returning(rows))
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, run)
    db_session.query(DescriptionSuggestionDb).filter_by(run_id=run.id, column_name="id").update({"status": "rejected"})
    db_session.commit()

    pending = manager.list_suggestions(db_session, run.id, status="pending")
    assert [s.column_name for s in pending] == [None]
    assert manager.count_suggestions(db_session, run.id, status="pending") == 1
    assert manager.count_suggestions(db_session, run.id, status="rejected") == 1
    assert manager.count_suggestions(db_session, run.id) == 2
    assert [s.column_name for s in manager.list_suggestions(db_session, run.id, limit=1, skip=1)] == ["id"]


def test_failed_commit_is_rolled_back_and_counted(db_session, installation, monkeypatch):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    real_commit = db_session.commit
    calls = {"n": 0}

    def flaky_commit():
        calls["n"] += 1
        if calls["n"] == 2:  # the commit after storing the suggestions
            raise RuntimeError("connection reset")
        return real_commit()

    monkeypatch.setattr(db_session, "commit", flaky_commit)
    monkeypatch.setattr(db_session, "refresh", MagicMock())

    manager.ingest_results(db_session, run)
    db_session.rollback.assert_called_once()
    assert (run.status, run.ingest_attempts) == ("running", 1)


def test_run_with_unavailable_job_status_is_given_up_only_after_a_while(db_session, installation):
    from datetime import datetime, timedelta, timezone

    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.started_at = datetime.now(timezone.utc) - timedelta(hours=3)
    db_session.commit()
    jobs.get_job_status.return_value = None  # purged run id / Jobs API failing

    manager.refresh_run(db_session, run)
    assert run.status == "running" and run.status_unavailable_since is not None  # could be a blip

    # A successful read in between resets the clock
    jobs.get_job_status.return_value = {"life_cycle_state": "RUNNING", "result_state": None}
    manager.refresh_run(db_session, run)
    assert run.status_unavailable_since is None

    jobs.get_job_status.return_value = None
    manager.refresh_run(db_session, run)
    run.status_unavailable_since = datetime.now(timezone.utc) - timedelta(minutes=45)
    db_session.commit()
    manager.refresh_run(db_session, run)
    assert run.status == "failed"
    assert run.error == "The background job's status is unavailable"


def test_unavailable_status_after_job_success_keeps_ingesting(db_session, installation):
    from datetime import datetime, timedelta, timezone

    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.ingest_attempts = 1  # the job succeeded; one ingest attempt failed
    run.started_at = datetime.now(timezone.utc) - timedelta(hours=3)
    db_session.commit()
    _backdate(db_session, run, minutes=5)  # past the retry delay
    jobs.get_job_status.return_value = None

    manager.refresh_run(db_session, run)
    assert (run.status, run.suggestion_count) == ("completed", 1)


def test_unavailable_status_after_job_success_defers_from_requests(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.ingest_attempts = 1
    db_session.commit()
    _backdate(db_session, run, minutes=5)
    jobs.get_job_status.return_value = None
    deferred = []

    manager.refresh_run(db_session, run, defer_ingest=deferred.append)
    assert deferred == [run.id]
    assert run.status == "running"
    ws.statement_execution.execute_statement.assert_not_called()


def test_unavailable_status_on_stale_ingest_claim_ingests(db_session, installation):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    jobs = _jobs()
    manager = _manager(jobs=jobs, ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.status = "ingesting"  # claim abandoned, no failed attempt recorded
    db_session.commit()
    _backdate(db_session, run, hours=1)
    jobs.get_job_status.return_value = None

    manager.refresh_run(db_session, run)
    assert (run.status, run.suggestion_count) == ("completed", 1)
    assert run.status_unavailable_since is None


@pytest.mark.parametrize("started_ago,unavailable_for,expected", [
    ({"hours": 3}, {"minutes": 5}, "running"),       # brief outage on an old run
    ({"minutes": 30}, {"minutes": 45}, "running"),   # the job may still be running
    ({"hours": 3}, {"minutes": 45}, "failed"),
    (None, {"minutes": 45}, "failed"),               # no started_at: created_at decides
])
def test_give_up_needs_both_an_old_run_and_a_sustained_outage(
    db_session, installation, started_ago, unavailable_for, expected,
):
    from datetime import datetime, timedelta, timezone

    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    now = datetime.now(timezone.utc)
    if started_ago is None:
        run.started_at = None
        db_session.query(type(run)).filter_by(id=run.id).update(
            {"created_at": now - timedelta(hours=3)}, synchronize_session=False
        )
    else:
        run.started_at = now - timedelta(**started_ago)
    run.status_unavailable_since = now - timedelta(**unavailable_for)
    db_session.commit()
    db_session.refresh(run)
    jobs.get_job_status.return_value = None

    manager.refresh_run(db_session, run)
    assert run.status == expected


def test_deferrer_queues_each_run_once_until_it_finished():
    scheduled = []
    manager = _manager()
    defer = manager.make_deferrer(lambda fn, rid: scheduled.append((fn, rid)))

    defer("run-1")
    defer("run-1")  # poller, sweep and page polls racing
    defer("run-2")
    assert [rid for _, rid in scheduled] == ["run-1", "run-2"]

    fn, rid = scheduled[0]
    manager.ingest_run_by_id = MagicMock()
    fn(rid)  # the queued ingest ran
    defer("run-1")
    assert [rid for _, rid in scheduled] == ["run-1", "run-2", "run-1"]


def test_deferrer_releases_the_run_when_scheduling_fails():
    manager = _manager()

    def broken(fn, rid):
        raise RuntimeError("executor shut down")

    with pytest.raises(RuntimeError):
        manager.make_deferrer(broken)("run-1")
    scheduled = []
    manager.make_deferrer(lambda fn, rid: scheduled.append(rid))("run-1")
    assert scheduled == ["run-1"]


def test_cancel_is_rejected_while_results_are_loading(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.status = "ingesting"
    db_session.commit()

    with pytest.raises(ValueError, match="being loaded"):
        manager.cancel_run(db_session, run)
    jobs.cancel_run.assert_not_called()


def test_queued_marker_expires_when_its_task_never_ran(monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr("src.controller.metadata_generation_manager.time.monotonic", lambda: clock["now"])
    scheduled = []
    manager = _manager()
    defer = manager.make_deferrer(lambda fn, rid: scheduled.append(rid))

    defer("run-1")  # the request that deferred it then failed: the task never runs
    defer("run-1")
    assert scheduled == ["run-1"]
    clock["now"] += 16 * 60
    defer("run-1")
    assert scheduled == ["run-1", "run-1"]


def test_late_ingest_of_an_older_run_does_not_supersede_a_newer_run(db_session, installation):
    rows = [
        ["table", "main.sales.orders", None, None, "Orders."],
        ["column", "main.sales.orders", "id", None, "Order id."],
    ]
    manager = _manager(ws=_ws_returning(rows))
    older = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    _created_ago(db_session, older, minutes=10)
    older.status = "completed"  # its job finished; the ingest is still queued
    db_session.commit()
    newer = manager.start_run(
        db_session, user_workspace_client=USER_UC, user_id="a@x.com",
        request=StartRunRequest(selection=[SelectionItem(type="table", fqn="main.sales.orders")]),
    )
    manager._ws_factory = lambda: _ws_returning([["table", "main.sales.orders", None, None, "Newer orders."]])
    manager.ingest_results(db_session, newer)

    older.status = "running"
    db_session.commit()
    manager._ws_factory = lambda: _ws_returning(rows)
    manager.ingest_results(db_session, older)  # finishes last

    assert manager.counts(db_session, newer.id) == {"pending": 1}
    older_rows = {s.column_name: s.status for s in manager.list_suggestions(db_session, older.id)}
    assert older_rows == {None: "superseded", "id": "pending"}  # only what the newer run covered


def test_long_ingest_heartbeats_after_each_page(db_session, installation, monkeypatch):
    monkeypatch.setattr("src.controller.metadata_generation_manager.RESULTS_PAGE_SIZE", 1)
    ws = MagicMock()
    ws.statement_execution.execute_statement.side_effect = [
        _statement(StatementState.SUCCEEDED, rows=[["table", "main.sales.orders", None, None, "Orders."]]),
        _statement(StatementState.SUCCEEDED, rows=[]),
    ]
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    beats = []
    real_heartbeat = manager._heartbeat
    monkeypatch.setattr(manager, "_heartbeat", lambda db, r, claim=None: (beats.append(r.status), real_heartbeat(db, r, claim)))

    assert manager.ingest_results(db_session, run) == 1
    assert beats == ["ingesting", "ingesting"]


def test_heartbeat_refreshes_claim_and_queued_marker(db_session, installation, monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr("src.controller.metadata_generation_manager.time.monotonic", lambda: clock["now"])
    manager = _manager()
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.status = "ingesting"
    db_session.commit()
    _backdate(db_session, run, minutes=14)
    manager._queued_ingests[run.id] = 900.0

    manager._heartbeat(db_session, run)
    db_session.refresh(run)
    assert not manager._is_stale(run.updated_at)
    assert manager._queued_ingests[run.id] == 1000.0


def test_start_run_keeps_the_auto_submit_reviewer(db_session, installation):
    run = _manager().start_run(
        db_session, user_workspace_client=USER_UC, user_id="a@x.com",
        request=_request(auto_submit=True, reviewer_email="steward@x.com"),
    )
    assert run.options["auto_submit"] is True
    assert run.options["reviewer_email"] == "steward@x.com"


def test_start_run_rejects_auto_submitting_to_yourself(db_session, installation):
    jobs = _jobs()
    with pytest.raises(ValueError, match="your own"):
        _manager(jobs=jobs).start_run(
            db_session, user_workspace_client=USER_UC, user_id="a@x.com",
            request=_request(auto_submit=True, reviewer_email="A@x.com"),
        )
    jobs.run_job.assert_not_called()


# --- #1222 review (2026-12-16) -------------------------------------------------

def _code(error):
    return getattr(error, "code", None)


def test_a_table_the_caller_cannot_read_is_refused_before_the_job_starts(db_session, installation):
    # The job runs as the app's service principal; the caller has no grant on the table
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    secret = StartRunRequest(selection=[SelectionItem(type="table", fqn="secret.hr.salaries")])

    with pytest.raises(ValueError) as exc_info:
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=secret)

    assert _code(exc_info.value) == "metadata_generation_object_not_accessible"
    assert exc_info.value.params == {"fqn": "secret.hr.salaries", "type": "table"}
    jobs.run_job.assert_not_called()
    assert manager.list_runs(db_session, "a@x.com") == []


def test_a_schema_selection_keeps_only_the_results_the_caller_can_read(db_session, installation):
    # The service principal also sees main.sales.payroll; the caller doesn't
    ws = _ws_returning([
        ["table", "main.sales.orders", None, None, "Customer orders."],
        ["table", "main.sales.payroll", None, None, "Salaries per employee."],
        ["column", "main.sales.payroll", "salary", None, "Yearly salary."],
    ])
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    assert sorted(run.readable_tables) == ["main.sales.order", "main.sales.orders"]
    manager.ingest_results(db_session, run)

    stored = db_session.query(DescriptionSuggestionDb).filter_by(run_id=run.id).all()
    assert [(s.table_fqn, s.column_name) for s in stored] == [("main.sales.orders", None)]
    assert run.suggestion_count == 1


def test_a_selection_without_readable_tables_is_refused(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    empty = FakeUserUC(["main.sales.orders"])
    empty.tables = SimpleNamespace(get=empty.tables.get, list=lambda catalog_name, schema_name: [])

    with pytest.raises(ValueError) as exc_info:
        manager.start_run(db_session, user_workspace_client=empty, user_id="a@x.com", request=_request())

    assert _code(exc_info.value) == "metadata_generation_no_readable_tables"
    jobs.run_job.assert_not_called()


def test_start_run_refuses_when_llm_is_turned_off(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    manager._settings.LLM_ENABLED = False

    with pytest.raises(ValueError) as exc_info:
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    assert _code(exc_info.value) == "metadata_generation_llm_disabled"
    jobs.run_job.assert_not_called()
    assert manager.list_runs(db_session, "a@x.com") == []


def test_cancel_does_not_overwrite_a_run_the_ingest_completed_meanwhile(db_session, installation):
    from src.db_models.metadata_generation import MetadataGenerationRunDb

    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    # The route loaded the run as running; another session's ingest completes it now
    db_session.query(MetadataGenerationRunDb).filter_by(id=run.id).update(
        {"status": "completed", "suggestion_count": 1}, synchronize_session=False,
    )
    db_session.commit()
    from sqlalchemy.orm.attributes import set_committed_value
    set_committed_value(run, "status", "running")  # the route's copy, loaded before the ingest

    with pytest.raises(ValueError) as exc_info:
        manager.cancel_run(db_session, run)

    assert _code(exc_info.value) == "metadata_generation_run_finished"
    db_session.refresh(run)
    assert (run.status, run.suggestion_count) == ("completed", 1)


def test_cancel_of_a_job_that_already_ended_is_a_conflict_not_an_error(db_session, installation):
    from databricks.sdk.errors import InvalidParameterValue
    from src.db_models.metadata_generation import MetadataGenerationRunDb

    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    # The job ended and its run was completed; the Jobs API refuses the cancel
    db_session.query(MetadataGenerationRunDb).filter_by(id=run.id).update(
        {"status": "completed"}, synchronize_session=False,
    )
    db_session.commit()
    jobs.cancel_run.side_effect = InvalidParameterValue("Run 111 is already in a terminal state")

    with pytest.raises(ValueError) as exc_info:
        manager.cancel_run(db_session, run)

    assert getattr(exc_info.value, "status_code", None) == 409
    assert run.status == "completed"


def test_cancel_still_cancels_when_the_job_has_just_ended(db_session, installation):
    from databricks.sdk.errors import InvalidParameterValue

    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.cancel_run.side_effect = InvalidParameterValue("Run 111 is already in a terminal state")
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "FAILED"}

    manager.cancel_run(db_session, run)

    assert run.status == "cancelled"


def test_two_concurrent_starts_by_one_user_leave_one_run(db_session, installation, monkeypatch):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    first = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    _created_ago(db_session, first, 1)
    # The second start read the active runs before the first one existed
    real_refresh = manager._refresh_active_runs
    monkeypatch.setattr(
        manager, "_refresh_active_runs",
        lambda db, **kwargs: [r for r in real_refresh(db, **kwargs) if r.id != first.id],
    )
    other = StartRunRequest(selection=[SelectionItem(type="schema", fqn="main.hr")])

    with pytest.raises(ValueError) as exc_info:
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=other)

    assert _code(exc_info.value) == "metadata_generation_active_run_limit"
    assert [r.id for r in manager.list_runs(db_session, "a@x.com")] == [first.id]
    assert jobs.run_job.call_count == 1


def test_run_errors_and_progress_carry_codes(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    assert run.progress_code == "generating"

    manager.handle_job_terminated(db_session, 111, "TIMEDOUT")

    assert (run.status, run.error_code, run.error_params) == ("failed", "job_ended", {"state": "TIMEDOUT"})
    assert run.progress_code is None


def test_a_failed_launch_stores_its_code(db_session, installation):
    jobs = _jobs()
    jobs.run_job.side_effect = RuntimeError("boom")
    manager = _manager(jobs=jobs)
    with pytest.raises(RuntimeError):
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run = manager.list_runs(db_session, "a@x.com")[0]
    assert run.error_code == "job_launch_failed"


def test_purge_results_deletes_the_runs_rows_by_parameter():
    ws = MagicMock()
    manager = _manager(ws=ws)

    manager.purge_results("run-9")

    call = ws.statement_execution.execute_statement.call_args.kwargs
    assert call["statement"] == "DELETE FROM `app_ontos`.`app_ontos`.`metagen_results` WHERE ontos_run_id = :run_id"
    assert [(p.name, p.value) for p in call["parameters"]] == [("run_id", "run-9")]


def test_purge_results_failure_is_only_logged():
    ws = MagicMock()
    ws.statement_execution.execute_statement.side_effect = RuntimeError("warehouse down")
    _manager(ws=ws).purge_results("run-9")  # no exception


# --- #1222 Isaac review --------------------------------------------------------

def test_the_job_gets_only_the_callers_tables(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    caller = FakeUserUC(["main.sales.orders"])  # the app's service principal also sees main.sales.payroll

    manager.start_run(db_session, user_workspace_client=caller, user_id="a@x.com", request=_request())

    assert jobs.run_job.call_args.kwargs["job_parameters"]["table_names"] == '["main.sales.orders"]'


def test_listing_stops_and_refuses_past_the_table_limit(db_session, installation, monkeypatch):
    from src.models.metadata_generation import MetadataGenerationSettings

    listed = []
    caller = FakeUserUC([f"main.big.t{i}" for i in range(10)])
    real_list = caller.tables.list
    caller.tables = SimpleNamespace(
        get=caller.tables.get,
        list=lambda **kw: (listed.append(kw), real_list(**kw))[1],
    )
    jobs = _jobs()
    big = StartRunRequest(selection=[SelectionItem(type="schema", fqn="main.big")])

    manager = _manager(jobs=jobs)
    monkeypatch.setattr(manager, "get_feature_settings", lambda db: MetadataGenerationSettings(max_tables_per_run=3))
    with pytest.raises(ValueError) as exc_info:
        manager.start_run(db_session, user_workspace_client=caller, user_id="a@x.com", request=big)

    assert _code(exc_info.value) == "metadata_generation_too_many_tables"
    assert exc_info.value.params == {"limit": 3}
    jobs.run_job.assert_not_called()


def test_a_selection_whose_names_do_not_fit_the_job_parameter_is_refused(db_session, installation, monkeypatch):
    import src.controller.metadata_generation_manager as mgm

    monkeypatch.setattr(mgm, "MAX_TABLE_NAMES_CHARS", 20)
    jobs = _jobs()
    with pytest.raises(ValueError) as exc_info:
        _manager(jobs=jobs).start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    assert _code(exc_info.value) == "metadata_generation_selection_too_large"
    jobs.run_job.assert_not_called()


def test_an_overlapping_run_committed_meanwhile_drops_the_later_start(db_session, installation, monkeypatch):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    first = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    # b's start read the active runs before a's run was committed
    real_refresh = manager._refresh_active_runs
    monkeypatch.setattr(
        manager, "_refresh_active_runs",
        lambda db, **kwargs: [r for r in real_refresh(db, **kwargs) if r.id != first.id],
    )
    overlapping = StartRunRequest(selection=[SelectionItem(type="table", fqn="main.sales.orders")])

    with pytest.raises(ValueError) as exc_info:
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="b@x.com", request=overlapping)

    assert _code(exc_info.value) == "metadata_generation_overlapping_run"
    assert manager.list_runs(db_session, "b@x.com") == []
    assert jobs.run_job.call_count == 1


def test_a_cancel_during_the_launch_stays_and_stops_the_job(db_session, installation):
    from src.db_models.metadata_generation import MetadataGenerationRunDb

    jobs = _jobs(job_run_id=314)
    manager = _manager(jobs=jobs)

    def launch(**kwargs):
        # The user cancels while run_now is in flight (the run has no job yet)
        db_session.query(MetadataGenerationRunDb).filter_by(id=kwargs["job_parameters"]["ontos_run_id"]).update(
            {"status": "cancelled"}, synchronize_session=False,
        )
        db_session.commit()
        return 314

    jobs.run_job.side_effect = launch
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    assert (run.status, run.job_run_id) == ("cancelled", "314")
    jobs.cancel_run.assert_called_once_with(314)


def test_a_launch_failure_is_a_server_error_not_a_refusal(db_session, installation):
    from src.controller.metadata_generation_manager import JobLaunchError

    jobs = _jobs()
    jobs.run_job.side_effect = ValueError("Invalid job_parameters: SDK text")
    manager = _manager(jobs=jobs)
    with pytest.raises(JobLaunchError) as exc_info:
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    assert not isinstance(exc_info.value, ValueError)
    assert manager.list_runs(db_session, "a@x.com")[0].error_code == "job_launch_failed"


def test_a_cancelled_run_whose_job_still_runs_blocks_an_overlapping_start(db_session, installation):
    jobs = _jobs(job_run_id=777)
    manager = _manager(jobs=jobs)
    old = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.cancel_run(db_session, old)
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATING", "result_state": None}
    overlapping = StartRunRequest(selection=[SelectionItem(type="table", fqn="main.sales.orders")])

    with pytest.raises(ValueError) as exc_info:
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="b@x.com", request=overlapping)
    assert _code(exc_info.value) == "metadata_generation_overlapping_run"

    # Once the Jobs API reports the job ended, the objects are free
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "CANCELED"}
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="b@x.com", request=overlapping)


def test_a_late_cancel_keeps_a_job_that_succeeded(db_session, installation):
    from databricks.sdk.errors import InvalidParameterValue

    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.cancel_run.side_effect = InvalidParameterValue("Run 111 is already in a terminal state")
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}

    with pytest.raises(ValueError) as exc_info:
        manager.cancel_run(db_session, run)

    assert _code(exc_info.value) == "metadata_generation_run_ingesting"
    assert run.status == "running"  # the next refresh loads its results


def _take_over_claim(db_session, run):
    """Another worker takes the (stale) ingest claim over and completes the run."""
    from src.db_models.metadata_generation import MetadataGenerationRunDb

    db_session.query(MetadataGenerationRunDb).filter_by(id=run.id).update(
        {"ingest_claim": "other-worker", "status": "completed", "suggestion_count": 7}, synchronize_session=False,
    )
    db_session.commit()


def test_an_ingest_that_lost_its_claim_stores_nothing(db_session, installation, monkeypatch):
    ws = _ws_returning([["table", "main.sales.orders", None, None, "Orders."]])
    manager = _manager(ws=ws)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    real_fetch = manager._fetch_results
    monkeypatch.setattr(manager, "_fetch_results", lambda run_id, **kw: (_take_over_claim(db_session, run), real_fetch(run_id, **kw))[1])

    manager.ingest_results(db_session, run)

    db_session.refresh(run)
    assert (run.status, run.suggestion_count, run.ingest_claim) == ("completed", 7, "other-worker")
    assert db_session.query(DescriptionSuggestionDb).filter_by(run_id=run.id).count() == 0


def test_a_failed_ingest_does_not_overwrite_a_run_another_worker_completed(db_session, installation, monkeypatch):
    manager = _manager(ws=_ws_returning([]))
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    def fail(run_id, **kw):
        _take_over_claim(db_session, run)
        raise RuntimeError("warehouse timeout")

    monkeypatch.setattr(manager, "_fetch_results", fail)
    manager.ingest_results(db_session, run)

    db_session.refresh(run)
    assert (run.status, run.suggestion_count, run.ingest_attempts) == ("completed", 7, 0)


def test_a_run_backing_off_its_ingest_does_not_count_against_the_limit(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    first = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    # Its job succeeded; the first ingest attempt failed and backs off
    first.ingest_attempts = 1
    db_session.commit()

    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    assert jobs.run_job.call_count == 2


def test_supersession_compares_object_names_case_insensitively(db_session, installation):
    from src.models.metadata_generation import SuggestionStatus

    manager = _manager(ws=_ws_returning([["table", "main.sales.orders", None, None, "Older."]]))
    older = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    manager.ingest_results(db_session, older)
    _created_ago(db_session, older, 10)

    manager._ws_factory = lambda: _ws_returning([["table", "MAIN.Sales.Orders", None, None, "Newer."]])
    newer = manager.start_run(
        db_session, user_workspace_client=FakeUserUC(["MAIN.Sales.Orders"]), user_id="a@x.com",
        request=StartRunRequest(selection=[SelectionItem(type="table", fqn="MAIN.Sales.Orders")]),
    )
    manager.ingest_results(db_session, newer)

    old_sug = db_session.query(DescriptionSuggestionDb).filter_by(run_id=older.id).one()
    assert old_sug.status == SuggestionStatus.SUPERSEDED.value


# --- #1222 review (2026-12-17) -------------------------------------------------

def test_the_job_gets_the_tables_as_a_json_array_and_a_comma_stays_in_its_name(db_session, installation):
    import json

    jobs = _jobs()
    manager = _manager(jobs=jobs)
    # UC allows commas in names: `x,hr` must not become `main.sales.x` plus a catalog `hr`
    caller = FakeUserUC(["main.sales.x,hr", "main.sales.orders"])

    run = manager.start_run(db_session, user_workspace_client=caller, user_id="a@x.com", request=_request())

    names = json.loads(jobs.run_job.call_args.kwargs["job_parameters"]["table_names"])
    assert names == ["main.sales.orders", "main.sales.x,hr"]
    assert all(name.count(".") == 2 for name in names)
    assert sorted(run.readable_tables) == ["main.sales.orders", "main.sales.x,hr"]


def test_the_json_table_list_is_held_to_the_parameter_cap(db_session, installation, monkeypatch):
    import json
    import src.controller.metadata_generation_manager as mgm

    caller = FakeUserUC(["main.sales.orders"])
    # The comma-joined form would fit; the JSON array (quotes, brackets) doesn't
    monkeypatch.setattr(mgm, "MAX_TABLE_NAMES_CHARS", len(json.dumps(["main.sales.orders"])) - 1)
    jobs = _jobs()

    with pytest.raises(ValueError) as exc_info:
        _manager(jobs=jobs).start_run(db_session, user_workspace_client=caller, user_id="a@x.com", request=_request())

    assert _code(exc_info.value) == "metadata_generation_selection_too_large"
    assert exc_info.value.params == {"limit": mgm.MAX_TABLE_NAMES_CHARS}
    jobs.run_job.assert_not_called()


def test_an_unreadable_object_is_refused_before_the_overlap_check(db_session, installation):
    # a's run covers main.sales; b can't read main.sales.payroll and must not learn a run covers it
    manager = _manager()
    manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    payroll = StartRunRequest(selection=[SelectionItem(type="table", fqn="main.sales.payroll")])

    with pytest.raises(ValueError) as exc_info:
        manager.start_run(db_session, user_workspace_client=USER_UC, user_id="b@x.com", request=payroll)

    assert _code(exc_info.value) == "metadata_generation_object_not_accessible"


def test_cancel_after_the_job_succeeded_is_refused_without_calling_the_jobs_api(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.get_job_status.return_value = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}

    with pytest.raises(ValueError) as exc_info:
        manager.cancel_run(db_session, run)

    assert _code(exc_info.value) == "metadata_generation_run_ingesting"
    jobs.cancel_run.assert_not_called()
    assert run.status == "running"


def test_cancel_of_a_run_backing_off_its_ingest_is_refused(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    run.ingest_attempts = 1  # the job succeeded; the first load failed and is retried later
    db_session.commit()

    with pytest.raises(ValueError) as exc_info:
        manager.cancel_run(db_session, run)

    assert _code(exc_info.value) == "metadata_generation_run_ingesting"
    jobs.cancel_run.assert_not_called()
    jobs.get_job_status.assert_not_called()


def test_cancel_of_a_running_job_still_cancels_it(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    jobs.get_job_status.return_value = {"life_cycle_state": "RUNNING", "result_state": None}

    manager.cancel_run(db_session, run)

    jobs.cancel_run.assert_called_once_with(111)
    assert run.status == "cancelled"


# --- #1222 Isaac review (2026-12-18) -------------------------------------------

def test_an_installation_that_is_not_installed_is_refused_as_not_enabled(db_session, installation):
    installation.status = "pending"
    db_session.flush()
    jobs = _jobs()

    with pytest.raises(JobNotEnabledError):
        _manager(jobs=jobs).start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())

    jobs.run_job.assert_not_called()


def test_the_table_limit_fits_the_parameter_cap():
    import json
    import src.controller.metadata_generation_manager as mgm

    longest = "c" * 15 + "." + "s" * 15 + "." + "t" * 15  # the longest realistic name, 47 characters
    assert len(longest) == mgm.REALISTIC_TABLE_NAME_CHARS == 47
    assert mgm.MAX_TABLES_PER_RUN == 199
    fits = json.dumps([longest] * mgm.MAX_TABLES_PER_RUN, separators=(",", ":"))
    assert len(fits) <= mgm.MAX_TABLE_NAMES_CHARS
    assert len(json.dumps([longest] * (mgm.MAX_TABLES_PER_RUN + 1), separators=(",", ":"))) > mgm.MAX_TABLE_NAMES_CHARS


def test_a_job_that_succeeds_while_its_cancel_is_sent_is_not_marked_cancelled(db_session, installation):
    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    # Running when checked; finished successfully by the time the (accepted) cancel lands
    jobs.get_job_status.side_effect = [
        {"life_cycle_state": "RUNNING", "result_state": None},
        {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
    ]

    with pytest.raises(ValueError) as exc_info:
        manager.cancel_run(db_session, run)

    assert _code(exc_info.value) == "metadata_generation_run_ingesting"
    jobs.cancel_run.assert_called_once_with(111)
    assert run.status == "running"


def test_time_in_the_job_queue_does_not_count_towards_giving_up(db_session, installation):
    from datetime import datetime, timedelta, timezone
    from src.db_models.metadata_generation import MetadataGenerationRunDb

    jobs = _jobs()
    manager = _manager(jobs=jobs)
    run = manager.start_run(db_session, user_workspace_client=USER_UC, user_id="a@x.com", request=_request())
    long_ago = datetime.now(timezone.utc) - timedelta(hours=5)
    db_session.query(MetadataGenerationRunDb).filter_by(id=run.id).update(
        {"started_at": long_ago, "created_at": long_ago}, synchronize_session=False,
    )
    db_session.commit()
    db_session.refresh(run)
    # The job waited in the queue (max_concurrent_runs reached) until now
    jobs.get_job_status.return_value = {"life_cycle_state": "QUEUED", "result_state": None}
    manager.refresh_run(db_session, run)
    # Then status reads fail for a sustained while
    jobs.get_job_status.return_value = None
    manager.refresh_run(db_session, run)
    db_session.query(MetadataGenerationRunDb).filter_by(id=run.id).update(
        {"status_unavailable_since": datetime.now(timezone.utc) - timedelta(hours=1)}, synchronize_session=False,
    )
    db_session.commit()
    db_session.refresh(run)

    manager.refresh_run(db_session, run)

    assert run.status == "running"


def test_non_ascii_names_count_as_their_characters_against_the_cap(db_session, installation, monkeypatch):
    import json
    import src.controller.metadata_generation_manager as mgm

    name = "main.sales.bestellübersicht_größe"
    caller = FakeUserUC([name])
    # Fits as characters; \\uXXXX escapes would make it 10 characters longer
    monkeypatch.setattr(mgm, "MAX_TABLE_NAMES_CHARS", len(name) + 4)
    jobs = _jobs()

    _manager(jobs=jobs).start_run(db_session, user_workspace_client=caller, user_id="a@x.com", request=_request())

    raw = jobs.run_job.call_args.kwargs["job_parameters"]["table_names"]
    assert raw == f'["{name}"]'
    assert json.loads(raw) == [name]
