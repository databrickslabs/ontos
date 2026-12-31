"""A workspace group as a business owner (#1795).

A group owner is stored by the workspace id of the group. Owner resolution never reads
it as an email; the workflow expands its members by that id through #1990's
``GroupDirectory``, fail closed. A group that can't be found, or read, adds nobody.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from databricks.sdk.errors import NotFound

from src.common.group_membership import GroupDirectory, get_group_directory, set_group_directory
from src.common.owner_groups import (
    OwnerGroupAmbiguousError,
    OwnerGroupDirectoryError,
    OwnerGroupNotFoundError,
    find_group,
)
from src.common.workflow_executor import _resolve_role_to_users
from src.controller.access_policies_manager import BusinessRoleAttributeSource
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.data_domains import DataDomain
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.db_models.metadata_generation import MetadataGenerationRunDb
from src.repositories.entity_owners_repository import (
    resolve_domain_owner_emails,
    resolve_domain_owner_group_refs,
    resolve_owner_emails,
    resolve_owner_group_refs,
)

WS = 'src.common.workspace_client.get_directory_lookup_client'
CONTRACT = 'contract-1795'


def _context(entity_type='data_contract', entity_id=CONTRACT):
    return SimpleNamespace(
        user_email='requester@example.com', entity={}, entity_type=entity_type,
        entity_id=entity_id, entity_name='E',
    )


@pytest.fixture(autouse=True)
def _directory():
    """A fresh ``GroupDirectory`` (cache and back-off) that reads the patched ``WS``."""
    set_group_directory(GroupDirectory())
    yield
    set_group_directory(None)


def _owner_group_ids(db, entity_type, entity_id):
    return [ref.group_id for ref in resolve_owner_group_refs(db, entity_type, entity_id)]


def _domain_owner_group_ids(db, entity_type, entity_id):
    return [ref.group_id for ref in resolve_domain_owner_group_refs(db, entity_type, entity_id)]


def _role(db, name='Data Owner'):
    role = db.query(BusinessRoleDb).filter(BusinessRoleDb.name == name).first()
    if role is None:
        role = BusinessRoleDb(id=uuid.uuid4(), name=name)
        db.add(role)
        db.flush()
    return role


def _owner(db, object_type, object_id, role, *, email=None, group_id=None, name=None,
           active=True):
    principal = 'group' if group_id else 'user'
    row = BusinessOwnerDb(
        id=uuid.uuid4(), object_type=object_type, object_id=object_id,
        principal_type=principal, user_email=email, group_id=group_id,
        user_name=name, role_id=role.id, is_active=active,
    )
    db.add(row)
    db.flush()
    return row


def _domain(db, entity_id=CONTRACT, entity_type='data_contract'):
    domain = DataDomain(id=str(uuid.uuid4()), name=f'domain-{uuid.uuid4().hex[:6]}',
                        created_by='admin')
    db.add(domain)
    db.flush()
    db.add(EntityDomainAssociationDb(
        domain_id=domain.id, entity_id=entity_id, entity_type=entity_type, is_primary=True,
    ))
    db.flush()
    return domain


def _workspace(groups):
    """A workspace client. ``groups``: {group id: {user id: user name}}; a group id mapped
    to an exception is read as that error."""
    ws = MagicMock()

    def get_group(group_id):
        members = groups[group_id]
        if isinstance(members, Exception):
            raise members
        return SimpleNamespace(id=group_id, display_name=group_id,
                               members=[SimpleNamespace(value=uid) for uid in members])

    ws.groups.get.side_effect = get_group
    names = {uid: name for members in groups.values() if isinstance(members, dict)
             for uid, name in members.items()}
    ws.users.get.side_effect = lambda uid: SimpleNamespace(user_name=names[uid])
    return ws


class TestOwnerRows:
    @pytest.mark.parametrize('principal, email, group_id', [
        ('user', None, None), ('user', 'a@example.com', 'g-1'),
        ('group', None, None), ('group', 'a@example.com', 'g-1'),
    ])
    def test_a_row_must_match_its_principal(self, db_session, principal, email, group_id):
        from sqlalchemy.exc import IntegrityError

        db_session.add(BusinessOwnerDb(
            id=uuid.uuid4(), object_type='data_contract', object_id=CONTRACT,
            principal_type=principal, user_email=email, group_id=group_id,
            role_id=_role(db_session).id,
        ))
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    def test_a_group_owner_is_no_email_owner(self, db_session):
        role = _role(db_session)
        _owner(db_session, 'data_contract', CONTRACT, role, group_id='g-1', name='Ops')

        assert resolve_owner_emails(db_session, 'data_contract', CONTRACT) == []

    def test_user_owners_still_resolve_as_before(self, db_session):
        role = _role(db_session)
        _owner(db_session, 'data_contract', CONTRACT, role, email='ana@example.com')
        _owner(db_session, 'data_contract', CONTRACT, role, group_id='g-1', name='Ops')

        assert resolve_owner_emails(db_session, 'data_contract', CONTRACT) == ['ana@example.com']

    def test_group_ids_follow_the_owner_role_rule(self, db_session):
        owner = _role(db_session, 'Data Owner')
        reviewer = _role(db_session, 'Reviewer')
        _owner(db_session, 'data_contract', CONTRACT, owner, group_id='g-owner', name='A')
        _owner(db_session, 'data_contract', CONTRACT, reviewer, group_id='g-review', name='B')
        _owner(db_session, 'data_contract', CONTRACT, owner, group_id='g-old', name='C',
               active=False)

        assert _owner_group_ids(db_session, 'data_contract', CONTRACT) == ['g-owner']

    def test_domain_group_owners_are_listed_for_the_domain_owners(self, db_session):
        domain = _domain(db_session)
        role = _role(db_session, 'Chief Risk Officer')
        _owner(db_session, 'data_domain', domain.id, role, group_id='g-risk', name='Risk')
        _owner(db_session, 'data_domain', domain.id, role, email='cro@example.com')

        assert _domain_owner_group_ids(db_session, 'data_contract', CONTRACT) == ['g-risk']
        assert resolve_domain_owner_emails(db_session, 'data_contract', CONTRACT) == [
            'cro@example.com',
        ]


def _run_with_domains(db, domain_names):
    """A Generation Run selecting one table per domain name (None: a table with no domain).
    Returns (run id, {domain name: domain})."""
    asset_type = db.query(AssetTypeDb).filter(AssetTypeDb.name == 'Table').first()
    if asset_type is None:
        asset_type = AssetTypeDb(name='Table')
        db.add(asset_type)
        db.flush()
    suffix = uuid.uuid4().hex[:6]
    domains, selection = {}, []
    for name in domain_names:
        fqn = f'cat_{suffix}.sch.tbl_{name or "none"}'
        asset = AssetDb(name=f'tbl_{name}', asset_type_id=asset_type.id, location=fqn)
        db.add(asset)
        db.flush()
        selection.append({'fqn': fqn})
        if name is not None:
            domain = DataDomain(id=str(uuid.uuid4()), name=name, created_by='admin')
            db.add(domain)
            db.flush()
            db.add(EntityDomainAssociationDb(
                domain_id=domain.id, entity_id=str(asset.id), entity_type='asset',
                is_primary=True,
            ))
            domains[name] = domain
    run = MetadataGenerationRunDb(id=str(uuid.uuid4()), user_id='u', selection=selection)
    db.add(run)
    db.flush()
    return run.id, domains


class TestGenerationRunDomainOwners:
    def test_users_give_emails_and_groups_give_group_ids(self, db_session):
        run_id, domains = _run_with_domains(db_session, ['dom-a'])
        role = _role(db_session, 'Chief Risk Officer')
        _owner(db_session, 'data_domain', domains['dom-a'].id, role, email='cro@example.com')
        _owner(db_session, 'data_domain', domains['dom-a'].id, role, group_id='g-risk',
               name='Risk')

        assert resolve_domain_owner_emails(
            db_session, 'metadata_generation_run', run_id) == ['cro@example.com']
        assert _domain_owner_group_ids(
            db_session, 'metadata_generation_run', run_id) == ['g-risk']

    def test_domains_are_read_in_order_and_inactive_owners_skipped(self, db_session):
        run_id, domains = _run_with_domains(db_session, ['dom-b', 'dom-a'])
        role = _role(db_session, 'Chief Risk Officer')
        _owner(db_session, 'data_domain', domains['dom-b'].id, role, group_id='g-b', name='B')
        _owner(db_session, 'data_domain', domains['dom-a'].id, role, group_id='g-a', name='A')
        _owner(db_session, 'data_domain', domains['dom-b'].id, role, group_id='g-old',
               name='Old', active=False)

        # Domains by name: dom-a before dom-b, whatever the selection order
        assert _domain_owner_group_ids(
            db_session, 'metadata_generation_run', run_id) == ['g-a', 'g-b']
        assert resolve_domain_owner_emails(
            db_session, 'metadata_generation_run', run_id) == []

    def test_a_run_without_domains_has_no_owners(self, db_session):
        run_id, _ = _run_with_domains(db_session, [None])

        assert resolve_domain_owner_emails(db_session, 'metadata_generation_run', run_id) == []
        assert _domain_owner_group_ids(
            db_session, 'metadata_generation_run', run_id) == []


class TestGroupMembersAreExpandedById:
    def test_an_approver_token_gives_the_members_of_the_group_by_its_id(self, db_session):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-1', name='Ops')
        ws = _workspace({'g-1': {'1': 'ana@example.com', '2': 'bo@example.com'}})

        with patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        assert resolved == [('ana@example.com', None), ('bo@example.com', None)]
        ws.groups.get.assert_called_once_with('g-1')
        ws.groups.list.assert_not_called()

    def test_the_group_is_read_by_id_not_by_a_same_named_group(self, db_session):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-1', name='Ops')
        ws = _workspace({
            'g-1': {'1': 'ana@example.com'},
            'g-2': {'9': 'namesake@example.com'},
        })

        with patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        assert resolved == [('ana@example.com', None)]

    def test_the_requester_is_not_their_own_approver_through_a_group(self, db_session):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-1', name='Ops')
        ws = _workspace({'g-1': {'1': 'requester@example.com', '2': 'bo@example.com'}})

        with patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        assert resolved == [('bo@example.com', None)]

    def test_a_business_role_token_gives_the_group_members(self, db_session):
        # The business: token is read through the mocked query, as in
        # test_business_role_approvers (the unit database is SQLite: a str UUID can't bind)
        role = BusinessRoleDb(id=uuid.uuid4(), name='Steward Lead')
        user_owner = SimpleNamespace(principal_type='user', user_email='solo@example.com',
                                     group_id=None, user_name=None)
        group_owner = SimpleNamespace(principal_type='group', user_email=None, group_id='g-1',
                                      user_name='Ops')
        ws = _workspace({'g-1': {'1': 'ana@example.com'}})

        def query(model):
            q = MagicMock()
            if getattr(model, '__name__', '') == 'BusinessRoleDb':
                q.filter.return_value.first.return_value = role
            else:
                q.filter.return_value.all.return_value = [user_owner, group_owner]
            return q

        with patch.object(db_session, 'query', side_effect=query), patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, f'business:{role.id}', _context())

        assert resolved == [
            ('solo@example.com', str(role.id)), ('ana@example.com', str(role.id)),
        ]

    def test_a_business_role_token_gives_each_holder_once(self, db_session):
        """A direct holder in a holding group, and a member of two holding groups, are
        each one approver (review of #2130)."""
        role = BusinessRoleDb(id=uuid.uuid4(), name='Steward Lead')
        owners = [
            SimpleNamespace(principal_type='user', user_email='Solo@example.com', group_id=None,
                            user_name=None),
            SimpleNamespace(principal_type='group', user_email=None, group_id='g-1',
                            user_name='Ops'),
            SimpleNamespace(principal_type='group', user_email=None, group_id='g-2',
                            user_name='Other'),
        ]
        ws = _workspace({
            'g-1': {'1': 'solo@example.com', '2': 'ana@example.com'},
            'g-2': {'2': 'ana@example.com'},
        })

        def query(model):
            q = MagicMock()
            if getattr(model, '__name__', '') == 'BusinessRoleDb':
                q.filter.return_value.first.return_value = role
            else:
                q.filter.return_value.all.return_value = owners
            return q

        with patch.object(db_session, 'query', side_effect=query), patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, f'business:{role.id}', _context())

        assert resolved == [
            ('Solo@example.com', str(role.id)), ('ana@example.com', str(role.id)),
        ]

    def test_a_deleted_group_adds_nobody(self, db_session):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-gone', name='Ops')
        ws = _workspace({'g-gone': NotFound('gone')})

        with patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        # Nobody from the group: the steward and admin fallback (as with no owner at all)
        assert [email for email, _ in resolved] == ['DataSteward', 'Admin']

    def test_a_failed_read_adds_nobody_and_is_not_asked_again_at_once(self, db_session):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-1', name='Ops')
        ws = _workspace({'g-1': RuntimeError('workspace unreachable')})

        with patch(WS, return_value=ws):
            first = _resolve_role_to_users(db_session, 'ContractApprover', _context())
            second = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        assert [email for email, _ in first] == ['DataSteward', 'Admin']
        assert [email for email, _ in second] == ['DataSteward', 'Admin']
        assert ws.groups.get.call_count == 1

    @staticmethod
    def _namesake_ws(get_group):
        """A workspace where another group (``g-9``) now has the saved name ``Ops``."""
        ws = MagicMock()
        ws.groups.list.return_value = [SimpleNamespace(
            id='g-9', display_name='Ops', members=[SimpleNamespace(value='9')],
        )]
        ws.groups.get.side_effect = get_group
        ws.users.get.side_effect = lambda uid: SimpleNamespace(user_name='namesake@example.com')
        return ws

    def test_a_failed_id_read_never_falls_back_to_the_saved_name(self, db_session):
        """The id can't be read (not deleted), and the saved name now belongs to another
        group that the directory has cached: nobody from it, the fallback applies."""
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-1', name='Ops')

        def get_group(group_id):
            raise RuntimeError('workspace unreachable')

        ws = self._namesake_ws(get_group)
        with patch(WS, return_value=ws):
            # Another reader (e.g. a team group or a group approver) read "Ops" by name
            assert get_group_directory().members('Ops').group_id == 'g-9'
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        assert [email for email, _ in resolved] == ['DataSteward', 'Admin']

    def test_an_id_the_workspace_answers_for_another_group_is_not_read_by_name(
        self, db_session,
    ):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-1', name='Ops')
        ws = self._namesake_ws(lambda group_id: SimpleNamespace(
            id='g-other', display_name='Other', members=[]))

        with patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        assert [email for email, _ in resolved] == ['DataSteward', 'Admin']
        ws.groups.list.assert_not_called()

    def test_a_group_owner_of_the_domain_expands_for_domain_owners(self, db_session):
        domain = _domain(db_session)
        _owner(db_session, 'data_domain', domain.id, _role(db_session, 'Chief Risk Officer'),
               group_id='g-risk', name='Risk')
        ws = _workspace({'g-risk': {'3': 'risk@example.com'}})

        with patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'domain_owners', _context())

        assert resolved == [('risk@example.com', None)]


