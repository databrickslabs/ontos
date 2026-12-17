"""UC Bulk Import: an optional owner team for the drafts it creates (#1640).

Without it, imported products and contracts have no owner and only admins see
them. With ``owner_team_id`` set, each draft the job creates is owned by that
team. The app checks the team when the configuration is saved; the job checks
it again before it writes anything (the team may be deleted since).
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from src.common.database import Base
from src.controller.data_contracts_manager import DataContractsManager
from src.controller.data_products_manager import DataProductsManager
from src.controller.jobs_manager import (
    JOB_ARGUMENTS_NOT_UPDATED, JOB_SHAPE_UNEXPECTED, JobsManager, WorkflowConfigurationError,
)
from src.db_models.teams import TeamDb
from src.repositories.workflow_configurations_repository import workflow_configuration_repo

_pyspark_sql = ModuleType('pyspark.sql')
_pyspark_sql.SparkSession = MagicMock()
with patch.dict(sys.modules, {'pyspark': ModuleType('pyspark'), 'pyspark.sql': _pyspark_sql}):
    import src.workflows.uc_bulk_import.uc_bulk_import as job

TEAM_ID = 'team-1'
_TABLES = ['main.sales.orders']
_WORKFLOW_YAML = Path(job.__file__).with_name('uc_bulk_import.yaml')


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bulk_import.db'}")
    Base.metadata.create_all(bind=engine)
    with Session(engine) as db:
        db.add(TeamDb(id=TEAM_ID, name='sales-team', created_by='admin@example.com', updated_by='admin@example.com'))
        db.commit()
    yield engine
    engine.dispose()


def _objects(kind, name='sales'):
    return {name: [job.DiscoveredObject('TABLE', t, {f'data_{kind}_{name}': ''}) for t in _TABLES]}


def _products(engine, strategy='skip', owner_team_id=None):
    return job.create_products(
        engine, _objects('product'), strategy, None, None, owner_team_id=owner_team_id)


def _contracts(engine, strategy='skip', owner_team_id=None):
    return job.create_contracts(
        engine, _objects('contract'), strategy, None, None, owner_team_id=owner_team_id)


def _owners(engine, table):
    with engine.connect() as conn:
        return conn.execute(text(f'SELECT owner_team_id FROM {table}')).scalars().all()


# --- The job ------------------------------------------------------------------


def test_created_drafts_get_the_owner_team(engine):
    _products(engine, owner_team_id=TEAM_ID)
    _contracts(engine, owner_team_id=TEAM_ID)

    assert _owners(engine, 'data_products') == [TEAM_ID]
    assert _owners(engine, 'data_contracts') == [TEAM_ID]


def test_without_an_owner_team_the_drafts_stay_unowned(engine):
    _products(engine)
    _contracts(engine)

    assert _owners(engine, 'data_products') == [None]
    assert _owners(engine, 'data_contracts') == [None]


def test_team_members_see_the_imported_drafts(engine):
    _products(engine, owner_team_id=TEAM_ID)
    _contracts(engine, owner_team_id=TEAM_ID)

    with Session(engine) as db:
        products = DataProductsManager(db=db).list_products(
            is_admin=False, caller_email='member@example.com',
            caller_team_ids=[TEAM_ID], caller_project_ids=[])
        others = DataProductsManager(db=db).list_products(
            is_admin=False, caller_email='other@example.com',
            caller_team_ids=['other-team'], caller_project_ids=[])
        contracts = DataContractsManager(data_dir=Path('/tmp')).list_contracts_from_db(
            db, is_admin=False, caller_email='member@example.com', caller_team_ids={TEAM_ID})

    assert [p.name for p in products] == ['sales']
    assert others == []
    assert [c.name for c in contracts] == ['sales']


def test_update_keeps_the_owner_of_an_existing_draft(engine):
    _products(engine)
    _contracts(engine)

    _products(engine, strategy='update', owner_team_id=TEAM_ID)
    _contracts(engine, strategy='update', owner_team_id=TEAM_ID)

    assert _owners(engine, 'data_products') == [None]
    assert _owners(engine, 'data_contracts') == [None]


@pytest.mark.parametrize('value', [None, '', '   '])
def test_no_owner_team_is_none(engine, value):
    assert job.check_owner_team(engine, value) is None


def test_an_existing_owner_team_is_kept(engine):
    assert job.check_owner_team(engine, f' {TEAM_ID} ') == TEAM_ID


def test_a_missing_owner_team_is_refused(engine):
    with pytest.raises(ValueError, match='does not exist'):
        job.check_owner_team(engine, 'deleted-team')


def test_a_run_with_a_missing_owner_team_imports_nothing(engine):
    args = SimpleNamespace(owner_team_id='deleted-team')
    with patch.object(job, 'scan_catalog_tags') as scan:
        with pytest.raises(SystemExit) as exited:
            job.run_import(args, MagicMock(), engine, [], False, False, 'job')

    assert exited.value.code == 1
    scan.assert_not_called()
    assert _owners(engine, 'data_products') == []


def test_the_task_passes_the_owner_team_argument():
    definition = yaml.safe_load(_WORKFLOW_YAML.read_text())
    [task] = definition['tasks']
    arguments = task['spark_python_task']['parameters']

    i = arguments.index('--owner_team_id')
    assert arguments[i + 1] == '{{job.parameters.owner_team_id}}'
    assert definition['parameters']['owner_team_id'] == ''
    [parameter] = [p for p in definition['configurable_parameters'] if p['name'] == 'owner_team_id']
    assert (parameter['type'], parameter['required'], parameter['default']) == ('team', False, None)


def test_the_argument_defaults_to_no_team():
    argv = ['uc_bulk_import.py', '--entity_patterns', '[]', '--lakebase_instance_name', 'x',
            '--postgres_host', 'h', '--postgres_db', 'd']
    with patch.object(sys, 'argv', argv), patch.object(job, 'WorkspaceClient'), \
            patch.object(job, 'create_engine_from_params'), \
            patch.object(job, 'run_import') as run_import:
        job.main()

    assert run_import.call_args.args[0].owner_team_id == ''


# --- Saving the configuration -------------------------------------------------


def _manager(db_session):
    manager = JobsManager(db=db_session, ws_client=MagicMock())
    manager.sync_installed_workflow = MagicMock(return_value=None)
    manager.refresh_installed_job_parameters = MagicMock(return_value=False)
    # An installed job whose parameters the save changes (no installation exists here)
    manager._job_parameters_changed = MagicMock(return_value=True)
    return manager


def _saved(db_session):
    return workflow_configuration_repo.get_configuration_dict(db_session, workflow_id='uc_bulk_import')


def test_saving_an_existing_team_stores_it(db_session):
    db_session.add(TeamDb(id=TEAM_ID, name='sales-team', created_by='admin@example.com', updated_by='admin@example.com'))
    db_session.flush()
    manager = _manager(db_session)

    manager.update_workflow_configuration('uc_bulk_import', {'owner_team_id': f' {TEAM_ID} '})

    assert _saved(db_session)['owner_team_id'] == TEAM_ID


def test_saving_a_missing_team_is_refused_and_saves_nothing(db_session):
    manager = _manager(db_session)

    with pytest.raises(WorkflowConfigurationError) as refused:
        manager.update_workflow_configuration(
            'uc_bulk_import', {'owner_team_id': 'no-such-team', 'conflict_strategy': 'update'})

    assert refused.value.code == 'team_not_found'
    assert refused.value.params == {'parameter': 'owner_team_id', 'team_id': 'no-such-team'}
    assert _saved(db_session) is None
    manager.sync_installed_workflow.assert_not_called()


@pytest.mark.parametrize('value', [None, '', '  '])
def test_saving_no_team_stores_none(db_session, value):
    manager = _manager(db_session)

    manager.update_workflow_configuration('uc_bulk_import', {'owner_team_id': value})

    assert _saved(db_session)['owner_team_id'] is None


def test_saving_gives_an_installed_job_the_owner_team_argument(db_session):
    # A job installed before the setting lacks --owner_team_id in its task
    manager = _manager(db_session)

    manager.update_workflow_configuration('uc_bulk_import', {'conflict_strategy': 'skip'})

    manager.sync_installed_workflow.assert_called_once_with(
        'uc_bulk_import', required_arguments=['--owner_team_id'])
    manager.refresh_installed_job_parameters.assert_not_called()


def test_a_save_that_changes_no_job_parameter_makes_no_job_call(db_session):
    manager = _manager(db_session)
    manager._job_parameters_changed = MagicMock(return_value=False)

    saved = manager.update_workflow_configuration('uc_bulk_import', {'conflict_strategy': 'update'})

    manager.sync_installed_workflow.assert_not_called()
    assert saved.warnings == []


def test_other_workflows_get_no_task_arguments(db_session):
    # Their parameters reach the job through the save's own push (_push_job_settings)
    manager = _manager(db_session)

    saved = manager.update_workflow_configuration('uc_tag_sync', {'tag_sync_configs': []})

    manager.sync_installed_workflow.assert_not_called()
    assert saved.warnings == []


def test_the_saved_team_is_passed_to_the_job(db_session):
    db_session.add(TeamDb(id=TEAM_ID, name='sales-team', created_by='admin@example.com', updated_by='admin@example.com'))
    db_session.flush()
    manager = _manager(db_session)
    manager.update_workflow_configuration('uc_bulk_import', {'owner_team_id': TEAM_ID})

    assert manager.get_merged_job_parameters('uc_bulk_import')['owner_team_id'] == TEAM_ID


@pytest.mark.parametrize('sync', [
    MagicMock(side_effect=RuntimeError('PERMISSION_DENIED: no CAN_MANAGE on the job')),
    MagicMock(return_value=JOB_SHAPE_UNEXPECTED),
])
def test_a_job_that_cannot_be_updated_is_a_warning_and_the_save_stands(db_session, sync):
    manager = _manager(db_session)
    manager.sync_installed_workflow = sync

    saved = manager.update_workflow_configuration('uc_bulk_import', {'conflict_strategy': 'update'})

    assert [w['code'] for w in saved.warnings] == [JOB_ARGUMENTS_NOT_UPDATED]
    assert saved.warnings[0]['params'] == {
        'workflow_id': 'uc_bulk_import', 'arguments': ['--owner_team_id']}
    assert _saved(db_session)['conflict_strategy'] == 'update'


def test_an_updated_job_is_no_warning(db_session):
    saved = _manager(db_session).update_workflow_configuration(
        'uc_bulk_import', {'conflict_strategy': 'skip'})

    assert saved.warnings == []
