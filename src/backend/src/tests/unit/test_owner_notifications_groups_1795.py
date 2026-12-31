"""Owner notifications reach a group owner's members (#1795 review).

A notice to the owners of an entity or a domain (compliance NOTIFY, and the metric view
and agreement notices) gets the user owners plus the members of their groups, read the
same all-or-nothing way as the approvals. A group that can't be read leaves the user
owners to be notified alone, and is logged: a notice is not an approval.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.common import owner_groups
from src.common.group_membership import GroupDirectory, set_group_directory
from src.common.compliance_actions import ActionContext, NotifyAction
from src.common.compliance_notifications import ComplianceRunNotifier
from src.common.notification_audience import NotifyAudience
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.db_models.notifications import NotificationDb

WS = 'src.common.workspace_client.get_directory_lookup_client'
CONTRACT = 'contract-1795'
DOMAIN_ENTITY = 'product-1795'
RUN_USER = 'steward@example.com'


@pytest.fixture(autouse=True)
def _directory():
    """A fresh ``GroupDirectory`` (cache and back-off) that reads the patched ``WS``."""
    set_group_directory(GroupDirectory())
    yield
    set_group_directory(None)


def _role(db):
    """The Data Owner role: an owner role, so its holders are the owners (get or create)."""
    role = db.query(BusinessRoleDb).filter(BusinessRoleDb.name == 'Data Owner').first()
    if role is None:
        role = BusinessRoleDb(id=uuid.uuid4(), name='Data Owner')
        db.add(role)
        db.flush()
    return role


def _owner(db, object_type, object_id, role, *, email=None, group_id=None, name=None):
    db.add(BusinessOwnerDb(
        id=uuid.uuid4(), object_type=object_type, object_id=object_id, role_id=role.id,
        principal_type='group' if group_id else 'user', user_email=email, group_id=group_id,
        user_name=name, is_active=True,
    ))
    db.flush()


def _domain_for(db, entity_id):
    from src.db_models.data_domains import DataDomain

    domain = DataDomain(id=str(uuid.uuid4()), name=f'd-{uuid.uuid4().hex[:6]}',
                        created_by='admin')
    db.add(domain)
    db.flush()
    db.add(EntityDomainAssociationDb(domain_id=domain.id, entity_id=entity_id,
                                     entity_type='data_product', is_primary=True))
    db.flush()
    return domain


def _workspace(members_by_group, *, fails=None):
    """A workspace whose groups (by id) have the users ``members_by_group`` gives; the
    group ids in ``fails`` can't be read."""
    ws = MagicMock()
    fails = set(fails or ())

    def get_group(group_id):
        if group_id in fails:
            raise RuntimeError('workspace unreachable')
        return SimpleNamespace(id=group_id, display_name=group_id, members=[
            SimpleNamespace(value=uid) for uid in members_by_group[group_id]
        ])

    ws.groups.get.side_effect = get_group
    ws.users.get.side_effect = lambda uid: SimpleNamespace(user_name=f'{uid}@example.com')
    return ws


def _notifier(db):
    return ComplianceRunNotifier(
        db, policy_id='pol-1', policy_name='P', run_id='run-1',
        audience=NotifyAudience(email=None, is_admin=True, role_ids=frozenset()),
        run_user=RUN_USER,
    )


def _context(notifier, entity_type, entity_id):
    return ActionContext(
        entity={'type': entity_type, 'id': entity_id, 'name': 'E'},
        entity_type=entity_type, entity_id=entity_id, rule_id='rule-1', rule_name='P',
        passed=False, notification_manager=notifier,
    )


def _recipients(db):
    return sorted(n.recipient for n in db.query(NotificationDb).all())


def _notify_contract_owners(db, ws):
    notifier = _notifier(db)
    with patch(WS, return_value=ws):
        result = NotifyAction('ContractApprover').execute(
            _context(notifier, 'data_contract', CONTRACT),
        )
    notifier.flush(failed=1, passed=0)
    return result


