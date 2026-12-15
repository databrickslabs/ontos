"""Scheduled jobs persist the parameters Ontos injects into manual runs (#1301)."""
from types import SimpleNamespace
from unittest.mock import MagicMock

_SETTINGS = SimpleNamespace(DATABRICKS_CLIENT_ID='sp-app-id', WORKSPACE_DEPLOYMENT_PATH=None,
                          WORKSPACE_APP_PATH=None)

from src.controller.jobs_manager import JobsManager
from src.repositories.workflow_configurations_repository import workflow_configuration_repo
from src.repositories.workflow_installations_repository import workflow_installation_repo


def _defaults(parameters):
    return {parameter.name: parameter.default for parameter in parameters}


def test_persisted_defaults_merge_yaml_saved_config_and_database_parameters():
    manager = JobsManager(db=MagicMock(), ws_client=MagicMock(), settings=_SETTINGS)
    manager.get_merged_job_parameters = MagicMock(return_value={
        'tag_sync_configs': '[{"entity_type":"semantic_assignment"}]',
        'lakebase_instance_name': 'projects/app/branches/production/endpoints/primary',
    })
    workflow = {
        'parameters': {
            'tag_sync_configs': '[]',
            'lakebase_instance_name': '',
            'dry_run': 'false',
        }
    }

    persisted = _defaults(
        manager._job_parameters('uc_tag_sync', workflow)
    )

    assert persisted == {
        'tag_sync_configs': '[{"entity_type":"semantic_assignment"}]',
        'lakebase_instance_name': 'projects/app/branches/production/endpoints/primary',
        'dry_run': 'false',
    }


def test_install_uses_effective_parameters_as_job_defaults(monkeypatch):
    db = MagicMock()
    client = MagicMock()
    client.jobs.create.return_value = SimpleNamespace(job_id=123)
    manager = JobsManager(db=db, ws_client=client, settings=_SETTINGS)
    workflow = {'name': 'Scheduled', 'tasks': [], 'parameters': {'database': ''}}
    manager._get_workflow_definition = MagicMock(return_value=workflow)
    manager._build_tasks_from_definition = MagicMock(return_value=[])
    manager._job_parameters = MagicMock(return_value=['effective'])
    monkeypatch.setattr(workflow_installation_repo, 'create', MagicMock())

    assert manager.install_workflow('scheduled') == 123

    assert client.jobs.create.call_args.kwargs['parameters'] == ['effective']
    manager._job_parameters.assert_called_once_with(
        'scheduled', workflow
    )


def _save_installed(monkeypatch, job_parameters):
    """Save uc_tag_sync on an installed job; ``job_parameters`` are what
    _job_parameters returns for the stored config, the new one and the push."""
    db = MagicMock()
    client = MagicMock()
    manager = JobsManager(db=db, ws_client=client, settings=_SETTINGS)
    workflow = {'parameters': {'tag_sync_configs': '[]'}}
    manager._get_workflow_definition = MagicMock(return_value=workflow)
    manager._job_parameters = MagicMock(side_effect=job_parameters)
    monkeypatch.setattr(workflow_configuration_repo, 'upsert', MagicMock())
    monkeypatch.setattr(
        workflow_configuration_repo,
        'get_configuration_dict',
        MagicMock(return_value={'tag_sync_configs': []}),
    )
    monkeypatch.setattr(
        workflow_installation_repo,
        'get_by_workflow_id',
        MagicMock(return_value=SimpleNamespace(job_id=456)),
    )

    monkeypatch.setattr(workflow_configuration_repo, 'get_version', MagicMock(return_value=0))
    monkeypatch.setattr(workflow_configuration_repo, 'compare_and_set', MagicMock(return_value=1))
    manager.update_workflow_configuration(
        'uc_tag_sync', {'tag_sync_configs': []}, expected_version=0,
    )
    return client


def test_saving_configuration_refreshes_installed_job_defaults(monkeypatch):
    client = _save_installed(monkeypatch, [['old'], ['effective'], ['effective']])

    update = client.jobs.update.call_args.kwargs
    assert update['job_id'] == 456
    assert update['new_settings'].parameters == ['effective']


def test_a_save_that_leaves_the_job_defaults_as_they_are_makes_no_job_call(monkeypatch):
    """#1095 review: pushing on every save needs the service principal for no change."""
    client = _save_installed(monkeypatch, [['effective'], ['effective']])
    client.jobs.update.assert_not_called()


def test_manual_ad_hoc_parameters_still_win():
    manager = JobsManager(db=MagicMock(), ws_client=MagicMock())
    manager.get_workflow_configuration = MagicMock(
        return_value={'dry_run': 'false', 'limit': '100'}
    )

    merged = manager.get_merged_job_parameters(
        'uc_tag_sync', ad_hoc_params={'dry_run': 'true'}
    )

    assert merged == {'dry_run': 'true', 'limit': '100'}
