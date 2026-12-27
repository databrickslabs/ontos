"""Background jobs of a Databricks App need WORKSPACE_DEPLOYMENT_PATH (#238).

Without it a job's tasks point at the app container (``/app/python/source_code/...``),
which a job cluster can't read: the run fails with Databricks' "Cannot read the python
file". On a deployed app, installing, updating or starting a workflow without the path
is refused with the coded error ``workspace_deployment_path_required``, before any
job call. Saving a (new) path redeploys the installed workflows' code and points their
jobs at it, so they work without disabling and re-enabling them. A local run keeps
deriving the path as before.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.common.config import Settings
from src.controller import jobs_manager as jm
from src.controller.jobs_manager import JobsManager
from src.controller.settings_manager import SettingsManager
from src.db_models.workflow_installations import WorkflowInstallationDb

WORKFLOWS = Path(__file__).resolve().parents[2] / "workflows"
WF = "search_index_reindex"
PATH = "/Workspace/Shared/ontos-workflows"


@pytest.fixture()
def on_databricks_app(monkeypatch):
    monkeypatch.setenv("DATABRICKS_APP_PORT", "8000")


@pytest.fixture()
def locally(monkeypatch):
    monkeypatch.delenv("DATABRICKS_APP_PORT", raising=False)


@pytest.fixture()
def saved(monkeypatch):
    monkeypatch.setattr(jm.workflow_configuration_repo, "get_configuration_dict",
                        lambda db, workflow_id: None)


def _manager(path=None, deployer=None):
    client = MagicMock()
    client.jobs.create.return_value = SimpleNamespace(job_id=42)
    client.jobs.run_now.return_value = SimpleNamespace(run_id=7)
    settings = SimpleNamespace(
        DATABRICKS_CLIENT_ID="sp-app-id",
        WORKSPACE_DEPLOYMENT_PATH=path,
        WORKSPACE_APP_PATH=None,
    )
    return JobsManager(db=MagicMock(), ws_client=client, workflows_root=WORKFLOWS,
                       settings=settings, workspace_deployer=deployer)


def _python_files(job_settings_tasks):
    return [t.spark_python_task.python_file for t in job_settings_tasks if t.spark_python_task]


# --- JobsManager -----------------------------------------------------------

def test_installing_on_an_app_without_the_path_is_refused(saved, on_databricks_app):
    mgr = _manager()

    with pytest.raises(jm.WorkspaceDeploymentPathRequiredError) as exc:
        mgr.install_workflow(WF)

    assert exc.value.code == "workspace_deployment_path_required"
    assert exc.value.params == {"workflowId": WF}
    mgr._client.jobs.create.assert_not_called()


def test_updating_on_an_app_without_the_path_is_refused(saved, on_databricks_app):
    mgr = _manager()

    with pytest.raises(jm.WorkspaceDeploymentPathRequiredError):
        mgr.update_workflow(WF, 9)

    mgr._client.jobs.update.assert_not_called()


def test_starting_on_an_app_without_the_path_is_refused(saved, on_databricks_app):
    mgr = _manager()

    with pytest.raises(jm.WorkspaceDeploymentPathRequiredError):
        mgr.run_job(9, job_name=WF, workflow_id=WF)

    mgr._client.jobs.run_now.assert_not_called()


def test_with_the_path_the_job_runs_the_deployed_code(saved, on_databricks_app):
    deployer = MagicMock()
    mgr = _manager(PATH, deployer)

    mgr.install_workflow(WF)

    deployer.deploy_workflow.assert_called_once()
    tasks = mgr._client.jobs.create.call_args.kwargs["tasks"]
    assert _python_files(tasks) == [f"{PATH}/{WF}/{WF}.py"]


def test_a_local_run_still_derives_the_path(saved, locally):
    mgr = _manager()

    mgr.install_workflow(WF)

    mgr._client.jobs.create.assert_called_once()


def test_redeploying_uploads_the_code_and_points_the_job_at_it(saved, on_databricks_app):
    deployer = MagicMock()
    mgr = _manager(PATH, deployer)

    mgr.redeploy_workflow(WF, 9)

    deployer.deploy_workflow.assert_called_once()
    assert mgr._client.jobs.update.call_args.kwargs["job_id"] == 9
    new_settings = mgr._client.jobs.update.call_args.kwargs["new_settings"]
    assert _python_files(new_settings.tasks) == [f"{PATH}/{WF}/{WF}.py"]


# --- Settings save -----------------------------------------------------------

INSTALLED = "data_quality_checks"


@pytest.fixture
def manager(db_session):
    settings = MagicMock(spec=Settings)
    for name, field in Settings.model_fields.items():
        setattr(settings, name, None if field.is_required() else field.default)
    settings.job_cluster_id = None
    settings.WORKSPACE_DEPLOYMENT_PATH = None
    settings.to_dict.return_value = {}
    manager = SettingsManager(db=db_session, settings=settings, workspace_client=MagicMock())
    jobs = MagicMock()
    jobs.list_available_workflows.return_value = [{"id": INSTALLED}, {"id": WF}]
    jobs.get_workflow_statuses.return_value = {}
    jobs.deployment_path_required.side_effect = lambda: not settings.WORKSPACE_DEPLOYMENT_PATH
    manager._jobs = jobs
    db_session.add(WorkflowInstallationDb(workflow_id=INSTALLED, name="DQ checks", job_id=4242))
    db_session.flush()
    return manager


def _save(manager, payload):
    with patch("src.common.git.reinitialize_git_service"), \
            patch.object(SettingsManager, "_reinitialize_workspace_deployer"):
        return manager.update_settings_with_warnings(payload)


def test_enabling_a_workflow_without_the_path_is_refused_before_any_change(manager):
    with pytest.raises(jm.WorkspaceDeploymentPathRequiredError) as exc:
        _save(manager, {"enabled_jobs": [INSTALLED, WF]})

    assert exc.value.params == {"workflowId": WF}
    manager._jobs.install_workflow.assert_not_called()
    manager._jobs.remove_workflow.assert_not_called()


def test_disabling_without_the_path_still_works(manager):
    _save(manager, {"enabled_jobs": []})

    manager._jobs.remove_workflow.assert_called_once_with(4242)


def test_saving_a_new_path_redeploys_the_installed_workflows(manager):
    _, warnings = _save(manager, {"workspace_deployment_path": PATH, "enabled_jobs": [INSTALLED]})

    manager._jobs.redeploy_workflow.assert_called_once_with(INSTALLED, 4242, job_cluster_id=None)
    assert warnings == []


def test_saving_the_same_path_redeploys_nothing(manager):
    manager._settings.WORKSPACE_DEPLOYMENT_PATH = PATH

    _save(manager, {"workspace_deployment_path": PATH, "enabled_jobs": [INSTALLED]})

    manager._jobs.redeploy_workflow.assert_not_called()


def test_a_workflow_installed_by_the_same_save_is_not_redeployed(manager):
    _save(manager, {"workspace_deployment_path": PATH, "enabled_jobs": [INSTALLED, WF]})

    manager._jobs.install_workflow.assert_called_once_with(WF, job_cluster_id=None)
    assert [c.args[0] for c in manager._jobs.redeploy_workflow.call_args_list] == [INSTALLED]


def test_a_failed_redeploy_is_a_coded_warning(manager):
    manager._jobs.redeploy_workflow.side_effect = RuntimeError("permission denied on /Workspace/Shared")

    _, warnings = _save(manager, {"workspace_deployment_path": PATH, "enabled_jobs": [INSTALLED]})

    assert warnings == [{
        "code": "workflows_not_redeployed",
        "params": {"workflows": INSTALLED},
        "message": "The new Workspace Deployment Path was saved, but these installed workflows "
                   "could not be redeployed to it: data_quality_checks. Disable and re-enable "
                   "them, or check that the app's service principal can write to the path.",
    }]
