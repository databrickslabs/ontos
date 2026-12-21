"""Sync All writes every governance record to the Git working copy (#258).

Enabling the indirect mode on a system with data left the repository empty until
each record changed. ``DeliveryService.sync_all`` writes every record of each
type with a registered fetcher, and deletes the orphans: files of a record type
whose record is gone. Nothing is committed.
"""
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml

from src.common.git import GitService
from src.controller.data_products_manager import DataProductsManager
from src.controller.delivery_service import (
    DeliveryService,
    SyncInProgressError,
    SyncUnavailableError,
)
from src.controller.tags_manager import TagsManager
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_domains import DataDomain
from src.db_models.settings import AppRoleDb
from src.db_models.tags import TagDb, TagNamespaceDb
from src.file_models import FileModelRegistry

pytestmark = pytest.mark.usefixtures("seeded_product_types")

# Role ids are UUIDs: the permission check of the routes reads every role
ROLE_ID = '11111111-2222-3333-4444-555555555555'


@pytest.fixture
def cloned(tmp_path) -> GitService:
    no_hooks = tmp_path / 'no-hooks'
    no_hooks.mkdir()

    def run(*args, cwd=None):
        subprocess.run(('git', '-c', f'core.hooksPath={no_hooks}', '-c', 'user.email=t@example.com',
                        '-c', 'user.name=t', *args), cwd=cwd, check=True, capture_output=True)

    bare, seed = tmp_path / 'remote.git', tmp_path / 'seed'
    run('init', '--bare', '-b', 'main', str(bare))
    run('init', '-b', 'main', str(seed))
    for path, text in {
        # An orphan: a contract no longer in the database
        'contracts/retired-v1-0-0.yaml': 'apiVersion: ontos/v1\nkind: DataContract\nmetadata:\n  id: gone\n',
        # Not a record: left alone
        'contracts/README.yaml': 'title: contracts of the shop\n',
        # The shared file of before #255
        'config/domains.yaml': 'entity: {}\n',
        # A role file under a name the role no longer has
        'config/old-steward-role.yaml': f'apiVersion: ontos/v1\nkind: AppRole\nmetadata:\n  id: {ROLE_ID}\n',
    }.items():
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_text(text)
    run('add', '.', cwd=seed)
    run('commit', '-m', 'init', cwd=seed)
    run('push', str(bare), 'main', cwd=seed)
    settings = SimpleNamespace(
        DATABRICKS_VOLUME=str(tmp_path / 'volume'), DATABRICKS_CATALOG='main', DATABRICKS_SCHEMA='gov',
        GIT_WORK_DIR=None, GIT_REPO_URL=f'file://{bare}', GIT_BRANCH='main',
        GIT_USERNAME=None, GIT_PASSWORD=None,
    )
    service = GitService(settings)
    assert service.clone().clone_status.value == 'cloned'
    if hasattr(service, 'record_owned'):
        # The orphans are files this app wrote earlier, with these records
        service.record_owned('contracts/retired-v1-0-0.yaml', 'gone')
        service.record_owned('config/old-steward-role.yaml', ROLE_ID)
    return service


@pytest.fixture
def records(db_session):
    """Two contracts, a product, two domains (one a child), a role and a tag namespace."""
    db_session.add_all([
        DataContractDb(id='c1', name='Orders', version='1.0.0', status='draft', version_family_id='c1'),
        DataContractDb(id='c2', name='Orders', version='2.0.0', status='active', version_family_id='c1'),
        DataDomain(id='d1', name='Sales', created_by='t'),
        DataDomain(id='d2', name='Online Sales', parent_id='d1', created_by='t'),
        AppRoleDb(id=ROLE_ID, name='Steward', assigned_groups='["stewards"]', feature_permissions='{}'),
    ])
    namespace = TagNamespaceDb(id=uuid.uuid4(), name='Classification')
    namespace.tags = [TagDb(id=uuid.uuid4(), name='pii', status='active')]
    db_session.add(namespace)
    db_session.flush()
    products = DataProductsManager(db=db_session, ws_client=MagicMock(),
                                   notifications_manager=MagicMock(), tags_manager=TagsManager())
    product = products.create_product({
        "name": "Sales Orders", "version": "1.0.0", "productType": "source-aligned",
        "description": {"purpose": "Orders"},
    }, db=db_session, user="a@b.com")
    # Published: it keeps its creator's stamp (draft_owner_id), but isn't a personal draft
    from src.db_models.data_products import DataProductDb
    db_session.get(DataProductDb, product.id).status = 'active'
    db_session.flush()
    return SimpleNamespace(product_id=product.id, namespace_id=str(namespace.id))


