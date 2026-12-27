"""Background jobs of a Databricks App need WORKSPACE_DEPLOYMENT_PATH (#238).

Without it a job's tasks point at the app container (``/app/python/source_code/...``),
which a job cluster can't read: the run fails with Databricks' "Cannot read the python
file". On a deployed app, installing or updating a workflow without the path, and
starting a job whose code is in the container, are refused with the coded error
``workspace_deployment_path_required``, before any job call (and, for a settings save,
before anything is saved). A Jobs save with a path uploads the code of every installed
workflow whose job runs code from elsewhere and points only its tasks at it, so those
jobs work without disabling and re-enabling them. A local run derives the path as before.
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


CONTAINER = str(Path(jm.__file__).resolve().parent.parent)


def _job(python_file, **task_fields):
    task = SimpleNamespace(task_key=WF, spark_python_task=SimpleNamespace(python_file=python_file, parameters=[]),
                           notebook_task=None, **task_fields)
    return SimpleNamespace(settings=SimpleNamespace(tasks=[task]), has_more=False)


def _manager(path=None, deployer=None, job=None):
    client = MagicMock()
    client.jobs.create.return_value = SimpleNamespace(job_id=42)
    client.jobs.run_now.return_value = SimpleNamespace(run_id=7)
    client.jobs.get.return_value = job or _job(f"{CONTAINER}/workflows/{WF}/{WF}.py")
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


def test_starting_a_job_whose_code_is_in_the_app_container_is_refused(saved, on_databricks_app):
    mgr = _manager(PATH)  # also with the path set: the job predates it

    with pytest.raises(jm.WorkspaceDeploymentPathRequiredError):
        mgr.run_job(9, job_name=WF, workflow_id=WF)

    mgr._client.jobs.run_now.assert_not_called()


def test_a_job_whose_code_is_in_the_workspace_starts_without_the_path(saved, on_databricks_app):
    """Clearing the path doesn't block jobs deployed before."""
    mgr = _manager(job=_job(f"{PATH}/{WF}/{WF}.py"))

    assert mgr.run_job(9, job_name=WF, workflow_id=WF) == 7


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


def test_redeploying_uploads_the_code_and_points_only_the_tasks_at_it(saved, on_databricks_app):
    deployer = MagicMock()
    job = _job(f"{CONTAINER}/workflows/{WF}/{WF}.py", environment_key="Default", max_retries=3)
    mgr = _manager(PATH, deployer, job)

    mgr.redeploy_workflow(WF, 9)

    deployer.deploy_workflow.assert_called_once()
    assert mgr._client.jobs.update.call_args.kwargs["job_id"] == 9
    new_settings = mgr._client.jobs.update.call_args.kwargs["new_settings"]
    assert _python_files(new_settings.tasks) == [f"{PATH}/{WF}/{WF}.py"]
    # The task as the job has it: compute, retries and the rest stay
    assert new_settings.tasks[0].environment_key == "Default"
    assert new_settings.tasks[0].max_retries == 3
    # Schedule, pause state, name, timeouts ... are not sent, so they stay as they are
    assert new_settings.schedule is None and new_settings.continuous is None
    assert new_settings.name is None and new_settings.timeout_seconds is None


def test_redeploying_without_a_deployer_fails_and_changes_nothing(saved, on_databricks_app):
    mgr = _manager(PATH)

    with pytest.raises(RuntimeError, match="not uploaded"):
        mgr.redeploy_workflow(WF, 9)

    mgr._client.jobs.update.assert_not_called()


def test_redeploying_a_job_with_other_tasks_fails_and_changes_nothing(saved, on_databricks_app):
    deployer = MagicMock()
    other = SimpleNamespace(settings=SimpleNamespace(tasks=[SimpleNamespace(
        task_key="something_else", spark_python_task=SimpleNamespace(python_file="/x.py"), notebook_task=None)]),
        has_more=False)
    mgr = _manager(PATH, deployer, other)

    with pytest.raises(RuntimeError, match="doesn't have the tasks"):
        mgr.redeploy_workflow(WF, 9)

    deployer.deploy_workflow.assert_not_called()
    mgr._client.jobs.update.assert_not_called()


