"""Indirect delivery: one file per record, and deletes remove the file (#255).

Domains, roles and tag namespaces each shared one file (``config/domains.yaml``
...), which every change overwrote with the changed record alone, and a delete
wrote the entity instead of removing its file. Now each record has a file of its
own, a ``*_DELETE`` removes it once the delete commits, and a working copy that
still has a shared file is migrated to per-record files.
"""
import json
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from sqlalchemy.orm import Session

from src.common.delivery_mixin import DeliveryMixin
from src.common.git import GitService
from src.controller.delivery_service import (
    DeliveryChangeType,
    DeliveryMode,
    DeliveryPayload,
    DeliveryResult,
    DeliveryResults,
    DeliveryService,
    is_raw_change_file_of,
)
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_domains import DataDomain
from src.db_models.data_products import DataProductDb
from src.db_models.settings import AppRoleDb
from src.db_models.tags import TagDb, TagNamespaceDb
from src.file_models import (
    DataContractFileModel,
    DataDomainFileModel,
    FileModelRegistry,
    RoleFileModel,
    TagFileModel,
)
from src.file_models.base import record_filename_stem, safe_filename_stem
from src.file_models.legacy_migration import migrate_legacy_shared_files, run_legacy_migration


# --- file models ----------------------------------------------------------------------

def test_domains_roles_and_tag_namespaces_have_one_file_each():
    for model in (DataDomainFileModel, RoleFileModel, TagFileModel):
        assert model.ONE_FILE_PER_RECORD is True, model
        assert model.SUBDIRECTORY == 'config'

    assert DataDomainFileModel.get_filename(DataDomain(name='HR')) == 'hr-domain.yaml'
    assert RoleFileModel.get_filename(AppRoleDb(name='Admin')) == 'admin-role.yaml'
    assert TagFileModel.get_filename(TagNamespaceDb(name='Classification')) == 'classification-namespace.yaml'


@pytest.mark.parametrize('name, stem', [
    ('Data Governance Officer', 'data-governance-officer'),
    ('../../etc/passwd', 'etc-passwd'),
    ('Finance & Risk / EMEA', 'finance-risk-emea'),
    ('  ', 'unnamed'),
    (None, 'unnamed'),
    ('.hidden', 'hidden'),
])
def test_a_file_name_is_made_safe(name, stem):
    assert safe_filename_stem(name, 'unnamed') == stem


def test_a_name_with_nothing_left_for_a_file_name_takes_the_record_id():
    assert record_filename_stem('HR', 'd1') == 'hr'
    assert record_filename_stem('財務', 'D-1') == 'unnamed-d-1'
    assert record_filename_stem('★★', None) == 'unnamed'
    names = {DataDomainFileModel.get_filename(DataDomain(id=i, name=n))
             for i, n in (('d1', '財務'), ('d2', '人事'))}
    assert names == {'unnamed-d1-domain.yaml', 'unnamed-d2-domain.yaml'}
    assert RoleFileModel.get_filename(AppRoleDb(id='r1', name='管理者')) == 'unnamed-r1-role.yaml'
    assert TagFileModel.get_filename(TagNamespaceDb(id='n1', name='分類')) == 'unnamed-n1-namespace.yaml'


def test_a_role_file_holds_its_columns_as_yaml_lists_and_maps():
    role = AppRoleDb(
        id='r1', name='Steward', description='Stewards data',
        assigned_groups=json.dumps(['stewards']), assigned_users='[]',
        feature_permissions=json.dumps({'data-domains': 'Read/Write'}),
        home_sections='[]', hidden_nav_features=json.dumps(['compliance']),
        approval_privileges='{}', deployment_policy=None,
        is_admin=False, can_adopt_entity_ids=False,
    )

    spec = yaml.safe_load(RoleFileModel.serialize(role))['spec']

    assert spec == {
        'name': 'Steward',
        'description': 'Stewards data',
        'featurePermissions': {'data-domains': 'Read/Write'},
        'assignedGroups': ['stewards'],
        'hiddenNavFeatures': ['compliance'],
    }


def test_a_namespace_file_holds_its_tags():
    namespace = TagNamespaceDb(id=uuid.uuid4(), name='classification', description='Levels')
    parent = TagDb(id=uuid.uuid4(), name='sensitive', status='active')
    child = TagDb(id=uuid.uuid4(), name='pii', status='active', possible_values=['yes', 'no'],
                  parent_id=parent.id)
    namespace.tags = [child, parent]

    spec = yaml.safe_load(TagFileModel.serialize(namespace))['spec']

    assert spec['name'] == 'classification'
    assert spec['tags'] == [
        {'name': 'pii', 'possibleValues': ['yes', 'no'], 'status': 'active', 'parent': 'sensitive'},
        {'name': 'sensitive', 'status': 'active'},
    ]


def test_a_domain_file_holds_its_columns():
    domain = DataDomain(id='d2', name='Payroll', description='Pay', parent_id='d1', created_by='a@x.io')

    document = yaml.safe_load(DataDomainFileModel.serialize(domain))

    assert document['kind'] == 'DataDomain'
    assert document['metadata']['id'] == 'd2'
    assert document['spec'] == {'name': 'Payroll', 'description': 'Pay', 'parentId': 'd1',
                                'createdBy': 'a@x.io'}


# --- _deliver_indirect ---------------------------------------------------------------

class FakeGit:
    """The GitService calls of a delivery, on a dict of files."""

    def __init__(self):
        self.is_cloned = True
        self.files = {}
        self.fail_delete = False

    def save_yaml(self, filename, data, subdir=None, record_id=None):
        self.files[(subdir, filename)] = data
        return True

    def has_file(self, filename, subdir=None):
        return (subdir, filename) in self.files

    def delete_file(self, filename, subdir=None):
        if self.fail_delete:
            return False
        return self.files.pop((subdir, filename), None) is not None

    def list_files(self, pattern='*.yaml', subdir=None):
        return [name for (directory, name) in self.files if directory == subdir]

    def load_text(self, filename, subdir=None):
        data = self.files.get((subdir, filename))
        return None if data is None else yaml.safe_dump(data)