@pytest.fixture
def service(cloned):
    return DeliveryService(settings=SimpleNamespace(), git_service=cloned)


def _files(repo: Path):
    return sorted(str(p.relative_to(repo)) for p in repo.rglob('*.yaml') if '.git' not in p.parts)


def _expected_files(db) -> set:
    files = set()
    for entity_type, fetcher in FileModelRegistry.fetchers().items():
        model = FileModelRegistry.get(entity_type)
        files |= {f"{model.SUBDIRECTORY}/{model.get_filename(record)}" for record in fetcher(db)}
    return files


def _doc(repo: Path, path: str):
    return yaml.safe_load((repo / path).read_text())


def test_sync_all_writes_every_record_and_deletes_the_orphans(service, cloned, records, db_session):
    result = service.sync_all(db_session)

    repo = cloned.repo_dir
    ours = {
        'config/classification-namespace.yaml',
        'config/online-sales-domain.yaml',
        'config/sales-domain.yaml',
        'config/steward-role.yaml',
        'contracts/orders-v1-0-0.yaml',
        'contracts/orders-v2-0-0.yaml',
        'products/sales-orders-v1-0-0.yaml',
    }
    # One file per record in the database (other tests may have left records),
    # and the file that isn't a record
    assert set(_files(repo)) == _expected_files(db_session) | {'contracts/README.yaml'}
    assert ours <= set(result.written)
    assert sorted(result.deleted) == [
        'config/domains.yaml', 'config/old-steward-role.yaml', 'contracts/retired-v1-0-0.yaml']
    assert result.errors == []
    assert result.unchanged == 0

    contract_doc = _doc(repo, 'contracts/orders-v2-0-0.yaml')
    assert (contract_doc['kind'], contract_doc['id'], contract_doc['version']) == (
        'DataContract', 'c2', '2.0.0')
    assert 'spec' not in contract_doc
    assert _doc(repo, 'config/online-sales-domain.yaml')['spec']['parentId'] == 'd1'
    assert _doc(repo, 'config/steward-role.yaml')['spec']['assignedGroups'] == ['stewards']
    assert _doc(repo, 'config/classification-namespace.yaml')['spec']['tags'] == [
        {'name': 'pii', 'status': 'active'}]
    product = _doc(repo, 'products/sales-orders-v1-0-0.yaml')
    assert (product['kind'], product['id'], product['name']) == ('DataProduct', records.product_id, 'Sales Orders')

    # Left in the working copy, uncommitted
    changes = {f.path: f.change_type for f in cloned.get_status().changed_files}
    assert changes['contracts/retired-v1-0-0.yaml'] == 'deleted'
    assert changes['contracts/orders-v1-0-0.yaml'] == 'added'
    assert service.last_sync_orphans == set(result.deleted)


def test_a_second_sync_finds_everything_unchanged(service, records, db_session):
    first = service.sync_all(db_session)

    again = service.sync_all(db_session)

    assert again.written == [] and again.deleted == [] and again.errors == []
    assert again.unchanged == len(first.written) >= 7