def test_job_code_outside_the_path(saved):
    assert _manager(job=_job(f"{CONTAINER}/workflows/{WF}/{WF}.py")).job_code_outside(9, PATH)
    assert not _manager(job=_job(f"{PATH}/{WF}/{WF}.py")).job_code_outside(9, PATH + "/")
    assert _manager(job=_job(f"{PATH}-old/{WF}/{WF}.py")).job_code_outside(9, PATH)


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
    jobs.deployment_path_required.side_effect = lambda path: not path
    jobs.job_code_outside.return_value = True
    manager._jobs = jobs
    db_session.add(WorkflowInstallationDb(workflow_id=INSTALLED, name="DQ checks", job_id=4242))
    db_session.flush()
    return manager


def _save(manager, payload):
    with patch("src.common.git.reinitialize_git_service"), \
            patch.object(SettingsManager, "_reinitialize_workspace_deployer"):
        return manager.update_settings_with_warnings(payload)


def test_enabling_a_workflow_without_the_path_is_refused_before_any_change(manager):
    manager._settings.WORKSPACE_DEPLOYMENT_PATH = PATH

    # Clearing the path and enabling a workflow in one save
    with pytest.raises(jm.WorkspaceDeploymentPathRequiredError) as exc:
        _save(manager, {"workspace_deployment_path": "", "job_cluster_id": "cl-9", "enabled_jobs": [INSTALLED, WF]})

    assert exc.value.params == {"workflowId": WF}
    assert manager._settings.WORKSPACE_DEPLOYMENT_PATH == PATH  # nothing saved
    assert manager._settings.job_cluster_id is None
    manager._jobs.install_workflow.assert_not_called()
    manager._jobs.remove_workflow.assert_not_called()


def test_an_unknown_workflow_is_reported_as_unknown_not_as_the_path(manager):
    with pytest.raises(RuntimeError, match="'no_such_workflow' not found in available workflows"):
        _save(manager, {"enabled_jobs": [INSTALLED, "no_such_workflow"]})


def test_a_reinstall_refused_for_the_path_keeps_its_code(manager):
    """A job deleted in Databricks is reinstalled by the save; the refusal stays coded."""
    manager._settings.WORKSPACE_DEPLOYMENT_PATH = PATH
    manager._jobs.deployment_path_required.side_effect = lambda path: False
    manager._client.jobs.get.side_effect = Exception("job 4242 does not exist")
    manager._jobs.install_workflow.side_effect = jm.WorkspaceDeploymentPathRequiredError(INSTALLED)

    with pytest.raises(jm.WorkspaceDeploymentPathRequiredError):
        _save(manager, {"enabled_jobs": [INSTALLED]})


def test_disabling_without_the_path_still_works(manager):
    _save(manager, {"enabled_jobs": []})

    manager._jobs.remove_workflow.assert_called_once_with(4242)


def test_saving_a_new_path_redeploys_the_installed_workflows(manager):
    _, warnings = _save(manager, {"workspace_deployment_path": PATH + "/", "enabled_jobs": [INSTALLED]})

    assert manager._settings.WORKSPACE_DEPLOYMENT_PATH == PATH  # no trailing slash
    manager._jobs.job_code_outside.assert_called_once_with(4242, PATH)
    manager._jobs.redeploy_workflow.assert_called_once_with(INSTALLED, 4242)
    assert warnings == []


def test_saving_the_same_path_repairs_a_job_whose_code_is_elsewhere(manager):
    manager._settings.WORKSPACE_DEPLOYMENT_PATH = PATH

    _save(manager, {"workspace_deployment_path": PATH, "enabled_jobs": [INSTALLED]})

    manager._jobs.redeploy_workflow.assert_called_once_with(INSTALLED, 4242)


def test_a_job_already_under_the_path_is_not_redeployed(manager):
    manager._settings.WORKSPACE_DEPLOYMENT_PATH = PATH
    manager._jobs.job_code_outside.return_value = False

    _save(manager, {"workspace_deployment_path": PATH, "enabled_jobs": [INSTALLED]})

    manager._jobs.redeploy_workflow.assert_not_called()


def test_a_form_without_the_path_redeploys_nothing(manager):
    manager._settings.WORKSPACE_DEPLOYMENT_PATH = PATH

    _save(manager, {"databricks_catalog": "app_data"})

    manager._jobs.job_code_outside.assert_not_called()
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
