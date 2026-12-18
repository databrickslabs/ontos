"""Literal documented REST contracts with mocks; these do not prove live semantics."""
import sys
from types import ModuleType
from unittest.mock import Mock
from uuid import uuid4

import pytest
import yaml

from src.common.knowledge_remote import (
    KnowledgeRemote, KnowledgeCapabilityUnavailable, KnowledgeDriftError,
    page_patch, plan_owned_links,
)
from src.workflows.knowledge_page_sync import knowledge_page_sync as worker

PAGE = 'pages/3f2b8c1e-7a4d-4e6b-9c2f-1d5e8a7b6c90'
DOMAIN = 'domains/9d1c4b7a-2e3f-4a5b-8c6d-0e1f2a3b4c5d'
PARENT = PAGE + '/asset-link-categories/RELATED_ASSETS'
LINK = PARENT + '/asset-links/3f2b8c1e-7a4d-4e6b-9c2f-1d5e8a7b6c91'
TARGET = dict(asset_type='ASSET_TYPE_UC_TABLE', asset_scope_id=str(uuid4()), asset_id='catalog.schema.table')


@pytest.fixture
def remote():
    return KnowledgeRemote(Mock(), sleep=Mock())


def test_get_literal_path(remote):
    remote.client.api_client.do.return_value = dict(name=PAGE, body='external')
    assert remote.get_page(PAGE)['body'] == 'external'
    remote.client.api_client.do.assert_called_once_with(
        'GET', '/api/2.0/knowledge/' + PAGE,
        headers={'Accept': 'application/json', 'Content-Type': 'application/json'},
    )


def test_create_flat_body_query_and_checkpoint(remote):
    page = dict(domain=DOMAIN, display_name='Revenue', state='DRAFT')
    token = str(uuid4())
    remote.client.api_client.do.return_value = dict(page, name=PAGE)
    checkpoint = Mock()
    assert remote.create_page(page, token, checkpoint=checkpoint)['name'] == PAGE
    call = remote.client.api_client.do.call_args
    assert call.args == ('POST', '/api/2.0/knowledge/pages')
    assert call.kwargs['body'] == page
    assert call.kwargs['query'] == {'request_id': token}
    checkpoint.assert_called_once_with(dict(operation='create_page', request_id=token, page=dict(page, name=PAGE)))


def test_checkpoint_failure_retry_preserves_token(remote):
    token = str(uuid4())
    page = dict(domain=DOMAIN, display_name='Revenue')
    remote.client.api_client.do.return_value = dict(page, name=PAGE)
    with pytest.raises(OSError):
        remote.create_page(page, token, checkpoint=Mock(side_effect=OSError('persistence unavailable')))
    remote.create_page(page, token)
    assert [call.kwargs['query'] for call in remote.client.api_client.do.call_args_list] == [
        {'request_id': token}, {'request_id': token},
    ]


def test_bounded_rate_limit_retry(remote):
    error = RuntimeError('rate limit')
    error.error_code = 'TOO_MANY_REQUESTS'
    remote.client.api_client.do.side_effect = error
    with pytest.raises(RuntimeError, match='rate limit'):
        remote.create_page(dict(domain=DOMAIN, display_name='Revenue'), str(uuid4()))
    assert remote.client.api_client.do.call_count == 3
    assert [c.args[0] for c in remote.sleep.call_args_list] == [1, 2]
    assert len({c.kwargs['query']['request_id'] for c in remote.client.api_client.do.call_args_list}) == 1


def test_permission_and_not_found_not_retried(remote):
    error = RuntimeError('not found or not visible')
    error.error_code = 'NOT_FOUND'
    remote.client.api_client.do.side_effect = error
    with pytest.raises(RuntimeError):
        remote.get_link(LINK)
    assert remote.client.api_client.do.call_count == 1


@pytest.mark.parametrize('name', ['pages/invalid', PAGE + '?x=1', PAGE + '/../domains', 'https://other.invalid/pages'])
def test_invalid_resource_never_sent(remote, name):
    with pytest.raises(ValueError):
        remote.get_page(name)
    remote.client.api_client.do.assert_not_called()


@pytest.mark.parametrize('token', ['', PAGE.removeprefix('pages/').replace('-', ''), '00000000-0000-1000-8000-000000000000'])
def test_create_requires_persisted_uuid4(remote, token):
    with pytest.raises(ValueError):
        remote.create_page(dict(domain=DOMAIN, display_name='Revenue'), token)
    remote.client.api_client.do.assert_not_called()


def test_patch_preserves_unowned_fields():
    assert page_patch(dict(body='selected', owner_ids=['123'], description='external'), ['body']) == {'body': 'selected'}
    assert page_patch({'synonyms': []}, ['synonyms']) == {'synonyms': []}