@pytest.fixture
def git():
    return FakeGit()


@pytest.fixture
def service(git):
    return DeliveryService(settings=SimpleNamespace(), git_service=git)


def _deliver(service, change_type, entity_type, entity_id, **data):
    return service._deliver_indirect(DeliveryPayload(
        change_type=change_type, entity_type=entity_type, entity_id=entity_id, data=data,
    ))


def test_a_create_writes_the_record_file_and_keeps_the_others(service, git):
    hr = DataDomain(id='d1', name='HR')
    finance = DataDomain(id='d2', name='Finance')

    assert _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd1', entity=hr).success
    assert _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd2', entity=finance).success

    assert set(git.files) == {('config', 'hr-domain.yaml'), ('config', 'finance-domain.yaml')}
    assert git.files[('config', 'hr-domain.yaml')]['spec']['name'] == 'HR'


def test_an_update_overwrites_the_record_file(service, git):
    role = AppRoleDb(id='r1', name='Admin', description='before', assigned_groups='[]',
                     feature_permissions='{}', is_admin=True)
    _deliver(service, DeliveryChangeType.ROLE_CREATE, 'AppRole', 'r1', entity=role)
    role.description = 'after'

    result = _deliver(service, DeliveryChangeType.ROLE_UPDATE, 'AppRole', 'r1', entity=role)

    assert result.success and result.details['filename'] == 'admin-role.yaml'
    assert list(git.files) == [('config', 'admin-role.yaml')]
    assert git.files[('config', 'admin-role.yaml')]['spec']['description'] == 'after'


def test_a_renamed_record_replaces_its_file_under_the_old_name(service, git):
    domain = DataDomain(id='d1', name='HR')
    _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd1', entity=domain)
    _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd2', entity=DataDomain(id='d2', name='Sales'))
    domain.name = 'People'

    result = _deliver(service, DeliveryChangeType.DOMAIN_UPDATE, 'DataDomain', 'd1', entity=domain)

    assert result.success and result.details['replaced'] == ['hr-domain.yaml']
    assert set(git.files) == {('config', 'people-domain.yaml'), ('config', 'sales-domain.yaml')}


def test_a_record_whose_file_name_is_taken_by_another_is_not_written(service, git):
    _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd1', entity=DataDomain(id='d1', name='HR'))

    result = _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd2', entity=DataDomain(id='d2', name='hr'))

    assert not result.success
    assert result.details['error_code'] == 'delivery_git_filename_taken'
    assert result.details['error_params'] == {'file': 'config/hr-domain.yaml'}
    assert git.files[('config', 'hr-domain.yaml')]['metadata']['id'] == 'd1'


def test_a_file_of_another_kind_under_the_same_name_is_not_written_over(service, git):
    """Not a record of this one, and not a file the app wrote: left as it is (#1961 review)."""
    git.files[('config', 'hr-domain.yaml')] = {'kind': 'Note', 'metadata': {'id': 'n1'}}

    result = _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd1', entity=DataDomain(id='d1', name='HR'))

    assert not result.success and result.details['error_code'] == 'delivery_git_filename_taken'
    assert git.files[('config', 'hr-domain.yaml')]['kind'] == 'Note'


def test_a_delete_also_removes_the_files_the_record_had_under_other_names(service, git):
    git.files[('config', 'hr-domain.yaml')] = {'kind': 'DataDomain', 'metadata': {'id': 'd1'}}
    git.files[('config', 'old-hr-domain.yaml')] = {'kind': 'DataDomain', 'metadata': {'id': 'd1'}}
    git.files[('config', 'sales-domain.yaml')] = {'kind': 'DataDomain', 'metadata': {'id': 'd2'}}
    git.files[('config', 'd1-role.yaml')] = {'kind': 'AppRole', 'metadata': {'id': 'd1'}}

    # No file name: it couldn't be made when the delete was queued
    result = _deliver(service, DeliveryChangeType.DOMAIN_DELETE, 'DataDomain', 'd1', filename=None)

    assert result.success
    assert sorted(result.details['deleted']) == ['hr-domain.yaml', 'old-hr-domain.yaml']
    assert set(git.files) == {('config', 'sales-domain.yaml'), ('config', 'd1-role.yaml')}


def test_a_delete_leaves_the_file_of_another_record_under_its_file_name(service, git):
    _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd1', entity=DataDomain(id='d1', name='HR'))
    # 'hr' makes the same file name: its write was refused, it has no file
    refused = _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd2', entity=DataDomain(id='d2', name='hr'))
    assert not refused.success

    result = _deliver(service, DeliveryChangeType.DOMAIN_DELETE, 'DataDomain', 'd2', filename='hr-domain.yaml')

    assert result.success and result.details['deleted'] == []
    assert git.files[('config', 'hr-domain.yaml')]['metadata']['id'] == 'd1'


def test_a_product_file_is_found_by_its_odps_id(service, git):
    git.files[('products', 'sales-v1-0-0.yaml')] = {'apiVersion': 'v1.0.0', 'kind': 'DataProduct', 'id': 'p1'}

    result = _deliver(service, DeliveryChangeType.PRODUCT_DELETE, 'DataProduct', 'p1', filename='renamed-v1-0-0.yaml')

    assert result.success and result.details['deleted'] == ['sales-v1-0-0.yaml']


