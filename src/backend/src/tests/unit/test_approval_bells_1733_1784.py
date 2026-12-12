"""The bell lists an approval only to the people it was asked of, and only while open.

#1733: an approver's bell kept the approval they had already decided (the decision marker
``handled`` was written, but the bell only hid the shared rows of #1553).
#1784: a steward who was not asked saw other people's access approvals, decided or not.
A group owner is not a user, so the approval for it is routed to the group's members.
"""

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.common.group_membership import GroupDirectory, scim_quote, set_group_directory
from src.common.workflow_executor import _resolve_role_to_users
from src.controller.notifications_manager import NotificationsManager
from src.models.notifications import Notification, NotificationType
from src.models.users import UserInfo

OWNER = 'owner@x.com'
STEWARD = 'steward@x.com'
APPROVER = 'approver@x.com'
DATA_STEWARD_ROLE = 'role-steward'


def _manager(roles=()):
    settings_manager = MagicMock()
    settings_manager.list_app_roles.return_value = list(roles)
    return NotificationsManager(settings_manager=settings_manager)


def _user(email, groups=()):
    return UserInfo(email=email, username=email, user=email, ip='127.0.0.1', groups=list(groups))


def _role(role_id, name, groups):
    return SimpleNamespace(id=role_id, name=name, assigned_groups=list(groups), assigned_users=[])


def _approval(recipient, *, handled=False, role_id=None, execution_id='exec-1'):
    payload = {'execution_id': execution_id, 'step_id': 'approve', 'entity_type': 'access_grant'}
    if handled:
        payload.update({'handled': True, 'decision': 'approved', 'handled_by': APPROVER})
    return Notification(
        id=f'n-{recipient}-{handled}', created_at=datetime.utcnow(),
        type=NotificationType.ACTION_REQUIRED, title='Approval Required',
        recipient=recipient, recipient_role_id=role_id,
        action_type='workflow_approval', action_payload=json.dumps(payload),
        read=handled,
    )


def _listed(manager, rows, user):
    manager._repo = MagicMock()
    manager._repo.get_addressed_to.return_value = [_as_db(n) for n in rows]
    return [n.id for n in manager.get_notifications(db=None, user_info=user)]


def _as_db(notification):
    """The DB row the repository hands the manager (payload as stored JSON text)."""
    row = SimpleNamespace(**notification.model_dump())
    row.action_payload = notification.action_payload if isinstance(
        notification.action_payload, str,
    ) else json.dumps(notification.action_payload)
    return row


class TestDecidedApprovalLeavesTheBell:
    """#1733: once an approval is decided, nobody's bell lists it."""

    def test_the_approver_does_not_see_their_decided_approval(self):
        decided = _approval(APPROVER, handled=True)

        assert _listed(_manager(), [decided], _user(APPROVER)) == []

    def test_the_approver_still_sees_an_open_approval(self):
        open_row = _approval(APPROVER)

        assert _listed(_manager(), [open_row], _user(APPROVER)) == [open_row.id]

    def test_another_recipient_drops_it_once_it_is_decided(self):
        """Another approver of the same step (a role member) loses the item too."""
        role_row = _approval('DataSteward', role_id=DATA_STEWARD_ROLE)
        decided = _approval('DataSteward', handled=True, role_id=DATA_STEWARD_ROLE)
        roles = [_role(DATA_STEWARD_ROLE, 'DataSteward', ['stewards'])]

        assert _listed(_manager(roles), [decided], _user(STEWARD, ['stewards'])) == []
        assert _listed(_manager(roles), [role_row], _user(STEWARD, ['stewards'])) == [role_row.id]


