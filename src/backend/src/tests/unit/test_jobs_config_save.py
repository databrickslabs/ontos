"""Optimistic save of a workflow configuration (jobs_config_stale).

A save carries the version it read. A stale version gets 409 and writes nothing. The
tests use the real repository on the test session.
"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from src.controller import jobs_manager as jm
from src.controller.jobs_manager import JobsManager, WorkflowConfigStaleError
from src.models.workflow_configurations import WorkflowConfigurationSave
from src.repositories.workflow_configurations_repository import workflow_configuration_repo
from src.routes import jobs_routes

WORKFLOWS = Path(__file__).resolve().parents[2] / "workflows"
WF = "search_index_reindex"


def _manager(db, client=None):
    return JobsManager(
        db=db, ws_client=client or MagicMock(), workflows_root=WORKFLOWS,
        settings=SimpleNamespace(DATABRICKS_CLIENT_ID="sp-app-id",
                                 WORKSPACE_DEPLOYMENT_PATH=None, WORKSPACE_APP_PATH=None),
    )


def _row(db):
    obj = workflow_configuration_repo.get_by_workflow_id(db, workflow_id=WF)
    return (json.loads(obj.configuration), obj.version) if obj else None


def test_a_first_save_is_version_1(db_session):
    mgr = _manager(db_session)
    assert mgr.get_workflow_configuration_version(WF) == 0
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    assert _row(db_session) == ({"reindex_all": True}, 1)


def test_two_saves_with_the_same_stale_version_second_gets_409_and_row_is_unchanged(db_session):
    mgr = _manager(db_session)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)

    # The second client read version 0 before the first save; it must be refused.
    with pytest.raises(WorkflowConfigStaleError) as exc:
        mgr.update_workflow_configuration(WF, {"reindex_all": False}, expected_version=0)
    assert exc.value.code == "jobs_config_stale"
    assert "{" not in str(exc.value) and "False" not in str(exc.value)
    assert _row(db_session) == ({"reindex_all": True}, 1)


def test_a_save_at_the_current_version_bumps_it(db_session):
    mgr = _manager(db_session)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    mgr.update_workflow_configuration(WF, {"reindex_all": False}, expected_version=1)
    assert _row(db_session) == ({"reindex_all": False}, 2)


def test_a_stale_save_never_reaches_the_job(db_session, monkeypatch):
    client = MagicMock()
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    monkeypatch.setattr(jm.workflow_installation_repo, "get_by_workflow_id",
                        lambda db, workflow_id: SimpleNamespace(job_id="99"))
    with pytest.raises(WorkflowConfigStaleError):
        mgr.update_workflow_configuration(
            WF, {"schedule_cron": "0 0 1 * * ?"}, expected_version=0)
    client.jobs.update.assert_not_called()


def test_route_maps_a_stale_save_to_409_with_the_error_shape():
    manager = MagicMock()
    manager.update_workflow_configuration.side_effect = WorkflowConfigStaleError()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(jobs_routes.update_workflow_configuration(
            workflow_id=WF,
            config_update=WorkflowConfigurationSave(configuration={"reindex_all": True}, version=0),
            request=MagicMock(), db=MagicMock(), audit_manager=MagicMock(),
            current_user=MagicMock(), jobs_manager=manager, _=True,
        ))
    assert exc.value.status_code == 409
    assert exc.value.detail == {
        "code": "jobs_config_stale",
        "message": WorkflowConfigStaleError().args[0],
        "params": {},
    }
    assert manager.update_workflow_configuration.call_args.kwargs["expected_version"] == 0


def test_save_request_without_a_version_is_accepted():
    """Existing callers that don't send a version keep working: no stale check."""
    assert WorkflowConfigurationSave(configuration={}).version is None


def test_save_request_with_a_negative_version_is_rejected():
    with pytest.raises(ValueError):
        WorkflowConfigurationSave(configuration={}, version=-1)


def test_a_save_without_a_version_skips_the_check(db_session):
    mgr = _manager(db_session)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    mgr.update_workflow_configuration(WF, {"reindex_all": False})  # no version: not checked
    assert _row(db_session) == ({"reindex_all": False}, 2)


def test_a_stale_version_still_gets_409_when_sent(db_session):
    mgr = _manager(db_session)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    mgr.update_workflow_configuration(WF, {"reindex_all": False})  # bumps to 2, unchecked
    with pytest.raises(WorkflowConfigStaleError):
        mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=1)


def _installed(monkeypatch):
    monkeypatch.setattr(jm.workflow_installation_repo, "get_by_workflow_id",
                        lambda db, workflow_id: SimpleNamespace(job_id="99"))


def test_the_save_is_committed_before_the_job_is_updated(db_session, monkeypatch):
    _installed(monkeypatch)
    client = MagicMock()
    seen = []

    def push(**kwargs):
        seen.append(_row(db_session))

    client.jobs.update.side_effect = push
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"schedule_cron": "0 0 1 * * ?"}, expected_version=0)
    assert seen == [({"schedule_cron": "0 0 1 * * ?"}, 1)]