def test_a_record_whose_session_is_gone_is_read_again(service, git, db_session):
    namespace = TagNamespaceDb(id=uuid.uuid4(), name='Classification')
    namespace.tags = [TagDb(id=uuid.uuid4(), name='pii', status='active')]
    db_session.add(namespace)
    db_session.flush()
    db_session.expire(namespace)
    db_session.expunge(namespace)  # detached, its columns and tags not loaded
    with pytest.raises(Exception):
        namespace.name  # what a delivery after the request ran into

    result = _deliver(service, DeliveryChangeType.TAG_UPDATE, 'TagNamespace', 'ns-1', entity=namespace)

    assert result.success, result.error
    spec = git.files[('config', 'classification-namespace.yaml')]['spec']
    assert [tag['name'] for tag in spec['tags']] == ['pii']


@pytest.mark.parametrize('change_type, entity_type, subdir, filename', [
    (DeliveryChangeType.CONTRACT_DELETE, 'DataContract', 'contracts', 'orders-v1-0-0.yaml'),
    (DeliveryChangeType.PRODUCT_DELETE, 'DataProduct', 'products', 'sales-v1-0-0.yaml'),
    (DeliveryChangeType.DOMAIN_DELETE, 'DataDomain', 'config', 'hr-domain.yaml'),
    (DeliveryChangeType.ROLE_DELETE, 'AppRole', 'config', 'admin-role.yaml'),
    (DeliveryChangeType.TAG_DELETE, 'TagNamespace', 'config', 'pii-namespace.yaml'),
])
def test_a_delete_removes_the_record_file_only(service, git, change_type, entity_type, subdir, filename):
    git.files[(subdir, filename)] = {'kept': False}
    git.files[(subdir, 'other.yaml')] = {'kept': True}

    result = _deliver(service, change_type, entity_type, 'id-1', filename=filename)

    assert result.success, result.error
    assert result.details['deleted'] == [filename]
    assert list(git.files) == [(subdir, 'other.yaml')]


def test_a_delete_without_a_file_name_takes_it_from_the_entity(service, git):
    contract = DataContractDb(id='c1', name='Orders', version='2.0')
    git.files[('contracts', DataContractFileModel.get_filename(contract))] = {}

    result = _deliver(service, DeliveryChangeType.CONTRACT_DELETE, 'DataContract', 'c1', entity=contract)

    assert result.success and result.details['deleted'] == ['orders-v2-0.yaml']
    assert git.files == {}


def test_a_delete_of_a_file_already_gone_succeeds(service, git):
    result = _deliver(service, DeliveryChangeType.DOMAIN_DELETE, 'DataDomain', 'd1', filename='hr-domain.yaml')

    assert result.success
    assert result.details['deleted'] == []
    assert result.message == 'Nothing to delete in Git repository'


def test_a_delete_that_fails_is_a_coded_failure(service, git):
    git.files[('config', 'hr-domain.yaml')] = {}
    git.fail_delete = True

    result = _deliver(service, DeliveryChangeType.DOMAIN_DELETE, 'DataDomain', 'd1', filename='hr-domain.yaml')

    assert not result.success
    assert result.details['error_code'] == 'delivery_git_delete_failed'
    assert result.details['error_params'] == {'files': 'config/hr-domain.yaml'}


def test_an_entity_type_without_a_file_model_is_written_as_a_raw_change(service, git):
    result = _deliver(service, DeliveryChangeType.GRANT, 'Widget', 'w-1', principal='a@x.io')

    assert result.success
    (subdir, filename), = git.files
    assert subdir == 'changes' and is_raw_change_file_of(filename, 'w-1')
    assert git.files[(subdir, filename)]['data'] == {'principal': 'a@x.io'}
    assert git.files[(subdir, filename)]['entityType'] == 'Widget'


def test_a_delete_of_an_entity_type_without_a_file_model_removes_its_raw_change_files(service, git):
    git.files[('changes', 'grant-w-1-20260101120000.yaml')] = {}
    git.files[('changes', 'revoke-w-1-20260102120000.yaml')] = {}
    git.files[('changes', 'grant-w-10-20260101120000.yaml')] = {}  # another entity
    git.files[('changes', 'grant-w-1-notes.yaml')] = {}  # not a change file

    result = _deliver(service, DeliveryChangeType.TAG_DELETE, 'Widget', 'w-1')

    assert result.success
    assert sorted(result.details['deleted']) == [
        'grant-w-1-20260101120000.yaml', 'revoke-w-1-20260102120000.yaml']
    assert set(git.files) == {('changes', 'grant-w-10-20260101120000.yaml'),
                              ('changes', 'grant-w-1-notes.yaml')}


def test_a_file_model_shared_by_all_records_is_refused_rather_than_overwritten(service, git, monkeypatch):
    monkeypatch.setattr(DataDomainFileModel, 'ONE_FILE_PER_RECORD', False)
    git.files[('config', 'domains.yaml')] = {'items': ['HR', 'Finance']}

    result = _deliver(service, DeliveryChangeType.DOMAIN_UPDATE, 'DataDomain', 'd1', entity=DataDomain(name='HR'))

    assert not result.success
    assert result.details['error_code'] == 'delivery_shared_file_unsupported'
    assert git.files == {('config', 'domains.yaml'): {'items': ['HR', 'Finance']}}


# --- the managers' deletes -----------------------------------------------------------

@pytest.fixture
def committing_session(db_session):
    """A session whose commits are kept and whose rollback drops only what
    wasn't committed, as on a real database."""
    session = Session(bind=db_session.connection(), join_transaction_mode="create_savepoint")
    yield session
    session.close()


@pytest.fixture
def delivered(monkeypatch):
    """The payloads delivered, with the indirect mode active."""
    payloads = []

    def deliver(payload, modes=None):
        payloads.append(payload)
        results = DeliveryResults()
        results.add(DeliveryResult(success=True, mode=DeliveryMode.INDIRECT,
                                   change_type=payload.change_type,
                                   entity_type=payload.entity_type, entity_id=payload.entity_id))
        return results

    service = SimpleNamespace(get_active_modes=lambda: [DeliveryMode.INDIRECT], deliver=deliver)
    monkeypatch.setattr('src.controller.delivery_service.get_delivery_service', lambda: service)
    return payloads