class TestFindGroup:
    def test_one_group_gives_its_id_and_display_name(self):
        ws = MagicMock()
        ws.groups.list.return_value = [SimpleNamespace(id='123', display_name='Ops')]

        with patch(WS, return_value=ws):
            assert find_group('Ops') == ('123', 'Ops')

    def test_the_name_is_quoted_in_the_filter(self):
        ws = MagicMock()
        ws.groups.list.return_value = [SimpleNamespace(id='1', display_name='a"b')]

        with patch(WS, return_value=ws):
            find_group('a"b')

        assert ws.groups.list.call_args.kwargs['filter'] == 'displayName eq "a\\"b"'

    def test_no_group_is_a_coded_not_found(self):
        ws = MagicMock()
        ws.groups.list.return_value = []

        with patch(WS, return_value=ws), pytest.raises(OwnerGroupNotFoundError) as exc:
            find_group('Nope')

        assert exc.value.code == 'owner_group_not_found'
        assert exc.value.http_status == 400
        assert exc.value.params == {'group': 'Nope'}

    def test_two_groups_are_ambiguous_and_none_is_picked(self):
        ws = MagicMock()
        ws.groups.list.return_value = [
            SimpleNamespace(id='1', display_name='Ops'),
            SimpleNamespace(id='2', display_name='Ops'),
        ]

        with patch(WS, return_value=ws), pytest.raises(OwnerGroupAmbiguousError) as exc:
            find_group('Ops')

        assert exc.value.code == 'owner_group_ambiguous'

    def test_an_unreadable_workspace_is_503_and_stores_nothing(self):
        ws = MagicMock()
        ws.groups.list.side_effect = RuntimeError('timeout')

        with patch(WS, return_value=ws), pytest.raises(OwnerGroupDirectoryError) as exc:
            find_group('Ops')

        assert exc.value.code == 'owner_group_directory_unavailable'
        assert exc.value.http_status == 503


