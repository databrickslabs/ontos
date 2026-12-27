"""Every packaged workflow runs code that ships with it (#1239).

"Data Product Sync" shipped a definition whose ``data_product_sync.py`` never existed,
so enabling it created a continuous job that could only fail. It is no longer
packaged. A deployment that had installed it can still remove it from the Jobs
screen, although it no longer appears among the available workflows.
"""
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from src.common.config import Settings
from src.controller.jobs_manager import JobsManager
from src.controller.settings_manager import SettingsManager
from src.db_models.workflow_installations import WorkflowInstallationDb

WORKFLOWS_ROOT = Path(__file__).resolve().parents[2] / "workflows"


# Packaged, but its code was never written either; not part of #1239 (see its PR).
KNOWN_MISSING_CODE = {"semantic_models_sync"}


def _definitions():
    for yaml_file in sorted(WORKFLOWS_ROOT.glob("*/*.yaml")):
        if yaml_file.stem != yaml_file.parent.name:
            continue
        marks = []
        if yaml_file.parent.name in KNOWN_MISSING_CODE:
            marks.append(pytest.mark.xfail(strict=True, reason="workflow code was never written"))
        yield pytest.param(yaml_file, id=yaml_file.parent.name, marks=marks)


def _code_files(definition: dict) -> list:
    files = []
    if definition.get("entrypoint"):
        files.append(definition["entrypoint"])
    for task in definition.get("tasks") or []:
        python_file = (task.get("spark_python_task") or {}).get("python_file")
        if python_file:
            files.append(python_file)
    return files


@pytest.mark.parametrize("yaml_file", list(_definitions()))
def test_a_packaged_workflow_references_files_that_exist(yaml_file):
    definition = yaml.safe_load(yaml_file.read_text()) or {}
    files = _code_files(definition)
    assert files, f"{yaml_file.parent.name} defines no code to run"
    for name in files:
        assert not name.startswith("/") and "://" not in name, (
            f"{yaml_file.parent.name}: {name} should be relative to its workflow directory"
        )
        assert (yaml_file.parent / name).is_file(), (
            f"{yaml_file.parent.name} references {name}, which is not packaged"
        )


def test_data_product_sync_is_not_available():
    jobs = JobsManager(db=MagicMock(), ws_client=MagicMock())

    assert "data_product_sync" not in {w["id"] for w in jobs.list_available_workflows()}


RETIRED_ID = "data_product_sync"
RETIRED_JOB_ID = 9191
KEPT_ID = "data_quality_checks"
KEPT_JOB_ID = 4242


@pytest.fixture
def manager(db_session):
    settings = MagicMock(spec=Settings)
    for name, field in Settings.model_fields.items():  # what get_settings reads
        setattr(settings, name, None if field.is_required() else field.default)
    settings.job_cluster_id = None
    settings.enabled_jobs = [KEPT_ID, RETIRED_ID]
    settings.DATABRICKS_CATALOG = "app_ontos"
    settings.DATABRICKS_SCHEMA = "app_ontos"
    settings.DATABRICKS_VOLUME = None
    settings.to_dict.return_value = {}
    manager = SettingsManager(db=db_session, settings=settings, workspace_client=MagicMock())
    jobs = MagicMock()
    jobs.list_available_workflows.return_value = [{"id": KEPT_ID}]
    # A continuous job keeps a run going, even when every run fails.
    jobs.get_workflow_statuses.return_value = {RETIRED_ID: {"is_running": True}}
    manager._jobs = jobs
    db_session.add(WorkflowInstallationDb(workflow_id=KEPT_ID, name="DQ checks", job_id=KEPT_JOB_ID))
    db_session.add(WorkflowInstallationDb(workflow_id=RETIRED_ID, name="Data Product Sync", job_id=RETIRED_JOB_ID))
    db_session.flush()
    return manager


def _save_jobs_screen(manager, enabled):
    with patch("src.common.git.reinitialize_git_service"):
        manager.update_settings({"job_cluster_id": None, "enabled_jobs": enabled})


def test_the_jobs_screen_removes_an_installed_workflow_that_is_no_longer_packaged(manager, db_session):
    # The Jobs screen only lists available workflows, so it never sends the retired one.
    _save_jobs_screen(manager, [KEPT_ID])

    manager._jobs.remove_workflow.assert_called_once_with(RETIRED_JOB_ID)
    manager._jobs.install_workflow.assert_not_called()


def test_a_retired_workflow_whose_job_is_gone_only_loses_its_record(manager, db_session):
    manager._client.jobs.get.side_effect = lambda job_id: (
        (_ for _ in ()).throw(Exception("not found")) if job_id == RETIRED_JOB_ID else MagicMock()
    )

    _save_jobs_screen(manager, [KEPT_ID])

    manager._jobs.remove_workflow.assert_not_called()
    remaining = {i.workflow_id for i in db_session.query(WorkflowInstallationDb).all()}
    assert remaining == {KEPT_ID}


def test_an_unknown_workflow_cannot_be_enabled(manager):
    with pytest.raises(RuntimeError, match="Workflow 'no_such_workflow' not found in available workflows"):
        _save_jobs_screen(manager, [KEPT_ID, "no_such_workflow"])
    manager._jobs.install_workflow.assert_not_called()


def test_a_workflow_missing_from_a_broken_package_is_not_removed(manager):
    """Only workflows Ontos retired count: an empty or broken package removes nothing."""
    manager._jobs.list_available_workflows.return_value = []
    manager._jobs.get_workflow_statuses.return_value = {KEPT_ID: {"is_running": True}}

    with pytest.raises(RuntimeError, match=f"Cannot disable running workflow\\(s\\): {KEPT_ID}"):
        _save_jobs_screen(manager, [])
    manager._jobs.remove_workflow.assert_not_called()

    manager._jobs.get_workflow_statuses.return_value = {}
    with pytest.raises(RuntimeError, match=f"Workflow '{KEPT_ID}' not found in available workflows"):
        _save_jobs_screen(manager, [])
    manager._jobs.remove_workflow.assert_called_once_with(RETIRED_JOB_ID)


def test_the_settings_list_installed_retired_workflows(manager):
    settings = manager.get_settings()

    assert settings["retired_workflows"] == [{"id": RETIRED_ID, "name": "Data Product Sync"}]
    assert RETIRED_ID in settings["enabled_jobs"]


def test_no_retired_workflows_when_none_is_installed(manager, db_session):
    db_session.query(WorkflowInstallationDb).filter_by(workflow_id=RETIRED_ID).delete()
    db_session.flush()

    assert manager.get_settings()["retired_workflows"] == []