def _deletes(payloads):
    return [(p.change_type, p.entity_id, p.data['filename']) for p in payloads]


def test_a_deleted_domain_and_its_children_have_their_files_deleted_after_the_commit(
    committing_session, delivered,
):
    from src.controller.data_domains_manager import DataDomainManager
    from src.repositories.data_domain_repository import data_domain_repo

    db = committing_session
    hr, payroll = str(uuid.uuid4()), str(uuid.uuid4())
    db.add_all([
        DataDomain(id=hr, name='HR', created_by='t'),
        DataDomain(id=payroll, name='Payroll', parent_id=hr, created_by='t'),
    ])
    db.commit()

    # The change log entry commits the delete; the delivery follows that commit
    DataDomainManager(repository=data_domain_repo).delete_domain(db, uuid.UUID(hr), current_user_id='a@x.io')
    db.commit()

    assert _deletes(delivered) == [
        (DeliveryChangeType.DOMAIN_DELETE, hr, 'hr-domain.yaml'),
        (DeliveryChangeType.DOMAIN_DELETE, payroll, 'payroll-domain.yaml'),
    ]
    assert delivered[0].user == 'a@x.io'


def test_a_delete_rolled_back_removes_no_file(committing_session, delivered):
    db = committing_session
    domain = DataDomain(id=str(uuid.uuid4()), name='HR', created_by='t')
    db.add(domain)
    db.commit()
    mixin = DeliveryMixin()
    mixin.DELIVERY_ENTITY_TYPE = 'DataDomain'

    assert mixin._queue_delivery(domain, DeliveryChangeType.DOMAIN_DELETE, db=db)
    db.delete(domain)
    db.flush()
    db.rollback()

    assert delivered == []


def test_a_deleted_tag_namespace_has_its_file_deleted(committing_session, delivered):
    from src.controller.tags_manager import TagsManager

    db = committing_session
    namespace = TagNamespaceDb(id=uuid.uuid4(), name='Classification')
    db.add(namespace)
    db.commit()

    assert TagsManager().delete_namespace(db, namespace_id=namespace.id)

    assert _deletes(delivered) == [
        (DeliveryChangeType.TAG_DELETE, str(namespace.id), 'classification-namespace.yaml')]


def test_a_deleted_role_has_its_file_deleted(committing_session, delivered):
    from src.controller.settings_manager import SettingsManager

    db = committing_session
    db.add(AppRoleDb(id='r1', name='Data Steward', assigned_groups='[]', feature_permissions='{}'))
    db.commit()
    manager = SettingsManager(db=db, settings=MagicMock(), workspace_client=MagicMock())

    assert manager.delete_app_role('r1', user='a@x.io')

    assert _deletes(delivered) == [(DeliveryChangeType.ROLE_DELETE, 'r1', 'data-steward-role.yaml')]
    assert delivered[0].user == 'a@x.io'


def test_a_created_role_is_delivered_through_the_mixin(committing_session, delivered):
    from src.controller.settings_manager import SettingsManager
    from src.models.settings import AppRoleCreate

    manager = SettingsManager(db=committing_session, settings=MagicMock(), workspace_client=MagicMock())
    manager.create_app_role(AppRoleCreate(name='Auditor', assigned_groups=[], feature_permissions={}))

    assert [(p.change_type, p.entity_type) for p in delivered] == [
        (DeliveryChangeType.ROLE_CREATE, 'AppRole')]
    assert RoleFileModel.get_filename(delivered[0].data['entity']) == 'auditor-role.yaml'


def test_a_deleted_contract_has_its_file_deleted_after_the_commit(committing_session, delivered):
    from src.controller.data_contracts_manager import DataContractsManager

    db = committing_session
    db.add(DataContractDb(id='c1', name='Orders', version='1.0.0', status='draft',
                          version_family_id='c1'))
    db.commit()

    # The change log entry commits the delete; the delivery follows that commit
    DataContractsManager(data_dir=Path('/tmp')).delete_contract_from_db(db, 'c1', current_user='a@x.io')
    db.commit()

    assert _deletes(delivered) == [(DeliveryChangeType.CONTRACT_DELETE, 'c1', 'orders-v1-0-0.yaml')]


def test_a_deleted_product_has_its_file_deleted(committing_session, delivered):
    from src.controller.data_products_manager import DataProductsManager

    db = committing_session
    db.add(DataProductDb(id='p1', name='Sales Orders', version='1.0.0', status='draft',
                         version_family_id='p1'))
    db.commit()

    assert DataProductsManager(db=db, tags_manager=MagicMock()).delete_product('p1', user='a@x.io')

    assert _deletes(delivered) == [(DeliveryChangeType.PRODUCT_DELETE, 'p1', 'sales-orders-v1-0-0.yaml')]


def test_a_product_delete_that_removes_nothing_leaves_no_delivery_behind(committing_session, delivered, monkeypatch):
    from src.controller.data_products_manager import DataProductsManager

    db = committing_session
    db.add(DataProductDb(id='p1', name='Sales Orders', version='1.0.0', status='draft',
                         version_family_id='p1'))
    db.commit()
    manager = DataProductsManager(db=db, tags_manager=MagicMock())
    monkeypatch.setattr(manager._repo, 'remove', lambda db, id: None)

    assert manager.delete_product('p1', user='a@x.io') is False
    db.commit()  # a later, unrelated commit

    assert delivered == []


def test_a_tag_change_delivers_its_namespace_again(committing_session, delivered):
    from src.controller.tags_manager import TagsManager
    from src.models.tags import TagCreate

    db = committing_session
    namespace = TagNamespaceDb(id=uuid.uuid4(), name='Classification')
    db.add(namespace)
    db.commit()
    manager = TagsManager()

    tag = manager.create_tag(db, tag_in=TagCreate(name='pii', namespace_id=namespace.id), user_email='a@x.io')
    manager.delete_tag(db, tag_id=tag.id)

    assert [(p.change_type, p.entity_id) for p in delivered] == [
        (DeliveryChangeType.TAG_UPDATE, str(namespace.id)),
        (DeliveryChangeType.TAG_UPDATE, str(namespace.id)),
    ]
    assert delivered[0].user == 'a@x.io'