@pytest.mark.parametrize('mask', [['*'], ['page.body'], ['name'], []])
def test_update_rejects_unsafe_mask(remote, mask):
    with pytest.raises(ValueError):
        remote.update_page(PAGE, {'body': 'new'}, mask, baseline={'body': 'old'})
    remote.client.api_client.do.assert_not_called()


def test_stale_owned_baseline_refuses_write(remote):
    remote.client.api_client.do.return_value = dict(name=PAGE, body='external change')
    with pytest.raises(KnowledgeDriftError):
        remote.update_page(PAGE, {'body': 'new'}, ['body'], baseline={'body': 'reviewed'})
    assert [call.args[0] for call in remote.client.api_client.do.call_args_list] == ['GET']


def test_matching_baseline_does_not_claim_atomicity(remote):
    remote.client.api_client.do.return_value = dict(name=PAGE, body='reviewed', description='unowned change')
    with pytest.raises(KnowledgeCapabilityUnavailable, match='conditional_update'):
        remote.update_page(PAGE, {'body': 'new'}, ['body'], baseline={'body': 'reviewed'})
    assert [call.args[0] for call in remote.client.api_client.do.call_args_list] == ['GET']


def test_create_link_flat_and_does_not_claim_ownership(remote):
    remote.client.api_client.do.return_value = dict(TARGET, name=LINK)
    checkpoint = Mock()
    assert remote.create_link(PARENT, TARGET, checkpoint=checkpoint)['name'] == LINK
    call = remote.client.api_client.do.call_args
    assert call.args == ('POST', '/api/2.0/knowledge/' + PARENT + '/asset-links')
    assert call.kwargs['body'] == TARGET
    assert checkpoint.call_args.args[0]['ownership'] == 'unknown'


def test_reconcile_immutable_owned_links_only():
    changed = dict(TARGET, asset_id='catalog.schema.other')
    adopted = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='owned')
    plan = plan_owned_links({LINK: adopted}, [changed, changed], parent=PARENT)
    assert plan['delete'] == [LINK]
    assert plan['create'] == [changed]
    assert plan['applicable'] is False
    assert plan_owned_links({LINK: TARGET}, [TARGET])['keep'] == [LINK]


def test_destructive_and_discovery_capabilities_unavailable(remote):
    with pytest.raises(KnowledgeCapabilityUnavailable):
        remote.delete_link(LINK)
    remote.client.api_client.do.assert_not_called()
    with pytest.raises(KnowledgeCapabilityUnavailable):
        remote.delete_page(PAGE)
    assert remote.capabilities()['list_links'] is False
    assert remote.capabilities()['conditional_update'] is False


def test_worker_delegates_only_id_db_client(monkeypatch):
    module = ModuleType('src.controller.knowledge_publications_manager')
    module.execute_queued = Mock(return_value={'status': 'succeeded'})
    monkeypatch.setitem(sys.modules, module.__name__, module)
    db, client = Mock(), Mock()
    assert worker.execute(db, 'durable-id', client) == {'status': 'succeeded'}
    module.execute_queued.assert_called_once_with(db, 'durable-id', client)
    with pytest.raises(ValueError):
        worker.execute(db, ' ', client)
    assert module.execute_queued.call_count == 1


def test_worker_manager_failure_is_not_swallowed_or_retried(monkeypatch):
    module = ModuleType('src.controller.knowledge_publications_manager')
    module.execute_queued = Mock(side_effect=RuntimeError('unavailable'))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    with pytest.raises(RuntimeError):
        worker.execute(Mock(), 'durable-id', Mock())
    assert module.execute_queued.call_count == 1


def test_job_yaml_and_parser_share_parameters():
    from pathlib import Path
    definition = yaml.safe_load(Path(worker.__file__).with_suffix('.yaml').read_text())
    assert definition['deploy_backend_source'] is True
    assert 'schedule' not in definition
    assert definition['tasks'][0]['max_retries'] == 0
    params = definition['parameters']
    assert 'publication_id' in params
    assert 'page' not in params and 'plan' not in params
    arguments = definition['tasks'][0]['spark_python_task']['parameters']
    assert set(arguments[::2]) == {'--' + name for name in params}


def test_backend_directory_and_archive(tmp_path):
    from zipfile import ZipFile
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src' / '__init__.py').touch()
    original = list(sys.path)
    try:
        assert worker._backend_path(str(tmp_path)) == str(tmp_path)
        bad_zip = tmp_path / 'bad.zip'
        with ZipFile(bad_zip, 'w') as archive:
            archive.writestr('../escape', 'no')
        with pytest.raises(RuntimeError, match='unsafe zip member'):
            worker._backend_path(str(bad_zip))
    finally:
        sys.path[:] = original


