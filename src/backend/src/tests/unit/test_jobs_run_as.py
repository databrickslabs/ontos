"""Scheduled workflow jobs run as the app's service principal (run_as).

The app's application ID (DATABRICKS_CLIENT_ID) is the run identity. When it isn't
configured, creating or updating a job fails before any job call (fail closed).
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.controller import jobs_manager as jm
from src.controller.jobs_manager import JobsManager

WORKFLOWS = Path(__file__).resolve().parents[2] / "workflows"
WF = "search_index_reindex"


def _settings(client_id):
    return SimpleNamespace(
        DATABRICKS_CLIENT_ID=client_id,
        WORKSPACE_DEPLOYMENT_PATH=None,
        WORKSPACE_APP_PATH=None,
    )


@pytest.fixture()
def saved(monkeypatch):
    monkeypatch.setattr(jm.workflow_configuration_repo, "get_configuration_dict",
                        lambda db, workflow_id: None)


@pytest.fixture()
def installed(monkeypatch):
    inst = {}
    monkeypatch.setattr(jm.workflow_installation_repo, "get_by_workflow_id",
                        lambda db, workflow_id: inst.get(workflow_id))
    return inst


def _manager(client_id="sp-app-id"):
    client = MagicMock()
    client.jobs.create.return_value = SimpleNamespace(job_id=42)
    return JobsManager(db=MagicMock(), ws_client=client, workflows_root=WORKFLOWS,
                       settings=_settings(client_id))


def test_install_runs_the_job_as_the_app_service_principal(saved):
    mgr = _manager()
    mgr.install_workflow(WF)
    assert mgr._client.jobs.create.call_args.kwargs["run_as"].service_principal_name == "sp-app-id"


def test_update_runs_the_job_as_the_app_service_principal(saved):
    mgr = _manager()
    mgr.update_workflow(WF, 7)
    new_settings = mgr._client.jobs.update.call_args.kwargs["new_settings"]
    assert new_settings.run_as.service_principal_name == "sp-app-id"


def test_a_save_that_pushes_sets_run_as(saved, installed, monkeypatch):
    monkeypatch.setattr(jm.workflow_configuration_repo, "compare_and_set", lambda *a, **k: 1)
    installed[WF] = SimpleNamespace(job_id="99")
    mgr = _manager()
    mgr.update_workflow_configuration(WF, {"schedule_cron": "0 0 1 * * ?"}, expected_version=0)
    new_settings = mgr._client.jobs.update.call_args.kwargs["new_settings"]
    assert new_settings.run_as.service_principal_name == "sp-app-id"


@pytest.mark.parametrize("client_id", [None, "   "])
def test_install_fails_closed_without_the_app_service_principal(saved, client_id):
    mgr = _manager(client_id)
    with pytest.raises(jm.JobRunAsError) as exc:
        mgr.install_workflow(WF)
    assert exc.value.code == "jobs_run_as_unavailable"
    assert "DATABRICKS_CLIENT_ID" in str(exc.value)
    mgr._client.jobs.create.assert_not_called()
    mgr._client.jobs.update.assert_not_called()


def test_update_fails_closed_without_the_app_service_principal(saved):
    mgr = _manager(None)
    with pytest.raises(jm.JobRunAsError):
        mgr.update_workflow(WF, 7)
    mgr._client.jobs.update.assert_not_called()


def test_a_save_fails_closed_without_the_app_service_principal(saved, installed, monkeypatch):
    monkeypatch.setattr(jm.workflow_configuration_repo, "compare_and_set", lambda *a, **k: 1)
    installed[WF] = SimpleNamespace(job_id="99")
    mgr = _manager(None)
    with pytest.raises(jm.JobRunAsError):
        mgr.update_workflow_configuration(WF, {"schedule_cron": "0 0 1 * * ?"}, expected_version=0)
    mgr._client.jobs.update.assert_not_called()