def test_no_delivery_is_queued_when_no_mode_is_active(monkeypatch):
    service = SimpleNamespace(get_active_modes=lambda: [], deliver=MagicMock())
    monkeypatch.setattr('src.controller.delivery_service.get_delivery_service', lambda: service)
    mixin = DeliveryMixin()
    mixin.DELIVERY_ENTITY_TYPE = 'DataDomain'

    assert mixin._queue_delivery(DataDomain(id='d1', name='HR'), DeliveryChangeType.DOMAIN_DELETE) is False
    service.deliver.assert_not_called()


# --- migration of the shared files ---------------------------------------------------

@pytest.fixture
def cloned(tmp_path):
    """A GitService with a clone of a bare repository on local disk."""
    no_hooks = tmp_path / 'no-hooks'
    no_hooks.mkdir()

    def run(*args, cwd=None):
        subprocess.run(('git', '-c', f'core.hooksPath={no_hooks}', *args), cwd=cwd, check=True,
                       capture_output=True)

    bare, seed = tmp_path / 'remote.git', tmp_path / 'seed'
    run('init', '--bare', '-b', 'main', str(bare))
    run('init', '-b', 'main', str(seed))
    (seed / 'config').mkdir()
    # What the delivery left before #255: the last record changed, as an ORM dump
    (seed / 'config' / 'domains.yaml').write_text(
        'entity: !!python/object:src.db_models.data_domains.DataDomain\n  name: HR\n')
    (seed / 'config' / 'roles.yaml').write_text('entity: {}\n')
    run('add', '.', cwd=seed)
    run('-c', 'user.email=t@example.com', '-c', 'user.name=t', 'commit', '-m', 'init', cwd=seed)
    run('push', str(bare), 'main', cwd=seed)
    settings = SimpleNamespace(
        # A local directory: the working copy is <it>/git-export
        DATABRICKS_VOLUME=str(tmp_path / 'volume'), DATABRICKS_CATALOG='main', DATABRICKS_SCHEMA='gov',
        GIT_WORK_DIR=None, GIT_REPO_URL=f'file://{bare}', GIT_BRANCH='main',
        GIT_USERNAME=None, GIT_PASSWORD=None,
    )
    service = GitService(settings)
    status = service.clone()
    assert service.is_cloned, status.error_message
    return service


def test_the_shared_files_are_replaced_by_one_file_per_record(cloned, db_session):
    db_session.add_all([
        DataDomain(id='d1', name='HR', created_by='t'),
        DataDomain(id='d2', name='Finance', created_by='t'),
        AppRoleDb(id='r1', name='Admin', assigned_groups='["admins"]', feature_permissions='{}'),
    ])
    db_session.flush()
    config = cloned.repo_dir / 'config'

    result = migrate_legacy_shared_files(cloned, db_session)

    assert sorted(result.migrated) == ['config/domains.yaml', 'config/roles.yaml']
    assert result.errors == []
    assert not (config / 'domains.yaml').exists() and not (config / 'roles.yaml').exists()
    names = {p.name for p in config.iterdir()}
    assert {'hr-domain.yaml', 'finance-domain.yaml', 'admin-role.yaml'} <= names
    assert yaml.safe_load((config / 'hr-domain.yaml').read_text())['metadata']['id'] == 'd1'
    assert yaml.safe_load((config / 'admin-role.yaml').read_text())['spec']['assignedGroups'] == ['admins']
    # tags.yaml was never there: no namespace file is written
    assert not any(name.endswith('-namespace.yaml') for name in names)
    # Left in the working copy, for the admin to push
    changed = {f.path: f.change_type for f in cloned.get_status().changed_files}
    assert changed['config/domains.yaml'] == 'deleted'
    assert changed['config/hr-domain.yaml'] == 'added'


def test_a_migrated_repository_is_left_alone(cloned, db_session):
    db_session.add(DataDomain(id='d1', name='HR', created_by='t'))
    db_session.flush()
    migrate_legacy_shared_files(cloned, db_session)
    (cloned.repo_dir / 'config' / 'hr-domain.yaml').unlink()

    again = migrate_legacy_shared_files(cloned, db_session)

    assert again.migrated == [] and again.written == []
    assert not (cloned.repo_dir / 'config' / 'hr-domain.yaml').exists()


def test_a_shared_file_stays_when_a_record_file_cant_be_written(cloned, db_session, monkeypatch):
    db_session.add(DataDomain(id='d1', name='HR', created_by='t'))
    db_session.flush()
    real_save = cloned.save_yaml
    monkeypatch.setattr(cloned, 'save_yaml', lambda name, data, subdir=None, record_id=None: (
        False if name == 'hr-domain.yaml' else real_save(name, data, subdir=subdir, record_id=record_id)))

    result = migrate_legacy_shared_files(cloned, db_session)

    assert 'config/hr-domain.yaml' in result.errors
    assert 'config/domains.yaml' not in result.migrated
    assert (cloned.repo_dir / 'config' / 'domains.yaml').exists()


def test_a_shared_file_removed_by_another_run_counts_as_migrated(cloned, db_session, monkeypatch):
    real_delete = cloned.delete_file

    def removed_meanwhile(name, subdir=None):
        real_delete(name, subdir=subdir)
        return False  # the other run removed it first

    monkeypatch.setattr(cloned, 'delete_file', removed_meanwhile)

    result = migrate_legacy_shared_files(cloned, db_session)

    assert sorted(result.migrated) == ['config/domains.yaml', 'config/roles.yaml']
    assert result.errors == []