class TestApprovalsGoOnlyToTheirApprovers:
    """#1784: a steward who was not asked gets no approval for the owner."""

    def test_a_steward_who_is_not_the_approver_does_not_see_the_owners_approval(self):
        roles = [_role(DATA_STEWARD_ROLE, 'DataSteward', ['stewards'])]
        owners_approval = _approval(OWNER)
        owners_decided = _approval(OWNER, handled=True)

        steward = _user(STEWARD, ['stewards'])
        assert _listed(_manager(roles), [owners_approval], steward) == []
        assert _listed(_manager(roles), [owners_decided], steward) == []

    def test_the_owner_does_not_see_the_decided_approval_either(self):
        assert _listed(_manager(), [_approval(OWNER, handled=True)], _user(OWNER)) == []


def _owner_context():
    return SimpleNamespace(
        user_email='requester@x.com', entity={}, entity_type='data_product',
        entity_id='product-1', entity_name='Product',
    )


def _workspace(members):
    """A workspace client whose one group has ``members`` (``{user id: user name}``)."""
    ws = MagicMock()
    ws.groups.list.return_value = [
        SimpleNamespace(id='g-1', display_name='Product Owners', members=[
            SimpleNamespace(value=uid, ref=f'Users/{uid}') for uid in members
        ]),
    ]
    ws.users.get.side_effect = lambda uid: SimpleNamespace(user_name=members[uid], emails=[])
    return ws


class TestGroupOwnersAreExpanded:
    """#1784: a group owner is not a user, so its members are the owners; stewards get the
    approval only when nobody resolves (the existing fallback)."""

    REPO = 'src.repositories.entity_owners_repository'

    def _resolve(self, db_session, role, *, owner_emails=(), groups=('Product Owners',), ws=None):
        set_group_directory(GroupDirectory(client_factory=lambda: ws))
        with patch(f'{self.REPO}.resolve_owner_emails', return_value=list(owner_emails)), \
                patch(f'{self.REPO}.resolve_owner_group_names', return_value=list(groups)):
            return _resolve_role_to_users(db_session, role, _owner_context())

    def test_a_group_owner_routes_the_approval_to_its_members(self, db_session):
        ws = _workspace({'1': 'ana@x.com', '2': 'ben@x.com'})

        resolved = self._resolve(db_session, 'ContractApprover', ws=ws)

        assert resolved == [('ana@x.com', None), ('ben@x.com', None)]
        ws.groups.list.assert_called_once()

    def test_the_entity_owner_token_expands_group_owners_too(self, db_session):
        ws = _workspace({'1': 'ana@x.com'})

        assert self._resolve(db_session, 'entity_owner', ws=ws) == [('ana@x.com', None)]

    def test_a_group_owner_whose_only_member_is_the_requester_falls_back(self, db_session):
        ws = _workspace({'1': 'requester@x.com'})

        resolved = self._resolve(db_session, 'ContractApprover', ws=ws)

        assert resolved == [('DataSteward', None), ('Admin', None)]

    def test_an_unresolvable_group_falls_back_to_stewards_and_admins(self, db_session):
        ws = MagicMock()
        ws.groups.list.side_effect = RuntimeError('SCIM unavailable')

        resolved = self._resolve(db_session, 'ContractApprover', ws=ws)

        assert resolved == [('DataSteward', None), ('Admin', None)]

    def test_no_workspace_client_falls_back_to_stewards_and_admins(self, db_session):
        # The tests' default directory has no workspace client
        with patch(f'{self.REPO}.resolve_owner_emails', return_value=[]), \
                patch(f'{self.REPO}.resolve_owner_group_names', return_value=['Product Owners']):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _owner_context())

        assert resolved == [('DataSteward', None), ('Admin', None)]

    def test_a_user_owner_and_a_group_owner_both_get_it_without_duplicates(self, db_session):
        ws = _workspace({'1': 'ana@x.com', '2': 'cy@x.com'})

        resolved = self._resolve(
            db_session, 'ContractApprover', owner_emails=['ana@x.com'], ws=ws,
        )

        assert resolved == [('ana@x.com', None), ('cy@x.com', None)]

    def test_no_group_owner_means_no_workspace_lookup(self, db_session):
        ws = _workspace({'1': 'ana@x.com'})

        resolved = self._resolve(
            db_session, 'ContractApprover', owner_emails=['ana@x.com'], groups=(), ws=ws,
        )

        assert resolved == [('ana@x.com', None)]
        ws.groups.list.assert_not_called()