def test_a_record_that_cant_be_serialized_keeps_its_file(service, cloned, records, db_session, monkeypatch):
    service.sync_all(db_session)
    model = FileModelRegistry.get('DataDomain')
    real = model.to_yaml_dict.__func__

    def failing(cls, entity):
        if entity.id == 'd2':
            raise RuntimeError('boom')
        return real(cls, entity)

    monkeypatch.setattr(model, 'to_yaml_dict', classmethod(failing))

    result = service.sync_all(db_session)

    assert [(e['code'], e['entity_id']) for e in result.errors] == [('git_sync_serialize_failed', 'd2')]
    assert (cloned.repo_dir / 'config' / 'online-sales-domain.yaml').exists()
    assert result.deleted == []


def test_two_records_with_the_same_file_name_are_an_error_not_an_overwrite(service, cloned, db_session):
    db_session.add_all([DataDomain(id='d1', name='HR', created_by='t'),
                        DataDomain(id='d2', name='hr', created_by='t')])
    db_session.flush()

    result = service.sync_all(db_session)

    errors = [(e['code'], e['file']) for e in result.errors]
    assert errors == [('delivery_git_filename_taken', 'config/hr-domain.yaml')]
    assert _doc(cloned.repo_dir, 'config/hr-domain.yaml')['metadata']['id'] == 'd1'


def test_every_file_model_type_has_a_fetcher():
    assert set(FileModelRegistry.fetchers()) == set(FileModelRegistry.all())


def test_a_sync_while_one_runs_is_refused(service, db_session):
    service._sync_lock.acquire()
    try:
        assert service.is_syncing
        with pytest.raises(SyncInProgressError):
            service.sync_all(db_session)
    finally:
        service._sync_lock.release()
    assert not service.is_syncing


def test_a_sync_without_a_cloned_repository_is_refused(db_session):
    with pytest.raises(SyncUnavailableError):
        DeliveryService(settings=SimpleNamespace(), git_service=None).sync_all(db_session)


def test_the_sync_route_returns_the_counts(client, service, records, monkeypatch):
    monkeypatch.setattr('src.controller.delivery_service._delivery_service', service)

    response = client.post('/api/settings/git/sync')

    assert response.status_code == 200
    body = response.json()
    # The app's default roles are written too
    assert body['written'] >= 7 and (body['deleted'], body['errors']) == (3, 0)
    assert {'contracts/orders-v1-0-0.yaml', 'products/sales-orders-v1-0-0.yaml'} <= set(body['written_files'])
    assert 'contracts/retired-v1-0-0.yaml' in body['deleted_files']


def test_the_diff_marks_the_files_sync_all_deleted_as_orphaned(client, service, cloned, records, monkeypatch):
    monkeypatch.setattr('src.controller.delivery_service._delivery_service', service)
    client.post('/api/settings/git/sync')

    with patch('src.common.git.get_git_service', return_value=cloned):
        files = client.get('/api/settings/git/diff').json()['changed_files']

    orphaned = sorted(f['path'] for f in files if f['orphaned'])
    assert orphaned == ['config/domains.yaml', 'config/old-steward-role.yaml', 'contracts/retired-v1-0-0.yaml']
    assert not any(f['orphaned'] for f in files if f['change_type'] != 'deleted')


def test_the_sync_route_answers_409_while_a_sync_runs(client, service, monkeypatch):
    monkeypatch.setattr('src.controller.delivery_service._delivery_service', service)
    service._sync_lock.acquire()
    try:
        response = client.post('/api/settings/git/sync')
    finally:
        service._sync_lock.release()

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'git_sync_in_progress'


def test_the_orphans_are_kept_across_restarts_and_syncs_until_a_push(service, cloned, records, db_session):
    first = service.sync_all(db_session)
    # A restart: a new service on the same working copy, and a second sync that deletes nothing
    restarted = DeliveryService(settings=SimpleNamespace(), git_service=GitService(cloned._settings))
    again = restarted.sync_all(db_session)

    assert again.deleted == []
    assert restarted.last_sync_orphans == set(first.deleted)
    # Not an exported file
    assert 'ontos-orphans.json' not in {p.name for p in cloned.repo_dir.rglob('*') if '.git' not in p.parts}

    subprocess.run(['git', 'config', 'core.hooksPath', '/dev/null'], cwd=cloned.repo_dir, check=True)
    subprocess.run(['git', 'config', 'user.email', 'o@example.com'], cwd=cloned.repo_dir, check=True)
    subprocess.run(['git', 'config', 'user.name', 'o'], cwd=cloned.repo_dir, check=True)
    assert cloned.commit_and_push('sync').error_message is None
    assert restarted.last_sync_orphans == set()