def test_every_file_model_with_a_shared_file_can_be_migrated():
    shared = {t for t, m in FileModelRegistry.all().items() if m.LEGACY_SHARED_FILENAME}
    assert shared == {'DataDomain', 'AppRole', 'TagNamespace'}
    assert all(FileModelRegistry.get_fetcher(t) for t in shared)


def test_a_shared_file_the_delivery_did_not_write_is_left_alone(cloned, db_session):
    db_session.add(DataDomain(id='d1', name='HR', created_by='t'))
    db_session.flush()
    # A user's own file under the name: a list, no top-level "entity:"
    (cloned.repo_dir / 'config' / 'domains.yaml').write_text('- name: HR\n  entity: x\n')

    result = migrate_legacy_shared_files(cloned, db_session)

    assert result.migrated == ['config/roles.yaml']
    assert (cloned.repo_dir / 'config' / 'domains.yaml').exists()
    assert not (cloned.repo_dir / 'config' / 'hr-domain.yaml').exists()


def test_records_that_make_one_file_name_keep_the_shared_file(cloned, db_session):
    db_session.add_all([
        DataDomain(id='d1', name='HR', created_by='t'),
        DataDomain(id='d2', name='hr', created_by='t'),
    ])
    db_session.flush()

    result = migrate_legacy_shared_files(cloned, db_session)

    assert 'config/domains.yaml' not in result.migrated
    assert 'config/hr-domain.yaml' in result.errors
    assert (cloned.repo_dir / 'config' / 'domains.yaml').exists()
    # The first record's file is not written over by the second
    written = yaml.safe_load((cloned.repo_dir / 'config' / 'hr-domain.yaml').read_text())
    assert written['metadata']['id'] in ('d1', 'd2')
    assert written['spec']['name'] == {'d1': 'HR', 'd2': 'hr'}[written['metadata']['id']]


@pytest.mark.parametrize('indirect', [False, True])
def test_the_migration_runs_only_while_the_indirect_delivery_is_on(cloned, db_session, monkeypatch, indirect):
    monkeypatch.setattr('src.common.config.get_settings',
                        lambda: SimpleNamespace(DELIVERY_MODE_INDIRECT=indirect))

    result = run_legacy_migration(cloned, db_session)

    assert (result is not None) is indirect
    assert (cloned.repo_dir / 'config' / 'domains.yaml').exists() is not indirect


def test_the_tag_routes_queue_the_namespace_delivery_in_the_background(committing_session, delivered):
    """wagnercsantos (2026-12-16): the tag routes are ``async def``; delivering inline
    ran the Git write (and its wait for the working-copy lock) on the event loop.
    Each route queues it as a background task, which runs after the response."""
    import asyncio

    from fastapi import BackgroundTasks

    from src.controller.tags_manager import TagsManager
    from src.models.tags import TagCreate, TagUpdate
    from src.routes import tags_routes

    db = committing_session
    namespace = TagNamespaceDb(id=uuid.uuid4(), name='Classification')
    db.add(namespace)
    db.commit()
    manager = TagsManager()
    user = SimpleNamespace(email='a@x.io', username='a')

    def call(route, **kwargs):
        tasks = BackgroundTasks()
        result = asyncio.run(route(
            request=MagicMock(), db=db, current_user=user, audit_manager=MagicMock(),
            audit_user=user, manager=manager, background_tasks=tasks, _=None, **kwargs,
        ))
        assert delivered == [], f"{route.__name__} delivered inline"
        assert len(tasks.tasks) == 1, f"{route.__name__} queued {len(tasks.tasks)} tasks"
        asyncio.run(tasks())  # what Starlette runs after the response
        assert [(p.change_type, p.entity_id) for p in delivered] == [
            (DeliveryChangeType.TAG_UPDATE, str(namespace.id)),
        ]
        delivered.clear()
        return result

    tag = call(tags_routes.create_tag, tag_in=TagCreate(name='pii', namespace_id=namespace.id))
    call(tags_routes.update_tag, tag_id=tag.id, tag_in=TagUpdate(description='personal data'))
    call(tags_routes.delete_tag, tag_id=tag.id)


# --- Isaac review: the delete deliveries of the async delete routes -------------------

def _ran(tasks, delivered):
    """Run the queued tasks as Starlette does after the response; what they delivered."""
    import asyncio

    assert delivered == [], "delivered inline"
    assert len(tasks.tasks) == 1, f"{len(tasks.tasks)} tasks queued"
    asyncio.run(tasks())
    return _deletes(delivered)


def test_an_after_commit_delivery_goes_to_the_background_tasks(committing_session, delivered):
    from fastapi import BackgroundTasks

    db = committing_session
    tasks = BackgroundTasks()
    mixin = DeliveryMixin()
    mixin.DELIVERY_ENTITY_TYPE = 'DataDomain'
    snapshot = {'id': 'd1', 'name': 'HR', 'filename': 'hr-domain.yaml'}

    assert mixin._queue_delivery(snapshot, DeliveryChangeType.DOMAIN_DELETE, db=db, background_tasks=tasks)
    assert tasks.tasks == []  # nothing before the commit
    db.commit()

    assert _ran(tasks, delivered) == [(DeliveryChangeType.DOMAIN_DELETE, 'd1', 'hr-domain.yaml')]


def test_the_namespace_delete_route_delivers_in_the_background_with_the_user(committing_session, delivered):
    import asyncio

    from fastapi import BackgroundTasks

    from src.controller.tags_manager import TagsManager
    from src.routes import tags_routes

    db = committing_session
    namespace = TagNamespaceDb(id=uuid.uuid4(), name='Classification')
    db.add(namespace)
    db.commit()
    user = SimpleNamespace(email='a@x.io', username='a')
    tasks = BackgroundTasks()

    asyncio.run(tags_routes.delete_tag_namespace(
        namespace_id=namespace.id, request=MagicMock(), db=db, current_user=user,
        audit_manager=MagicMock(), audit_user=user, manager=TagsManager(),
        background_tasks=tasks, _=None,
    ))

    assert _ran(tasks, delivered) == [
        (DeliveryChangeType.TAG_DELETE, str(namespace.id), 'classification-namespace.yaml')]
    assert delivered[0].user == 'a@x.io'