def test_group_names_are_quoted_for_the_scim_filter():
    assert scim_quote('Product Owners') == '"Product Owners"'
    assert scim_quote('a"b\\c') == '"a\\"b\\\\c"'


class _Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def _groups_workspace(groups, users=None):
    """A workspace client with ``groups`` (``{name: [user id, ...]}``); a user id is
    read as ``users[uid]`` (default ``<uid>@x.com``)."""
    ws = MagicMock()
    by_name = {
        name.lower(): SimpleNamespace(id=f'g-{name}', display_name=name, members=[
            SimpleNamespace(value=uid, ref=f'Users/{uid}') for uid in uids
        ])
        for name, uids in groups.items()
    }

    def _list(filter=None, **_):
        name = (filter or '').split(' eq ', 1)[-1].strip('"').lower()
        return [by_name[name]] if name in by_name else []

    ws.groups.list.side_effect = _list
    users = users or {}
    ws.users.get.side_effect = lambda uid: users.get(uid) or SimpleNamespace(
        user_name=f'{uid}@x.com', emails=[],
    )
    return ws


class TestOwnerGroupLookupDoesNotStall:
    """#1865's stall fix, on ``GroupDirectory`` (#1990). The owner expansion runs while
    recipients resolve, with the step's DB session open. An unreachable workspace must
    not hold it for the SDK's 300 s retry budget on every step: a short-timeout client,
    one deadline for the whole expansion, and after a failure a minute without reads."""

    def _expand(self, groups, *, ws=None, factory=None, clock=None, **kwargs):
        from src.common.workflow_executor import _group_member_user_names

        if self.directory is None:
            self.directory = GroupDirectory(
                client_factory=factory or (lambda: ws), clock=clock or _Clock(), **kwargs,
            )
            set_group_directory(self.directory)
        return _group_member_user_names(list(groups))

    @pytest.fixture(autouse=True)
    def _directory(self):
        self.directory = None
        yield

    def test_a_failed_lookup_stops_and_the_next_steps_skip_the_workspace(self):
        ws = MagicMock()
        ws.groups.list.side_effect = RuntimeError('workspace unreachable')
        factory = MagicMock(return_value=ws)

        assert self._expand(['A', 'B'], factory=factory) == []
        # The second group isn't tried after the first failed
        assert ws.groups.list.call_count == 1
        # The next step, within the back-off, doesn't ask the workspace at all
        assert self._expand(['A']) == []
        assert self._expand(['C']) == []
        assert factory.call_count == 1
        assert ws.groups.list.call_count == 1

    def test_the_workspace_is_asked_again_after_the_back_off(self):
        clock = _Clock()
        calls = {'n': 0}
        good = _groups_workspace({'A': ['ana']})

        def _factory():
            calls['n'] += 1
            if calls['n'] == 1:
                down = MagicMock()
                down.groups.list.side_effect = RuntimeError('workspace unreachable')
                return down
            return good

        assert self._expand(['A'], factory=_factory, clock=clock, failure_ttl=60) == []
        clock.now += 30
        assert self._expand(['A']) == []
        assert calls['n'] == 1

        clock.now += 31
        assert self._expand(['A']) == ['ana@x.com']

    def test_no_client_backs_off_too(self):
        factory = MagicMock(side_effect=RuntimeError('no client'))

        assert self._expand(['A'], factory=factory) == []
        assert self._expand(['B']) == []
        assert factory.call_count == 1

    def test_a_member_lookup_failure_adds_nobody_and_backs_off(self):
        """Not the members found so far: they would get the approval alone, and the
        steward fallback would not run (#1865 review)."""
        ws = _groups_workspace({'A': ['ana', 'ben', 'cy'], 'B': ['dan']})
        real_get = ws.users.get.side_effect

        def _get(uid):
            if uid == 'ben':
                raise RuntimeError('timeout')
            return real_get(uid)

        ws.users.get.side_effect = _get

        assert self._expand(['A', 'B'], ws=ws) == []
        # The read stopped at the failed member, and B wasn't asked for
        assert [c.args[0] for c in ws.users.get.call_args_list] == ['ana', 'ben']
        assert ws.groups.list.call_count == 1
        # Nor is it on the next step, within the back-off
        assert self._expand(['B']) == []
        assert ws.groups.list.call_count == 1

    def test_a_later_group_failing_adds_nobody(self):
        ws = _groups_workspace({'A': ['ana']})
        real_list = ws.groups.list.side_effect

        def _list(filter=None, **kw):
            if '"B"' in (filter or ''):
                raise RuntimeError('workspace unreachable')
            return real_list(filter=filter, **kw)

        ws.groups.list.side_effect = _list

        assert self._expand(['A', 'B'], ws=ws) == []

    def test_a_partial_expansion_falls_back_to_stewards_and_admins(self, db_session):
        ws = _groups_workspace({'A': ['ana']})
        real_list = ws.groups.list.side_effect

        def _list(filter=None, **kw):
            if '"B"' in (filter or ''):
                raise RuntimeError('workspace unreachable')
            return real_list(filter=filter, **kw)

        ws.groups.list.side_effect = _list
        set_group_directory(GroupDirectory(client_factory=lambda: ws))
        repo = 'src.repositories.entity_owners_repository'

        with patch(f'{repo}.resolve_owner_emails', return_value=[]), \
                patch(f'{repo}.resolve_owner_group_names', return_value=['A', 'B']):
            resolved = _resolve_role_to_users(db_session, 'ContractApprover', _owner_context())

        assert resolved == [('DataSteward', None), ('Admin', None)]

    def test_the_whole_expansion_has_a_deadline(self):
        """15 s for every group together, not per group: each member read takes 4 s."""
        clock = _Clock()
        ws = _groups_workspace({'A': ['a1', 'a2', 'a3'], 'B': ['b1', 'b2', 'b3']})
        real_get = ws.users.get.side_effect

        def _slow(uid):
            clock.now += 4
            return real_get(uid)

        ws.users.get.side_effect = _slow

        assert self._expand(['A', 'B'], ws=ws, clock=clock) == []
        # A was read (12 s); B ran out of time after its first member
        assert 3 < ws.users.get.call_count < 6

    def test_a_group_reached_after_the_deadline_is_not_read(self):
        clock = _Clock()
        ws = _groups_workspace({'A': ['a1'], 'B': ['b1']})
        real_list = ws.groups.list.side_effect

        def _slow_list(filter=None, **kw):
            clock.now += 16
            return real_list(filter=filter, **kw)

        ws.groups.list.side_effect = _slow_list

        assert self._expand(['A', 'B'], ws=ws, clock=clock) == []
        assert ws.groups.list.call_count == 1

    def test_a_member_the_workspace_does_not_have_is_skipped_without_backing_off(self):
        from databricks.sdk.errors import NotFound

        ws = _groups_workspace({'A': ['gone', 'ana'], 'B': ['ben']})
        real_get = ws.users.get.side_effect

        def _get(uid):
            if uid == 'gone':
                raise NotFound('no such user')
            return real_get(uid)

        ws.users.get.side_effect = _get

        assert self._expand(['A'], ws=ws) == ['ana@x.com']
        # No back-off: the next group is read from the workspace
        assert self._expand(['B']) == ['ben@x.com']
        assert ws.groups.list.call_count == 2