def test_a_failed_job_update_restores_the_previous_config_and_version(db_session, monkeypatch):
    _installed(monkeypatch)
    client = MagicMock()
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    assert _row(db_session) == ({"reindex_all": True}, 1)

    client.jobs.update.side_effect = RuntimeError("jobs API down")
    with pytest.raises(jm.WorkflowConfigPushError) as exc:
        mgr.update_workflow_configuration(WF, {"reindex_all": False}, expected_version=1)
    assert exc.value.code == "jobs_config_push_failed"
    assert _row(db_session) == ({"reindex_all": True}, 1)
    assert "jobs API down" not in str(exc.value)

    # The restored version is the one the client still holds: a retry at 1 goes through.
    client.jobs.update.side_effect = None
    mgr.update_workflow_configuration(WF, {"reindex_all": False}, expected_version=1)
    assert _row(db_session) == ({"reindex_all": False}, 2)


def test_a_failed_first_save_removes_the_row_again(db_session, monkeypatch):
    _installed(monkeypatch)
    client = MagicMock()
    client.jobs.update.side_effect = RuntimeError("jobs API down")
    mgr = _manager(db_session, client)
    with pytest.raises(jm.WorkflowConfigPushError):
        mgr.update_workflow_configuration(WF, {"schedule_cron": "0 0 1 * * ?"}, expected_version=0)
    assert _row(db_session) is None
    assert mgr.get_workflow_configuration_version(WF) == 0


def test_a_restore_never_overwrites_a_newer_save(db_session, monkeypatch):
    _installed(monkeypatch)
    client = MagicMock()
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)

    def push_then_someone_else_saves(**kwargs):
        # While the job update is in flight (our save is version 2), another admin saves
        # on top of it: version 3.
        assert workflow_configuration_repo.compare_and_set(
            db_session, workflow_id=WF, expected_version=2, configuration={"reindex_all": "other"},
        ) == 3
        db_session.commit()
        raise RuntimeError("jobs API down")

    client.jobs.update.side_effect = push_then_someone_else_saves
    with pytest.raises(jm.WorkflowConfigPushError):
        mgr.update_workflow_configuration(WF, {"reindex_all": False}, expected_version=1)
    assert _row(db_session) == ({"reindex_all": "other"}, 3)


def test_route_maps_a_failed_job_update_to_502_with_the_error_shape():
    manager = MagicMock()
    manager.update_workflow_configuration.side_effect = jm.WorkflowConfigPushError()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(jobs_routes.update_workflow_configuration(
            workflow_id=WF,
            config_update=WorkflowConfigurationSave(configuration={"reindex_all": True}, version=1),
            request=MagicMock(), db=MagicMock(), audit_manager=MagicMock(),
            current_user=MagicMock(), jobs_manager=manager, _=True,
        ))
    assert exc.value.status_code == 502
    assert exc.value.detail["code"] == "jobs_config_push_failed"
    assert exc.value.detail["params"] == {}


def test_an_unversioned_save_returns_the_new_version_with_the_row_loaded(db_session):
    """The unversioned path's bulk UPDATE doesn't refresh a row already in the session;
    the version it returns is the bumped one, and reads see the new row (#1095 review)."""
    mgr = _manager(db_session)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    loaded = workflow_configuration_repo.get_by_workflow_id(db_session, workflow_id=WF)
    assert loaded.version == 1  # in the identity map now
    assert workflow_configuration_repo.compare_and_set(
        db_session, workflow_id=WF, expected_version=None, configuration={"reindex_all": False},
    ) == 2
    assert workflow_configuration_repo.get_version(db_session, workflow_id=WF) == 2
    assert _row(db_session) == ({"reindex_all": False}, 2)


def test_a_failed_push_after_an_unversioned_save_restores_the_previous_row(db_session, monkeypatch):
    """The restore matches the version the save wrote, so it puts the old row back."""
    _installed(monkeypatch)
    client = MagicMock()
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    client.jobs.update.side_effect = RuntimeError("jobs API down")
    with pytest.raises(jm.WorkflowConfigPushError):
        mgr.update_workflow_configuration(WF, {"reindex_all": False})  # no version
    assert _row(db_session) == ({"reindex_all": True}, 1)


def test_an_unchanged_save_of_an_installed_workflow_makes_no_job_call(db_session, monkeypatch):
    """Without a parameter or schedule change nothing is pushed, so a save works without
    the app's service principal (local development) (#1095 review)."""
    _installed(monkeypatch)
    client = MagicMock()
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    client.jobs.update.reset_mock()

    mgr._settings.DATABRICKS_CLIENT_ID = None  # local dev: no service principal
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=1)
    client.jobs.update.assert_not_called()
    assert _row(db_session) == ({"reindex_all": True}, 2)