def test_a_role_delete_delivers_in_the_background(committing_session, delivered):
    from fastapi import BackgroundTasks

    from src.controller.settings_manager import SettingsManager

    db = committing_session
    db.add(AppRoleDb(id='r1', name='Data Steward', assigned_groups='[]', feature_permissions='{}'))
    db.commit()
    tasks = BackgroundTasks()
    manager = SettingsManager(db=db, settings=MagicMock(), workspace_client=MagicMock())

    assert manager.delete_app_role('r1', user='a@x.io', background_tasks=tasks)

    assert _ran(tasks, delivered) == [(DeliveryChangeType.ROLE_DELETE, 'r1', 'data-steward-role.yaml')]


def test_a_contract_delete_delivers_in_the_background(committing_session, delivered):
    from fastapi import BackgroundTasks

    from src.controller.data_contracts_manager import DataContractsManager

    db = committing_session
    db.add(DataContractDb(id='c1', name='Orders', version='1.0.0', status='draft',
                          version_family_id='c1'))
    db.commit()
    tasks = BackgroundTasks()

    DataContractsManager(data_dir=Path('/tmp')).delete_contract_from_db(
        db, 'c1', current_user='a@x.io', background_tasks=tasks)
    db.commit()

    assert _ran(tasks, delivered) == [(DeliveryChangeType.CONTRACT_DELETE, 'c1', 'orders-v1-0-0.yaml')]


def test_a_product_delete_delivers_in_the_background(committing_session, delivered):
    from fastapi import BackgroundTasks

    from src.controller.data_products_manager import DataProductsManager

    db = committing_session
    db.add(DataProductDb(id='p1', name='Sales Orders', version='1.0.0', status='draft',
                         version_family_id='p1'))
    db.commit()
    tasks = BackgroundTasks()

    assert DataProductsManager(db=db, tags_manager=MagicMock()).delete_product(
        'p1', user='a@x.io', background_tasks=tasks)

    assert _ran(tasks, delivered) == [(DeliveryChangeType.PRODUCT_DELETE, 'p1', 'sales-orders-v1-0-0.yaml')]


@pytest.mark.parametrize("module,route,call", [
    ('src.routes.tags_routes', 'delete_tag_namespace', 'delete_namespace'),
    ('src.routes.settings_routes', 'delete_role', 'delete_app_role'),
    ('src.routes.data_contracts_routes', 'delete_contract', 'delete_contract_from_db'),
    ('src.routes.data_product_routes', 'delete_data_product', 'delete_product'),
])
def test_the_async_delete_routes_hand_their_background_tasks_on(module, route, call):
    import importlib
    import inspect
    import re

    source = inspect.getsource(getattr(importlib.import_module(module), route))
    assert 'background_tasks: BackgroundTasks' in source
    invocation = re.search(rf'{call}\((.*?)\n\s*\)', source, re.S)
    assert invocation and 'background_tasks=background_tasks' in invocation.group(1), route


def test_an_id_less_document_is_no_record_id():
    from src.controller.delivery_service import _document_id

    assert _document_id({'metadata': {'id': 'None'}}) is None
    assert _document_id({'metadata': {'id': ''}, 'id': None}) is None
    assert _document_id({'metadata': {'id': 'r1'}}) == 'r1'



# --- wagnercsantos (2026-12-16): personal drafts never go to the shared repository ----

def test_the_delivery_of_a_personal_draft_contract_writes_no_file(service, git):
    draft = DataContractDb(id='c9', name='Secret', version='0.1.0', status='draft',
                           version_family_id='c9', draft_owner_id='alice@x.com')

    result = _deliver(service, DeliveryChangeType.CONTRACT_CREATE, 'DataContract', 'c9', entity=draft)

    assert result.success and result.details == {'skipped': True, 'code': 'delivery_personal_draft'}
    assert git.files == {}


def test_the_delivery_of_a_personal_draft_product_writes_no_file(service, git):
    draft = DataProductDb(id='p9', name='Secret', version='0.1.0', status='draft',
                          version_family_id='p9', draft_owner_id='alice@x.com')

    result = _deliver(service, DeliveryChangeType.PRODUCT_CREATE, 'DataProduct', 'p9', entity=draft)

    assert result.success and result.details['skipped'] is True
    assert git.files == {}


@pytest.mark.parametrize('manager_type,entity', [
    ('DataContract', DataContractDb(id='c9', name='Secret', version='0.1.0', status='draft', draft_owner_id='alice@x.com')),
    ('DataProduct', DataProductDb(id='p9', name='Secret', version='0.1.0', status='draft', draft_owner_id='alice@x.com')),
])
def test_a_personal_draft_is_not_queued_for_delivery(delivered, manager_type, entity):
    mixin = DeliveryMixin()
    mixin.DELIVERY_ENTITY_TYPE = manager_type
    change = DeliveryChangeType.CONTRACT_UPDATE if manager_type == 'DataContract' else DeliveryChangeType.PRODUCT_UPDATE

    assert mixin._queue_delivery(entity, change, user='alice@x.com') is False
    assert delivered == []

    entity.status = 'active'  # published, still stamped with its creator: delivered
    assert mixin._queue_delivery(entity, change, user='alice@x.com') is True
    entity.status, entity.draft_owner_id = 'draft', None  # a team draft: delivered
    assert mixin._queue_delivery(entity, change, user='alice@x.com') is True
    assert [p.entity_id for p in delivered] == [entity.id, entity.id]