def test_group_owners_give_no_principal_attributes(db_session):
    """The ABAC business-role attribute is per user email: a group owner grants nothing."""
    _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
           group_id='g-1', name='Ops')

    attributes = BusinessRoleAttributeSource().all_attributes(db_session)

    assert None not in attributes
    assert all('group' not in principal for principal in attributes)


class TestOwnerGroupsAllOrNothing:
    """The owner team's groups (read by name) and the business owners' groups (by id) are
    one expansion: if either can't be read, neither adds members, so the steward and admin
    fallback applies when nobody else is an owner (#1784, #1795 review)."""

    TEAM = 'src.repositories.entity_owners_repository.resolve_owner_group_names'

    def _team_and_business_groups(self, db_session):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-business', name='Business')

    def _named_ws(self, members, *, fails=False):
        """A workspace whose team group (by name) has ``members`` (or fails)."""
        ws = MagicMock()
        if fails:
            ws.groups.list.side_effect = RuntimeError('workspace unreachable')
        else:
            ws.groups.list.return_value = [
                SimpleNamespace(id='t-1', display_name='Ops-team',
                                members=[SimpleNamespace(value=uid) for uid in members]),
            ]
        return ws

    def test_both_readable_gives_both_groups_members(self, db_session):
        self._team_and_business_groups(db_session)
        ws = _workspace({'g-business': {'2': 'bo@example.com'}})
        ws.groups.list.return_value = [
            SimpleNamespace(id='t-1', display_name='Ops-team',
                            members=[SimpleNamespace(value='1')]),
        ]
        ws.users.get.side_effect = lambda uid: SimpleNamespace(
            user_name={'1': 'ana@example.com', '2': 'bo@example.com'}[uid])

        with patch(self.TEAM, return_value=['Ops-team']), patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        assert [email for email, _ in resolved] == ['ana@example.com', 'bo@example.com']

    def test_team_group_unreadable_adds_no_member_of_the_business_group(self, db_session):
        self._team_and_business_groups(db_session)
        ws = self._named_ws([], fails=True)
        ws.groups.get.side_effect = lambda gid: SimpleNamespace(
            id=gid, display_name='Business', members=[SimpleNamespace(value='2')])
        ws.users.get.side_effect = lambda uid: SimpleNamespace(user_name='bo@example.com')

        with patch(self.TEAM, return_value=['Ops-team']), patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        # Nobody from either group: the steward and admin fallback, not a partial list
        assert [email for email, _ in resolved] == ['DataSteward', 'Admin']

    def test_business_group_unreadable_adds_no_member_of_the_team_group(self, db_session):
        self._team_and_business_groups(db_session)
        ws = self._named_ws(['1'])
        ws.users.get.side_effect = lambda uid: SimpleNamespace(user_name='ana@example.com')
        ws.groups.get.side_effect = RuntimeError('workspace unreachable')

        with patch(self.TEAM, return_value=['Ops-team']), patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        assert [email for email, _ in resolved] == ['DataSteward', 'Admin']

    def test_a_failed_read_keeps_the_user_owners_and_adds_no_group_member(self, db_session):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               email='solo@example.com')
        self._team_and_business_groups(db_session)
        ws = self._named_ws(['1'], fails=True)
        ws.users.get.side_effect = lambda uid: SimpleNamespace(user_name='ana@example.com')

        with patch(self.TEAM, return_value=['Ops-team']), patch(WS, return_value=ws):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _context())

        assert resolved == [('solo@example.com', None)]