def test_a_record_whose_file_cant_be_written_keeps_its_old_file_and_the_shared_file(
    service, cloned, db_session, monkeypatch,
):
    db_session.add(DataDomain(id='d1', name='HR', created_by='t'))
    db_session.flush()
    # Its file under an earlier name
    (cloned.repo_dir / 'config' / 'people-domain.yaml').write_text(
        'apiVersion: ontos/v1\nkind: DataDomain\nmetadata:\n  id: d1\n')
    real_save = cloned.save_yaml
    monkeypatch.setattr(cloned, 'save_yaml', lambda name, data, subdir=None, record_id=None: (
        False if name == 'hr-domain.yaml' else real_save(name, data, subdir=subdir, record_id=record_id)))

    result = service.sync_all(db_session)

    assert ('delivery_git_write_failed', 'config/hr-domain.yaml') in [
        (e['code'], e['file']) for e in result.errors]
    assert (cloned.repo_dir / 'config' / 'people-domain.yaml').exists()
    # The shared file of before #255 may still be the record's only copy
    assert (cloned.repo_dir / 'config' / 'domains.yaml').exists()
    assert 'config/domains.yaml' not in result.deleted


def test_a_delivery_during_a_sync_waits_for_it(service, cloned):
    import threading

    from src.controller.delivery_service import DeliveryChangeType, DeliveryMode, DeliveryPayload

    done = threading.Event()
    payload = DeliveryPayload(change_type=DeliveryChangeType.DOMAIN_CREATE, entity_type='DataDomain',
                              entity_id='d9', data={'entity': DataDomain(id='d9', name='Late', created_by='t')})

    def deliver():
        service.deliver(payload, modes=[DeliveryMode.INDIRECT])
        done.set()

    with service._git_lock:  # what a running Sync All holds
        worker = threading.Thread(target=deliver)
        worker.start()
        assert not done.wait(0.3)
        assert not (cloned.repo_dir / 'config' / 'late-domain.yaml').exists()
    worker.join(5)
    assert done.is_set()
    assert (cloned.repo_dir / 'config' / 'late-domain.yaml').exists()


def test_a_delivery_on_the_event_loop_during_a_sync_is_applied_after_it(service, cloned):
    """After the commit of an async route, the delivery runs on the event loop:
    waiting there for the sync would hold up every request."""
    import asyncio
    import threading
    import time

    from src.controller.delivery_service import DeliveryChangeType, DeliveryMode, DeliveryPayload

    held, release = threading.Event(), threading.Event()

    def running_sync():
        with service._git_lock:
            held.set()
            release.wait(5)

    holder = threading.Thread(target=running_sync)
    holder.start()
    assert held.wait(5)
    payload = DeliveryPayload(change_type=DeliveryChangeType.DOMAIN_CREATE, entity_type='DataDomain',
                              entity_id='d9', data={'entity': DataDomain(id='d9', name='Late', created_by='t')})

    async def on_the_loop():
        started = time.monotonic()
        results = service.deliver(payload, modes=[DeliveryMode.INDIRECT])
        return results.results[0], time.monotonic() - started

    try:
        result, took = asyncio.run(on_the_loop())
        assert result.success and result.details == {'deferred': True}
        assert took < 1
        assert not (cloned.repo_dir / 'config' / 'late-domain.yaml').exists()
    finally:
        release.set()
        holder.join(5)
    service._deferred.shutdown(wait=True)
    assert (cloned.repo_dir / 'config' / 'late-domain.yaml').exists()