class TestComplianceOwnerNotices:
    def test_a_group_only_owner_is_notified_through_its_members(self, db_session):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-1', name='Ops')
        ws = _workspace({'g-1': ['ana', 'bo']})

        result = _notify_contract_owners(db_session, ws)

        assert result.success is True
        assert _recipients(db_session) == ['ana@example.com', 'bo@example.com']

    def test_a_mixed_owner_list_notifies_the_users_and_the_group_members(self, db_session):
        role = _role(db_session)
        _owner(db_session, 'data_contract', CONTRACT, role, email='owner@example.com')
        _owner(db_session, 'data_contract', CONTRACT, role, group_id='g-1', name='Ops')
        ws = _workspace({'g-1': ['ana']})

        result = _notify_contract_owners(db_session, ws)

        assert result.success is True
        assert _recipients(db_session) == ['ana@example.com', 'owner@example.com']

    def test_a_group_that_cannot_be_read_leaves_the_users_notified_alone(self, db_session):
        role = _role(db_session)
        _owner(db_session, 'data_contract', CONTRACT, role, email='owner@example.com')
        _owner(db_session, 'data_contract', CONTRACT, role, group_id='g-1', name='Ops')
        ws = _workspace({'g-1': ['ana']}, fails=['g-1'])

        result = _notify_contract_owners(db_session, ws)

        # Fail-safe for a notice: the user owner is told, the unreadable group adds nobody
        assert result.success is True
        assert _recipients(db_session) == ['owner@example.com']

    def test_a_group_only_owner_that_cannot_be_read_has_no_recipient(self, db_session):
        _owner(db_session, 'data_contract', CONTRACT, _role(db_session),
               group_id='g-1', name='Ops')
        ws = _workspace({'g-1': ['ana']}, fails=['g-1'])

        result = _notify_contract_owners(db_session, ws)

        assert (result.success, result.code) == (False, 'notify_no_recipients')
        assert _recipients(db_session) == []

    def test_a_domain_group_owner_is_notified_through_its_members(self, db_session):
        domain = _domain_for(db_session, DOMAIN_ENTITY)
        _owner(db_session, 'data_domain', domain.id, _role(db_session),
               group_id='g-risk', name='Risk')
        notifier = _notifier(db_session)
        ws = _workspace({'g-risk': ['risk']})

        with patch(WS, return_value=ws):
            result = NotifyAction('domain_owners').execute(
                _context(notifier, 'data_product', DOMAIN_ENTITY),
            )
        notifier.flush(failed=1, passed=0)

        assert result.success is True
        assert _recipients(db_session) == ['risk@example.com']


def test_the_shared_helper_is_all_or_nothing_for_a_notice(db_session):
    """The helper used by the other owner notices gives the same answer as the compliance
    one: members of every readable group, the user owners alone when a group can't be read."""
    role = _role(db_session)
    _owner(db_session, 'data_contract', CONTRACT, role, email='owner@example.com')
    _owner(db_session, 'data_contract', CONTRACT, role, group_id='g-1', name='Ops')
    _owner(db_session, 'data_contract', CONTRACT, role, group_id='g-2', name='Other')
    ws = _workspace({'g-1': ['ana'], 'g-2': ['bo']}, fails=['g-2'])

    with patch(WS, return_value=ws):
        emails = owner_groups.owner_notification_emails(db_session, 'data_contract', CONTRACT)

    assert emails == ['owner@example.com']


def test_a_failed_notice_lookup_keeps_the_groups_read_before(db_session):
    """Notices and approvals share #1990's ``GroupDirectory``, its cache and its back-off
    (review of #2130): after a notice's read fails, a group read before still gives its
    members from the cache, and the workspace isn't asked again."""
    role = _role(db_session)
    _owner(db_session, 'data_contract', CONTRACT, role, email='owner@example.com')
    _owner(db_session, 'data_contract', CONTRACT, role, group_id='g-1', name='Ops')
    up = _workspace({'g-1': ['ana']})
    down = _workspace({'g-2': ['bo']}, fails=['g-1', 'g-2'])

    with patch(WS, return_value=up):
        assert owner_groups.owner_notification_emails(
            db_session, 'data_contract', CONTRACT) == ['owner@example.com', 'ana@example.com']
    _owner(db_session, 'data_contract', CONTRACT, role, group_id='g-2', name='Other')
    with patch(WS, return_value=down):
        # The new group can't be read: the user owner alone, and the directory backs off
        assert owner_groups.owner_notification_emails(
            db_session, 'data_contract', CONTRACT) == ['owner@example.com']
        # An approval's expansion of the group read before is served from the cache
        assert owner_groups.owner_group_user_names(
            [owner_groups.GroupRef('Ops', 'g-1')]) == ['ana@example.com']
    assert down.groups.get.call_count == 1