class TestAuthorityRelationNewVersion:
    """A new version of an Authority Relation keeps each owner's principal (review of #2130)."""

    def test_a_group_owner_stays_a_group_owner_on_the_new_version(self, db_session):
        from src.controller.authority_resolution_manager import (
            ENTITY_TYPE,
            AuthorityResolutionManager,
        )
        from src.models.authority_resolution import AuthorityRelationCreate

        mgr = AuthorityResolutionManager()
        source = mgr.create_relation(db_session, AuthorityRelationCreate(
            name='AR 1795', slug='ar-1795', object_id='dp-1',
        ), current_user='author@example.com', caller_is_admin=True)
        role = _role(db_session)
        _owner(db_session, ENTITY_TYPE, source.id, role, group_id='ws-123',
               name='Data Platform')
        _owner(db_session, ENTITY_TYPE, source.id, role, email='ana@example.com', name='Ana')
        db_session.commit()

        copy = mgr.create_new_version(db_session, source.id, '2.0.0',
                                      current_user='author@example.com')
        db_session.commit()

        owners = db_session.query(BusinessOwnerDb).filter(
            BusinessOwnerDb.object_type == ENTITY_TYPE, BusinessOwnerDb.object_id == copy.id,
        ).all()
        assert sorted(
            (o.principal_type, o.user_email, o.group_id, o.user_name) for o in owners
        ) == [
            ('group', None, 'ws-123', 'Data Platform'),
            ('user', 'ana@example.com', None, 'Ana'),
        ]