def test_a_type_whose_records_cant_be_read_rolls_the_session_back(service):
    from sqlalchemy.exc import OperationalError

    from src.controller.delivery_service import SyncResult
    from src.file_models import DataDomainFileModel

    db = MagicMock()

    def broken(_db):
        raise OperationalError('SELECT', {}, Exception('boom'))

    result = SyncResult()
    service._sync_type(db, DataDomainFileModel, broken, result)

    assert [e['code'] for e in result.errors] == ['git_sync_read_failed']
    db.rollback.assert_called_once()


def test_a_push_waits_for_a_running_sync(client, service, cloned, monkeypatch):
    import threading

    monkeypatch.setattr('src.controller.delivery_service._delivery_service', service)
    cloned.save_text('note.yaml', 'a: 1\n', subdir='notes')
    real_push = cloned.commit_and_push
    pushing, responses = threading.Event(), []

    def commit_and_push(message=None):
        pushing.set()
        return real_push(message)

    monkeypatch.setattr(cloned, 'commit_and_push', commit_and_push)

    def push():
        with patch('src.common.git.get_git_service', return_value=cloned):
            responses.append(client.post('/api/settings/git/push', json={}))

    with service._git_lock:  # what a running Sync All holds
        pusher = threading.Thread(target=push)
        pusher.start()
        assert not pushing.wait(2), "pushed half way through a Sync All"
    pusher.join(10)

    assert pushing.is_set()
    assert responses[0].status_code == 200, responses[0].text


def test_a_shared_file_name_the_delivery_did_not_write_is_left_alone(service, cloned, records, db_session):
    (cloned.repo_dir / 'config' / 'domains.yaml').write_text('- name: our own list\n')

    result = service.sync_all(db_session)

    assert 'config/domains.yaml' not in result.deleted
    assert (cloned.repo_dir / 'config' / 'domains.yaml').exists()


# --- wagnercsantos (2026-12-16): Sync All deletes only what this app wrote ----------

ODCS_BY_A_TEAM = (
    'apiVersion: v3.0.2\nkind: DataContract\nid: 7f1c-team-orders\nname: Orders by the shop team\n'
    'version: 1.0.0\nstatus: active\n'
)


def _commit_by_a_team(cloned, path: str, text: str) -> None:
    """``path`` committed by someone else (as pulled from the remote)."""
    (cloned.repo_dir / path).write_text(text)
    git = ('git', '-c', 'core.hooksPath=/dev/null', '-c', 'user.email=team@example.com', '-c', 'user.name=team')
    subprocess.run((*git, 'add', path), cwd=cloned.repo_dir, check=True, capture_output=True)
    subprocess.run((*git, 'commit', '-m', 'our contract'), cwd=cloned.repo_dir, check=True, capture_output=True)


def test_a_hand_written_odcs_file_is_listed_as_unknown_and_left_on_disk(service, cloned, records, db_session):
    _commit_by_a_team(cloned, 'contracts/human-authored.yaml', ODCS_BY_A_TEAM)

    result = service.sync_all(db_session)

    assert 'contracts/human-authored.yaml' not in result.deleted
    assert (cloned.repo_dir / 'contracts' / 'human-authored.yaml').read_text() == ODCS_BY_A_TEAM
    body = result.to_dict()
    assert 'contracts/human-authored.yaml' in body['unknown_files']
    assert body['unknown'] == len(body['unknown_files'])
    assert {'code': 'git_sync_unknown_files_left', 'params': {
        'count': body['unknown'], 'files': ', '.join(body['unknown_files'])}} in body['notices']
    # Nothing to push for it
    assert 'contracts/human-authored.yaml' not in {f.path for f in cloned.get_status().changed_files}


def test_a_record_file_the_app_did_not_write_is_unknown_even_with_the_apps_format(
    service, cloned, records, db_session,
):
    """Not owned: committed by someone, not written by this app (e.g. a copy of one of its files)."""
    (cloned.repo_dir / 'contracts' / 'copied-v1-0-0.yaml').write_text(
        'apiVersion: ontos/v1\nkind: DataContract\nmetadata:\n  id: someone-elses\n')

    result = service.sync_all(db_session)

    assert 'contracts/copied-v1-0-0.yaml' in result.unknown
    assert (cloned.repo_dir / 'contracts' / 'copied-v1-0-0.yaml').exists()