@pytest.mark.parametrize('status', ['succeeded', 'partial', 'queued', None])
def test_main_database_runtime_and_truthful_exit(monkeypatch, tmp_path, status):
    from databricks import sdk
    from sqlalchemy import orm
    from src.workflows.compliance_checks import compliance_checks as helpers
    import_path = Mock(return_value=str(tmp_path))
    monkeypatch.setattr(worker, '_backend_path', import_path)
    client = Mock()
    factory = Mock(return_value=client)
    monkeypatch.setattr(sdk, 'WorkspaceClient', factory)
    configure = Mock()
    monkeypatch.setattr(helpers, '_initialize_application_config', configure)
    engine = Mock()
    connect = Mock(return_value=engine)
    monkeypatch.setattr(helpers, 'create_engine_from_params', connect)
    monkeypatch.setattr(helpers, 'check_schema_revision', Mock())
    db = Mock()
    session = Mock()
    session.return_value.__enter__ = Mock(return_value=db)
    session.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(orm, 'sessionmaker', Mock(return_value=session))
    execute = Mock(return_value={'status': status})
    monkeypatch.setattr(worker, 'execute', execute)
    argv = ['--publication_id', 'durable-id', '--lakebase_instance_name', 'existing',
            '--postgres_host', 'db.local', '--postgres_db', 'ontos']
    if status == 'succeeded':
        worker.main(argv)
    else:
        with pytest.raises(RuntimeError, match='did not complete'):
            worker.main(argv)
    execute.assert_called_once_with(db, 'durable-id', client)
    engine.dispose.assert_called_once()
    db.commit.assert_not_called()
    connect.assert_called_once_with(ws_client=client, host='db.local', db='ontos', port='5432',
                                    schema='public', instance_name='existing')


def test_backend_archive_without_namespace_directory_entries(tmp_path):
    from pathlib import Path
    from zipfile import ZipFile
    import shutil
    archive_path = tmp_path / 'backend_src.zip'
    with ZipFile(archive_path, 'w') as archive:
        archive.writestr('src/__init__.py', '')
        archive.writestr('src/workflows/compliance_checks/compliance_checks.py', '')
    original = list(sys.path)
    root = None
    try:
        root = worker._backend_path(str(archive_path))
        assert Path(root, 'src/workflows/compliance_checks/compliance_checks.py').is_file()
        assert sys.path[0] == root
    finally:
        sys.path[:] = original
        if root:
            shutil.rmtree(root)


def test_live_general_domain_is_accepted(remote):
    domain = 'domains/system-general-domain-05d08df7-ae03-43ad-bbae-14babb530ec0'
    remote.client.api_client.do.return_value = {'name': PAGE, 'domain': domain}
    remote.create_page({'domain': domain, 'display_name': 'Governance'}, str(uuid4()))
    assert remote.client.api_client.do.call_args.kwargs['body']['domain'] == domain


def test_delete_requires_stable_owned_identity_and_durable_intent(remote):
    owned = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='owned')
    remote.client.api_client.do.side_effect = [dict(owned), {}]
    events = []
    def checkpoint(event):
        if event['status'] == 'delete_intent':
            assert remote.client.api_client.do.call_count == 1
        events.append(event)
    result = remote.delete_link(LINK, owned_link=owned, checkpoint=checkpoint)
    assert result == dict(operation='delete_link', name=LINK, status='delete_acknowledged', observation='unverified')
    assert remote.client.api_client.do.call_args.args == ('DELETE', '/api/2.0/knowledge/' + LINK)
    assert [event['status'] for event in events] == ['delete_intent', 'delete_acknowledged']


@pytest.mark.parametrize('change', [{'ownership': 'unknown'}, {'name': LINK + 'bad'}, {'create_time': ''}])
def test_unknown_link_ownership_never_deleted(remote, change):
    owned = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='owned')
    owned.update(change)
    with pytest.raises(KnowledgeCapabilityUnavailable):
        remote.delete_link(LINK, owned_link=owned, checkpoint=Mock())
    remote.client.api_client.do.assert_not_called()


def test_changed_owned_link_identity_never_deleted(remote):
    owned = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='owned')
    remote.client.api_client.do.return_value = dict(owned, asset_id='external.target')
    with pytest.raises(KnowledgeDriftError):
        remote.delete_link(LINK, owned_link=owned, checkpoint=Mock())
    assert remote.client.api_client.do.call_count == 1


def test_delete_checkpoint_failure_prevents_remote_delete(remote):
    owned = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='owned')
    remote.client.api_client.do.return_value = dict(owned)
    with pytest.raises(OSError):
        remote.delete_link(LINK, owned_link=owned, checkpoint=Mock(side_effect=OSError('db unavailable')))
    assert remote.client.api_client.do.call_count == 1