def test_the_contract_and_product_managers_do_not_deliver_a_new_personal_draft(delivered, db_session):
    from src.controller.data_products_manager import DataProductsManager

    products = DataProductsManager(db=db_session, tags_manager=MagicMock())
    products._queue_delivery(
        DataProductDb(id='p8', name='Mine', version='0.1.0', status='draft', draft_owner_id='bob@x.com'),
        DeliveryChangeType.PRODUCT_CREATE, user='bob@x.com')
    from src.controller.data_contracts_manager import DataContractsManager

    DataContractsManager(data_dir=Path('/tmp'))._queue_delivery(
        DataContractDb(id='c8', name='Mine', version='0.1.0', status='draft', draft_owner_id='bob@x.com'),
        DeliveryChangeType.CONTRACT_CREATE, user='bob@x.com')

    assert delivered == []


def test_a_personal_draft_import_is_not_put_in_the_outbox(db_session, monkeypatch):
    from src.controller import delivery_outbox_manager as outbox

    queued = []
    monkeypatch.setattr(outbox, 'queue', lambda *a, **k: queued.append(k) or [])
    mixin = DeliveryMixin()
    mixin.DELIVERY_ENTITY_TYPE = 'DataContract'

    mixin._queue_delivery_after_commit(
        db_session, DataContractDb(id='c7', name='Mine', version='0.1.0', status='draft', draft_owner_id='bob@x.com'),
        DeliveryChangeType.CONTRACT_CREATE, user='bob@x.com')

    assert queued == []


# --- Isaac review: a draft that is shared now is delivered; files the app didn't write ----

def test_a_committed_personal_draft_contract_is_delivered(committing_session, delivered):
    from src.controller.data_contracts_manager import DataContractsManager

    db = committing_session
    db.add(DataContractDb(id='c6', name='Mine', version='0.1.0', status='draft',
                          version_family_id='c6', draft_owner_id='bob@x.com'))
    db.commit()

    DataContractsManager(data_dir=Path('/tmp')).commit_personal_draft(
        db, 'c6', '1.0.0', 'first version', current_user='bob@x.com')

    assert [(p.change_type, p.entity_id) for p in delivered] == [(DeliveryChangeType.CONTRACT_UPDATE, 'c6')]


def test_a_committed_personal_draft_product_is_delivered(committing_session, delivered):
    from src.controller.data_products_manager import DataProductsManager

    db = committing_session
    db.add(DataProductDb(id='p6', name='Mine', version='0.1.0', status='draft',
                         version_family_id='p6', draft_owner_id='bob@x.com'))
    db.commit()

    DataProductsManager(db=db, tags_manager=MagicMock()).commit_personal_draft(
        db, 'p6', '1.0.0', 'first version', current_user='bob@x.com')

    assert [(p.change_type, p.entity_id) for p in delivered] == [(DeliveryChangeType.PRODUCT_UPDATE, 'p6')]


def test_a_personal_draft_product_that_leaves_its_first_stage_is_delivered(committing_session, delivered):
    """A product keeps its creator's stamp: moved on from draft it is published."""
    from src.controller.data_products_manager import DataProductsManager

    db = committing_session
    db.add(DataProductDb(id='p5', name='Mine', version='0.1.0', status='draft',
                         version_family_id='p5', draft_owner_id='bob@x.com'))
    db.commit()
    manager = DataProductsManager(db=db, tags_manager=MagicMock())

    manager.transition_status('p5', 'sandbox', current_user='bob@x.com')

    assert [(p.change_type, p.entity_id) for p in delivered] == [(DeliveryChangeType.PRODUCT_UPDATE, 'p5')]
    delivered.clear()
    manager.transition_status('p5', 'proposed', current_user='bob@x.com')
    assert delivered == []  # shared already: no new delivery for a status move


def test_a_personal_draft_contract_submitted_for_review_is_delivered(committing_session, delivered):
    from src.controller.data_contracts_manager import DataContractsManager

    db = committing_session
    db.add(DataContractDb(id='c5', name='Mine', version='0.1.0', status='draft',
                          version_family_id='c5', draft_owner_id='bob@x.com'))
    db.commit()

    DataContractsManager(data_dir=Path('/tmp')).transition_status(
        db, 'c5', 'proposed', current_user='bob@x.com', gates_checked=True)

    assert [(p.change_type, p.entity_id) for p in delivered] == [(DeliveryChangeType.CONTRACT_UPDATE, 'c5')]


def test_an_import_of_a_personal_draft_reports_a_skipped_delivery(committing_session):
    db = committing_session
    outcomes = []
    mixin = DeliveryMixin()
    mixin.DELIVERY_ENTITY_TYPE = 'DataContract'

    mixin._queue_delivery_after_commit(
        db, DataContractDb(id='c4', name='Mine', version='0.1.0', status='draft', draft_owner_id='bob@x.com'),
        DeliveryChangeType.CONTRACT_CREATE, user='bob@x.com', on_outcome=outcomes.append)
    assert outcomes == []  # after the commit
    db.commit()

    assert [(o.status, o.code) for o in outcomes] == [('skipped', 'delivery_personal_draft')]


@pytest.mark.parametrize('text', ['title: our notes\n', 'not: [valid yaml\n'])
def test_a_delivery_does_not_write_over_a_file_it_did_not_write(service, git, text):
    git.files[('config', 'hr-domain.yaml')] = text  # load_text gives it back as YAML text
    git.load_text = lambda filename, subdir=None: (
        text if (subdir, filename) == ('config', 'hr-domain.yaml')
        else (None if (subdir, filename) not in git.files else yaml.safe_dump(git.files[(subdir, filename)])))

    result = _deliver(service, DeliveryChangeType.DOMAIN_CREATE, 'DataDomain', 'd1',
                      entity=DataDomain(id='d1', name='HR'))

    assert not result.success and result.details['error_code'] == 'delivery_git_filename_taken'
    assert git.files[('config', 'hr-domain.yaml')] == text