def test_a_hand_written_file_under_a_records_file_name_is_not_written_over(service, cloned, records, db_session):
    (cloned.repo_dir / 'contracts' / 'orders-v1-0-0.yaml').write_text(ODCS_BY_A_TEAM)

    result = service.sync_all(db_session)

    assert ('delivery_git_filename_taken', 'contracts/orders-v1-0-0.yaml', 'c1') in [
        (e['code'], e['file'], e['entity_id']) for e in result.errors]
    assert (cloned.repo_dir / 'contracts' / 'orders-v1-0-0.yaml').read_text() == ODCS_BY_A_TEAM


def test_the_file_the_app_wrote_for_a_record_that_is_gone_is_deleted(service, cloned, records, db_session):
    service.sync_all(db_session)
    assert (cloned.repo_dir / 'contracts' / 'orders-v1-0-0.yaml').exists()
    db_session.delete(db_session.get(DataContractDb, 'c1'))
    db_session.flush()

    result = service.sync_all(db_session)

    assert 'contracts/orders-v1-0-0.yaml' in result.deleted
    assert not (cloned.repo_dir / 'contracts' / 'orders-v1-0-0.yaml').exists()
    assert 'contracts/orders-v1-0-0.yaml' not in cloned.owned_files()


def test_personal_drafts_are_not_published_and_their_files_are_kept(service, cloned, records, db_session):
    from src.db_models.data_products import DataProductDb

    db_session.add(DataContractDb(id='c-secret', name='Secret', version='0.1.0', status='draft',
                                  version_family_id='c-secret', draft_owner_id='alice@x.com'))
    product = db_session.get(DataProductDb, records.product_id)
    db_session.add(DataProductDb(id='p-secret', name='Secret Product', version='0.1.0', status='draft',
                                 version_family_id='p-secret', draft_owner_id='alice@x.com',
                                 product_type=product.product_type))
    db_session.flush()
    # A file a draft got before this rule, written by this app: kept, not an orphan
    (cloned.repo_dir / 'contracts' / 'old-secret-v0-1-0.yaml').write_text(
        'apiVersion: ontos/v1\nkind: DataContract\nmetadata:\n  id: c-secret\n')
    cloned.record_owned('contracts/old-secret-v0-1-0.yaml', 'c-secret')

    result = service.sync_all(db_session)

    assert not (cloned.repo_dir / 'contracts' / 'secret-v0-1-0.yaml').exists()
    assert not (cloned.repo_dir / 'products' / 'secret-product-v0-1-0.yaml').exists()
    assert not any('secret' in path for path in result.written)
    assert (cloned.repo_dir / 'contracts' / 'old-secret-v0-1-0.yaml').exists()
    assert 'contracts/old-secret-v0-1-0.yaml' not in result.deleted + result.unknown
    assert (cloned.repo_dir / 'contracts' / 'orders-v2-0-0.yaml').exists()


def test_a_type_with_no_records_deletes_none_of_its_files(service, cloned, records, db_session, monkeypatch):
    service.sync_all(db_session)
    written = sorted(p.name for p in (cloned.repo_dir / 'contracts').glob('*.yaml'))
    assert 'orders-v1-0-0.yaml' in written
    monkeypatch.setitem(FileModelRegistry._fetchers, 'DataContract', lambda _db: [])

    result = service.sync_all(db_session)

    assert not any(path.startswith('contracts/') for path in result.deleted)
    assert sorted(p.name for p in (cloned.repo_dir / 'contracts').glob('*.yaml')) == written
    assert result.by_type['DataContract'].get('prune_skipped') is True
    assert {'code': 'git_sync_no_records_files_kept', 'params': {'entity_type': 'DataContract'}} in (
        result.to_dict()['notices'])