class TestDirectoryLookupClient:
    """``get_directory_lookup_client``: the app's auth, short timeouts, no connectivity check."""

    @pytest.fixture(autouse=True)
    def _real_mode(self, monkeypatch):
        from src.common import workspace_client

        monkeypatch.delenv('MOCK_WORKSPACE_CLIENT', raising=False)
        monkeypatch.setattr(workspace_client, '_CLIENT_CACHE', {})
        yield

    @staticmethod
    def _settings(token='dapi-test', profile=None, host='https://example.cloud.databricks.com'):
        return SimpleNamespace(
            DATABRICKS_TOKEN=token, DATABRICKS_CONFIG_PROFILE=profile, DATABRICKS_HOST=host,
        )

    def test_short_timeouts_and_no_connectivity_check(self):
        from src.common import workspace_client

        with patch('databricks.sdk.config.Config') as config_cls, \
                patch.object(workspace_client, 'WorkspaceClient') as client_cls, \
                patch.object(workspace_client, '_verify_workspace_client') as verify:
            client = workspace_client.get_directory_lookup_client(self._settings())

        kwargs = config_cls.call_args.kwargs
        assert kwargs['http_timeout_seconds'] == workspace_client.DIRECTORY_LOOKUP_HTTP_TIMEOUT_SECONDS
        assert kwargs['retry_timeout_seconds'] == workspace_client.DIRECTORY_LOOKUP_RETRY_TIMEOUT_SECONDS
        assert workspace_client.DIRECTORY_LOOKUP_RETRY_TIMEOUT_SECONDS <= 10
        assert kwargs['token'] == 'dapi-test' and kwargs['auth_type'] == 'pat'
        client_cls.assert_called_once_with(config=config_cls.return_value)
        assert client is client_cls.return_value
        verify.assert_not_called()

    def test_the_client_is_cached_per_credential(self):
        from src.common import workspace_client

        with patch('databricks.sdk.config.Config'), \
                patch.object(workspace_client, 'WorkspaceClient', side_effect=lambda **_: object()) as client_cls:
            first = workspace_client.get_directory_lookup_client(self._settings())
            assert workspace_client.get_directory_lookup_client(self._settings()) is first
            other = workspace_client.get_directory_lookup_client(self._settings(token='dapi-other'))
        assert other is not first
        assert client_cls.call_count == 2

    def test_the_implicit_auth_client_is_cached_per_host(self):
        from src.common import workspace_client

        implicit = dict(token=None, profile=None)
        with patch('databricks.sdk.config.Config'), \
                patch.object(workspace_client, 'WorkspaceClient', side_effect=lambda **_: object()):
            first = workspace_client.get_directory_lookup_client(self._settings(**implicit, host='https://a'))
            same = workspace_client.get_directory_lookup_client(self._settings(**implicit, host='https://a'))
            other = workspace_client.get_directory_lookup_client(self._settings(**implicit, host='https://b'))
        assert same is first
        assert other is not first

    def test_a_real_config_carries_the_timeouts_into_the_api_client(self):
        """Not only the kwargs: the SDK's ApiClient reads them from the config."""
        from src.common import workspace_client

        with patch('databricks.sdk.config.Config._resolve_host_metadata', create=True):
            client = workspace_client.get_directory_lookup_client(self._settings())
        assert client.config.retry_timeout_seconds == workspace_client.DIRECTORY_LOOKUP_RETRY_TIMEOUT_SECONDS
        assert client.config.http_timeout_seconds == workspace_client.DIRECTORY_LOOKUP_HTTP_TIMEOUT_SECONDS
        assert client.api_client._api_client._retry_timeout_seconds == (
            workspace_client.DIRECTORY_LOOKUP_RETRY_TIMEOUT_SECONDS
        )

    def test_mock_mode_returns_the_mock_client(self, monkeypatch):
        from src.common import workspace_client

        monkeypatch.setenv('MOCK_WORKSPACE_CLIENT', 'true')
        assert workspace_client.get_directory_lookup_client() is workspace_client.get_workspace_client()