def test_a_save_that_changes_a_job_parameter_pushes_only_the_parameters(db_session, monkeypatch):
    _installed(monkeypatch)
    client = MagicMock()
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    client.jobs.update.reset_mock()

    mgr.update_workflow_configuration(WF, {"reindex_all": False}, expected_version=1)
    assert client.jobs.update.call_count == 1
    kwargs = client.jobs.update.call_args.kwargs
    params = {p.name: p.default for p in kwargs["new_settings"].parameters}
    assert params["reindex_all"] == "False"
    assert kwargs["new_settings"].schedule is None and "fields_to_remove" not in kwargs


def test_a_schedule_only_change_pushes_the_schedule_without_parameters(db_session, monkeypatch):
    _installed(monkeypatch)
    client = MagicMock()
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    client.jobs.update.reset_mock()

    mgr.update_workflow_configuration(
        WF, {"reindex_all": True, "schedule_cron": "0 0 1 * * ?"}, expected_version=1)
    new_settings = client.jobs.update.call_args.kwargs["new_settings"]
    assert new_settings.schedule.quartz_cron_expression == "0 0 1 * * ?"
    assert new_settings.parameters is None


def test_a_parameter_change_without_the_service_principal_is_rolled_back(db_session, monkeypatch):
    _installed(monkeypatch)
    client = MagicMock()
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    mgr._settings.DATABRICKS_CLIENT_ID = None
    with pytest.raises(jm.JobRunAsError):
        mgr.update_workflow_configuration(WF, {"reindex_all": False}, expected_version=1)
    assert _row(db_session) == ({"reindex_all": True}, 1)


def test_route_maps_a_missing_service_principal_to_503_with_the_error_shape():
    manager = MagicMock()
    manager.update_workflow_configuration.side_effect = jm.JobRunAsError("no sp")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(jobs_routes.update_workflow_configuration(
            workflow_id=WF,
            config_update=WorkflowConfigurationSave(configuration={"reindex_all": True}, version=1),
            request=MagicMock(), db=MagicMock(), audit_manager=MagicMock(),
            current_user=MagicMock(), jobs_manager=manager, _=True,
        ))
    assert exc.value.status_code == 503
    assert exc.value.detail == {"code": "jobs_run_as_unavailable", "message": "no sp", "params": {}}


def test_an_unversioned_first_save_that_loses_the_insert_race_is_retried(db_session, monkeypatch):
    """Without a version the last write wins: a concurrent first save (unique
    workflow_id) is retried as an update instead of answering 409 (#1095 Isaac)."""
    from sqlalchemy.exc import IntegrityError

    mgr = _manager(db_session)
    real = workflow_configuration_repo.compare_and_set
    calls = []

    def racing(db, **kwargs):
        calls.append(kwargs["expected_version"])
        if len(calls) == 1:
            # Another first save lands between our read and our insert.
            real(db, workflow_id=WF, expected_version=0, configuration={"reindex_all": "other"})
            db.commit()
            raise IntegrityError("INSERT", {}, Exception("duplicate key"))
        return real(db, **kwargs)

    monkeypatch.setattr(workflow_configuration_repo, "compare_and_set", racing)
    mgr.update_workflow_configuration(WF, {"reindex_all": True})
    assert calls == [None, None]
    assert _row(db_session) == ({"reindex_all": True}, 2)


def test_a_versioned_save_that_loses_the_race_is_not_retried(db_session, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    mgr = _manager(db_session)
    calls = []

    def racing(db, **kwargs):
        calls.append(kwargs["expected_version"])
        raise IntegrityError("INSERT", {}, Exception("duplicate key"))

    monkeypatch.setattr(workflow_configuration_repo, "compare_and_set", racing)
    with pytest.raises(WorkflowConfigStaleError):
        mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    assert calls == [0]


def test_a_failed_restore_still_answers_the_push_error(db_session, monkeypatch):
    _installed(monkeypatch)
    client = MagicMock()
    mgr = _manager(db_session, client)
    mgr.update_workflow_configuration(WF, {"reindex_all": True}, expected_version=0)
    client.jobs.update.side_effect = RuntimeError("jobs API down")
    monkeypatch.setattr(workflow_configuration_repo, "restore",
                        MagicMock(side_effect=RuntimeError("db gone")))
    with pytest.raises(jm.WorkflowConfigPushError):
        mgr.update_workflow_configuration(WF, {"reindex_all": False}, expected_version=1)


def test_the_change_check_makes_no_workspace_lookup(db_session, monkeypatch):
    """The parameter comparison uses the configuration only: no Lakebase lookup runs
    before the version check (#1095 Isaac review)."""
    _installed(monkeypatch)
    mgr = _manager(db_session)
    lookups = MagicMock(side_effect=AssertionError("no lookup expected"))
    monkeypatch.setattr(mgr, "get_merged_job_parameters", lookups)
    assert mgr._job_parameters_changed(WF, {"reindex_all": True}, {"reindex_all": True}) is False
    assert mgr._job_parameters_changed(WF, {"reindex_all": True}, {"reindex_all": False}) is True
    assert mgr._job_parameters_changed(WF, {}, {"schedule_cron": "0 0 1 * * ?"}) is False