def test_a_type_with_no_records_and_no_files_has_no_notice(service, cloned, records, db_session, monkeypatch):
    """``config/`` holds domains, roles and tags: no domain at all, but role files, is no notice."""
    monkeypatch.setitem(FileModelRegistry._fetchers, 'DataDomain', lambda _db: [])
    (cloned.repo_dir / 'config' / 'domains.yaml').unlink()

    result = service.sync_all(db_session)

    assert 'prune_skipped' not in result.by_type['DataDomain']
    assert not any(n['code'] == 'git_sync_no_records_files_kept' for n in result.to_dict()['notices'])


def test_a_type_whose_read_fails_keeps_its_files(service, cloned, records, db_session, monkeypatch):
    service.sync_all(db_session)

    def broken(_db):
        raise RuntimeError('boom')

    monkeypatch.setitem(FileModelRegistry._fetchers, 'DataContract', broken)

    result = service.sync_all(db_session)

    assert [e['code'] for e in result.errors] == ['git_sync_read_failed']
    assert (cloned.repo_dir / 'contracts' / 'orders-v1-0-0.yaml').exists()


def test_the_sync_route_codes_an_unexpected_failure(client, service, monkeypatch):
    monkeypatch.setattr('src.controller.delivery_service._delivery_service', service)

    def boom(_db):
        raise RuntimeError('boom')

    monkeypatch.setattr(service, 'sync_all', boom)

    response = client.post('/api/settings/git/sync')

    assert response.status_code == 500
    assert response.json()['detail']['code'] == 'git_sync_failed'


def test_a_live_records_file_is_not_taken_over_by_another_with_the_same_file_name(service, cloned, db_session):
    """Isaac: the file stays the record's that has it, whatever the read order."""
    db_session.add(DataDomain(id='d2', name='hr', created_by='t'))
    db_session.flush()
    service.sync_all(db_session)
    assert _doc(cloned.repo_dir, 'config/hr-domain.yaml')['metadata']['id'] == 'd2'
    db_session.add(DataDomain(id='d1', name='HR', created_by='t'))  # read first (by name)
    db_session.flush()

    for _ in range(2):
        result = service.sync_all(db_session)
        assert _doc(cloned.repo_dir, 'config/hr-domain.yaml')['metadata']['id'] == 'd2'
        assert ('delivery_git_filename_taken', 'd1') in [(e['code'], e['entity_id']) for e in result.errors]


def test_an_unchanged_file_someone_else_committed_is_not_claimed(service, cloned, records, db_session):
    """Isaac: a file equal to what the app would write isn't taken for one it wrote."""
    service.sync_all(db_session)
    owned = cloned.owned_files()
    path = 'config/sales-domain.yaml'
    cloned.record_owned(path, None)  # as if someone else committed exactly this file

    service.sync_all(db_session)

    assert path not in cloned.owned_files()
    assert set(cloned.owned_files()) == set(owned) - {path}


def test_a_cyclic_contract_hierarchy_keeps_the_previous_git_file(service, cloned, db_session):
    from src.db_models.data_contracts import SchemaObjectDb, SchemaPropertyDb

    contract = DataContractDb(id='cycle-contract', name='Event Payload', version='1.0.0', status='active')
    obj = SchemaObjectDb(id='cycle-object', name='events', logical_type='object')
    prop = SchemaPropertyDb(id='cycle-property', name='payload', logical_type='object')
    obj.properties = [prop]
    contract.schema_objects = [obj]
    db_session.add(contract)
    db_session.flush()
    first = service.sync_all(db_session)
    assert first.errors == []
    path = cloned.repo_dir / 'contracts/event-payload-v1-0-0.yaml'
    before = path.read_bytes()

    prop.parent_property_id = prop.id
    db_session.flush()
    result = service.sync_all(db_session)

    assert [(error['code'], error['entity_id']) for error in result.errors] == [
        ('git_sync_serialize_failed', contract.id),
    ]
    assert path.read_bytes() == before
    assert result.deleted == []