def test_job_deploys_full_backend_and_imports_from_archive_in_clean_process(tmp_path):
    """Real packaging and imports; mocked transport does not prove remote runtime."""
    import base64
    import os
    from pathlib import Path
    import subprocess
    from src.controller.jobs_manager import JobsManager
    from src.utils.workspace_deployer import WorkspaceDeployer
    client = Mock()
    deployer = WorkspaceDeployer(client, '/Workspace/ontos-validation')
    from types import SimpleNamespace
    settings = SimpleNamespace(WORKSPACE_DEPLOYMENT_PATH='/Workspace/ontos-validation')
    jobs = JobsManager(Mock(), client, workspace_deployer=deployer, settings=settings)
    definition = jobs._get_workflow_definition('knowledge_page_sync', job_cluster_id=None)
    assert definition['parameters']['backend_source_path'] == (
        '/Workspace/ontos-validation/knowledge_page_sync/backend_src.zip'
    )
    assert definition['tasks'][0]['spark_python_task']['python_file'] == (
        '/Workspace/ontos-validation/knowledge_page_sync/knowledge_page_sync.py'
    )
    jobs._deploy_workflow_code('knowledge_page_sync', definition)
    uploads = {call.kwargs['path']: base64.b64decode(call.kwargs['content'])
               for call in client.workspace.import_.call_args_list}
    base = '/Workspace/ontos-validation/knowledge_page_sync/'
    archive = tmp_path / 'backend_src.zip'
    archive.write_bytes(uploads[base + archive.name])
    entry = tmp_path / 'knowledge_page_sync.py'
    entry.write_bytes(uploads[base + entry.name])
    script = '''
import pathlib, runpy, sys
entry, archive = sys.argv[1:]
assert not any('ontos-913-executor' in item for item in sys.path)
namespace = runpy.run_path(entry, run_name='runner_packaging_test')
root = pathlib.Path(namespace['_backend_path'](archive)).resolve()
from src.controller import jobs_manager, delivery_outbox_manager
from src.common import knowledge_remote
from src.workflows.compliance_checks import compliance_checks
modules = [jobs_manager, delivery_outbox_manager, knowledge_remote, compliance_checks]
assert all(pathlib.Path(module.__file__).resolve().is_relative_to(root) for module in modules)
assert callable(compliance_checks.create_engine_from_params)
assert callable(compliance_checks._initialize_application_config)
assert callable(compliance_checks.check_schema_revision)
assert (root / 'alembic' / 'versions').is_dir()
import shutil
shutil.rmtree(root)
print('4 real packaged imports and schema scripts verified')
'''
    env = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
    result = subprocess.run([sys.executable, '-I', '-c', script, str(entry), str(archive)],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '4 real packaged imports and schema scripts verified' in result.stdout



def test_unknown_ownership_is_preserved_even_if_target_removed():
    known = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='unknown')
    plan = plan_owned_links({LINK: known}, [], parent=PARENT)
    assert plan['delete'] == []
    assert plan['preserve'] == [LINK]
    assert plan['applicable'] is False


def test_new_page_deduplication_does_not_confer_link_ownership():
    # A concurrent external writer can produce the returned identity first.
    known = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z')
    plan = plan_owned_links({LINK: known}, [TARGET], parent=PARENT)
    assert plan['keep'] == [LINK]
    assert plan['preserve'] == [LINK]
    assert plan['create'] == []
    assert plan['delete'] == []


@pytest.mark.parametrize('missing', ['name', 'create_time', 'ownership'])
def test_incomplete_adoption_identity_cannot_propose_delete(missing):
    known = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='owned')
    known.pop(missing)
    plan = plan_owned_links({LINK: known}, [], parent=PARENT)
    assert plan['delete'] == []
    assert plan['preserve'] == [LINK]


def test_destructive_plan_requires_explicit_scope_even_for_adopted_identity():
    adopted = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='owned')
    plan = plan_owned_links({LINK: adopted}, [])
    assert plan['delete'] == []
    assert plan['preserve'] == [LINK]


@pytest.mark.parametrize('other_parent', [
    PARENT.replace('RELATED_ASSETS', 'SOURCE'),
    PARENT.replace(PAGE, 'pages/3f2b8c1e-7a4d-4e6b-9c2f-1d5e8a7b6c92'),
])
def test_reconciliation_never_crosses_page_or_category(other_parent):
    adopted = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='owned')
    with pytest.raises(ValueError, match='outside the reviewed Page/category'):
        plan_owned_links({LINK: adopted}, [], parent=other_parent)


def test_adopted_link_replacement_is_only_a_dormant_immutable_proposal():
    adopted = dict(TARGET, name=LINK, create_time='2026-12-18T10:00:00Z', ownership='owned')
    replacement = dict(TARGET, asset_id='catalog.schema.replacement')
    plan = plan_owned_links({LINK: adopted}, [replacement], parent=PARENT)
    assert plan['delete'] == [LINK]
    assert plan['create'] == [replacement]
    assert plan['parent'] == PARENT
    assert plan['applicable'] is False
