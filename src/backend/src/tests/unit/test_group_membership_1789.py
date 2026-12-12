"""Server-side group membership for group approvers and recipients (#1789).

- ``GroupDirectory`` reads a group's members in the workspace, nested groups included,
  and caches them; a group it can't read grants nothing.
- ``_RecipientMembership`` asks it for a group the token doesn't name: the bell and the
  strict approval check (``can_user_access_notification``) count those members.
- ``UsersManager`` no longer makes the email a group when SCIM returns none.
- The mock workspace client can hold a directory (``MOCK_WORKSPACE_DIRECTORY``).
"""

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common.group_membership import GroupDirectory, set_group_directory
from src.common.mock_directory import MockDirectory
from src.controller.authorization_manager import role_matches
from src.controller.notifications_manager import NotificationsManager, _RecipientMembership
from src.controller.users_manager import UsersManager
from src.models.notifications import Notification, NotificationType
from src.models.users import UserInfo

DIRECTORY = {
    'users': [{'userName': 'ana@x.com', 'emails': ['ana@x.com', 'ana.alias@x.com']}],
    'groups': [
        {'displayName': 'Approvers', 'members': ['user:ana@x.com', 'group:emea']},
        {'displayName': 'emea', 'members': ['user:ben@x.com', 'group:emea-north']},
        {'displayName': 'emea-north', 'members': ['user:cy@x.com', 'group:Approvers']},
        {'displayName': 'others', 'members': ['user:eve@x.com']},
    ],
}


def _ws(data=DIRECTORY):
    ws = MagicMock()
    MockDirectory(data).install(ws)
    return ws


def _user(email, groups=()):
    return UserInfo(email=email, username=email, user=email, ip=None, groups=list(groups))


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TestGroupDirectory:
    def test_members_include_nested_groups_at_any_depth(self):
        group = GroupDirectory(client_factory=_ws).members('approvers')

        assert group.display_name == 'Approvers'
        assert group.user_names == ('ana@x.com', 'ben@x.com', 'cy@x.com')
        assert set(group.nested_groups) == {'emea', 'emea-north'}

    def test_a_cycle_of_nested_groups_ends(self):
        """emea-north names Approvers again: each group is read once."""
        ws = _ws()
        GroupDirectory(client_factory=lambda: ws).members('Approvers')

        assert ws.groups.get.call_count == 2

    def test_every_email_of_a_member_counts(self):
        directory = GroupDirectory(client_factory=_ws)

        assert directory.is_member(['ANA.ALIAS@x.com'], 'approvers')
        assert directory.is_member([None, 'cy@x.com'], 'Approvers')
        assert not directory.is_member(['eve@x.com'], 'approvers')
        assert not directory.is_member([], 'approvers')

    def test_an_unknown_group_has_no_members(self):
        directory = GroupDirectory(client_factory=_ws)

        assert directory.members('nobody') is None
        assert directory.members('') is None
        assert not directory.is_member(['ana@x.com'], 'nobody')

    def test_nesting_deeper_than_the_limit_is_not_expanded(self):
        directory = GroupDirectory(client_factory=_ws, max_depth=1)

        assert directory.members('approvers').user_names == ('ana@x.com', 'ben@x.com')

    def test_members_are_cached_until_they_expire(self):
        ws, clock = _ws(), _Clock()
        directory = GroupDirectory(client_factory=lambda: ws, ttl=300, clock=clock)

        directory.members('others')
        directory.members('OTHERS')
        assert ws.groups.list.call_count == 1

        clock.now += 301
        directory.members('others')
        assert ws.groups.list.call_count == 2

    def test_a_failed_read_grants_nothing_and_is_not_retried_at_once(self):
        ws, clock = MagicMock(), _Clock()
        ws.groups.list.side_effect = RuntimeError('SCIM unavailable')
        directory = GroupDirectory(client_factory=lambda: ws, failure_ttl=60, clock=clock)

        assert not directory.is_member(['ana@x.com'], 'approvers')
        assert not directory.is_member(['ana@x.com'], 'approvers')
        assert ws.groups.list.call_count == 1

        clock.now += 61
        directory.members('approvers')
        assert ws.groups.list.call_count == 2

    def test_no_workspace_client_is_not_asked_for_again_at_once(self):
        calls, clock = [], _Clock()

        def _factory():
            calls.append(1)
            raise RuntimeError('no client')

        directory = GroupDirectory(client_factory=_factory, failure_ttl=60, clock=clock)

        assert directory.members('approvers') is None
        assert directory.members('emea') is None
        assert len(calls) == 1

    def test_a_group_read_in_part_keeps_its_members_for_the_short_time(self):
        """A member that can't be read: the members read before it count, the rest
        isn't read (#1865: the workspace is likely down), and the group is read again
        after the failure time, not the full time."""
        ws, clock = _ws(), _Clock()
        real_get = ws.users.get.side_effect

        def _flaky(uid):
            if uid == 'u-ana@x.com':
                raise RuntimeError('timeout')
            return real_get(uid)

        ws.users.get.side_effect = _flaky
        directory = GroupDirectory(client_factory=lambda: ws, ttl=300, failure_ttl=60, clock=clock)

        group = directory.members('emea')
        assert group.user_names == ('ben@x.com', 'cy@x.com')
        assert not group.complete

        clock.now += 61
        ws.users.get.side_effect = real_get
        assert directory.members('emea').user_names == ('ben@x.com', 'cy@x.com', 'ana@x.com')

    def test_a_group_of_another_name_is_never_used(self):
        """The workspace answers with another group: not the approver group's members."""
        ws = MagicMock()
        ws.groups.list.return_value = [SimpleNamespace(id='g', display_name='approvers-old', members=[
            SimpleNamespace(value='u', ref='Users/u'),
        ])]
        ws.users.get.return_value = SimpleNamespace(user_name='eve@x.com', emails=[])

        assert GroupDirectory(client_factory=lambda: ws).members('approvers') is None

    def test_member_user_names_lists_each_user_once(self):
        directory = GroupDirectory(client_factory=_ws)

        assert directory.member_user_names(['emea', 'approvers', 'nobody']) == [
            'ben@x.com', 'cy@x.com', 'ana@x.com',
        ]

    def test_a_member_whose_reference_is_missing_is_tried_as_a_user_then_a_group(self):
        """A member without ``$ref``: a user if ``users.get`` knows it, else a group."""
        ws = _ws()
        group = next(ws.groups.list(filter='displayName eq "Approvers"'))
        for member in group.members:
            member.ref = None
        ws.groups.list.side_effect = lambda **_: iter([group])

        assert GroupDirectory(client_factory=lambda: ws).members('approvers').user_names == (
            'ana@x.com', 'ben@x.com', 'cy@x.com',
        )


class TestMockDirectory:
    def test_a_users_groups_are_its_direct_groups_only(self):
        """As SCIM's ``user.groups``: Cy is in emea-north, not in emea or Approvers."""
        ws = _ws()

        cy = next(ws.users.list(filter='userName eq "cy@x.com"'))

        assert [g.display for g in cy.groups] == ['emea-north']
        assert cy.emails[0].value == 'cy@x.com'

    def test_filters_match_ignoring_case_and_unknown_ids_raise(self):
        from databricks.sdk.errors import NotFound

        ws = _ws()

        assert [g.display_name for g in ws.groups.list(filter='displayName eq "approvers"')] == [
            'Approvers',
        ]
        assert list(ws.users.list(filter='userName eq "nobody@x.com"')) == []
        with pytest.raises(NotFound):
            ws.users.get('u-nobody')
        with pytest.raises(ValueError):
            list(ws.groups.list(filter='id eq "x"'))

    def test_member_prefixes_ignore_case_and_spaces_and_others_are_refused(self):
        ws = _ws({'groups': [{'displayName': 'g', 'members': [' User:ann@x.com ', 'GROUP: h']},
                             {'displayName': 'h', 'members': []}]})

        assert [m.display for m in next(ws.groups.list(filter='displayName eq "g"')).members] == [
            'ann@x.com', 'h',
        ]
        with pytest.raises(ValueError):
            MockDirectory({'groups': [{'displayName': 'g', 'members': ['ann@x.com']}]})

    def test_the_mock_client_reads_the_directory_file(self, tmp_path, monkeypatch):
        from src.common import workspace_client as module

        path = tmp_path / 'directory.json'
        path.write_text(json.dumps(DIRECTORY))
        monkeypatch.setenv('MOCK_WORKSPACE_CLIENT', 'true')
        monkeypatch.setenv('MOCK_WORKSPACE_DIRECTORY', str(path))
        monkeypatch.delitem(module._CLIENT_CACHE, 'mock_ws', raising=False)
        try:
            ws = module.get_workspace_client()
            assert [g.display_name for g in ws.groups.list(filter='displayName eq "emea"')] == [
                'emea',
            ]
        finally:
            module._CLIENT_CACHE.pop('mock_ws', None)


def _approval(recipient, *, handled=False):
    payload = {'execution_id': 'exec-1', 'step_id': 'approve'}
    if handled:
        payload.update({'handled': True, 'decision': 'approved', 'handled_by': 'ben@x.com'})
    return Notification(
        id=f'n-{recipient}-{handled}', created_at=datetime.utcnow(),
        type=NotificationType.ACTION_REQUIRED, title='Approval Required',
        recipient=recipient, action_type='workflow_approval', action_payload=json.dumps(payload),
    )


def _manager():
    settings_manager = MagicMock()
    settings_manager.list_app_roles.return_value = []
    return NotificationsManager(settings_manager=settings_manager)


class TestRecipientMembership:
    @pytest.fixture(autouse=True)
    def directory(self):
        set_group_directory(GroupDirectory(client_factory=_ws))

    def test_a_nested_member_may_decide_a_group_approval(self):
        """The strict check of handle-approval: Cy's token names only emea-north."""
        manager = _manager()

        assert manager.can_user_access_notification(
            None, _approval('group:Approvers'), _user('cy@x.com', ['emea-north']), strict=True,
        )

    def test_a_member_whose_token_names_no_group_may_decide(self):
        manager = _manager()

        assert manager.can_user_access_notification(
            None, _approval('group:approvers'), _user('ana@x.com'), strict=True,
        )

    def test_a_non_member_may_not(self):
        manager = _manager()

        assert not manager.can_user_access_notification(
            None, _approval('group:approvers'), _user('eve@x.com', ['others']), strict=True,
        )

    def test_a_bare_group_name_is_resolved_too(self):
        """A group recipient stored before the designer sent ``group:``."""
        membership = _RecipientMembership(_user('ben@x.com'), [], directory=GroupDirectory(_ws))

        assert membership.is_recipient('emea', None)

    def test_an_email_recipient_is_never_looked_up_as_a_group(self):
        ws = _ws()
        membership = _RecipientMembership(
            _user('ben@x.com'), [], directory=GroupDirectory(lambda: ws),
        )

        assert not membership.is_recipient('eve@x.com', None)
        ws.groups.list.assert_not_called()

    def test_an_explicit_group_with_an_at_sign_is_resolved(self):
        ws = _ws({'groups': [{'displayName': 'ops@corp', 'members': ['user:ben@x.com']}]})
        membership = _RecipientMembership(
            _user('ben@x.com'), [], directory=GroupDirectory(lambda: ws),
        )

        assert membership.is_recipient('group:ops@corp', None)

    def test_the_token_is_enough_without_a_directory(self):
        membership = _RecipientMembership(_user('ben@x.com', ['emea']), [])

        assert membership.is_recipient('group:EMEA', None)
        assert not membership.is_recipient('group:approvers', None)

    def test_the_bell_prefilter_selects_the_groups_the_user_is_in(self):
        membership = _RecipientMembership(_user('cy@x.com'), [], directory=GroupDirectory(_ws))

        membership.add_directory_groups(['Approvers', 'others', 'nobody'])

        assert 'group:approvers' in membership.recipient_keys().groups
        assert 'group:others' not in membership.recipient_keys().groups

    def test_the_bell_lists_an_open_group_approval_to_a_nested_member(self):
        manager = _manager()
        manager._repo = MagicMock()
        manager._repo.group_recipient_names.return_value = ['Approvers']
        rows = [_approval('group:Approvers'), _approval('group:Approvers', handled=True)]
        manager._repo.get_addressed_to.return_value = [
            SimpleNamespace(**{**n.model_dump(), 'action_payload': n.action_payload}) for n in rows
        ]

        listed = manager.get_notifications(db=None, user_info=_user('cy@x.com'))

        # The open row; the decided one has left every member's bell (#1733)
        assert [n.id for n in listed] == [rows[0].id]
        keys = manager._repo.get_addressed_to.call_args.kwargs['keys']
        assert 'group:approvers' in keys.groups


class TestNoEmailGroupFallback:
    def _scim_user(self, groups=None):
        return SimpleNamespace(
            id='u1', user_name='ana@x.com', display_name='Ana',
            emails=[SimpleNamespace(value='ana@x.com')], groups=groups,
        )

    def test_by_email_without_groups_has_no_groups(self):
        ws = MagicMock()
        ws.users.list.return_value = iter([self._scim_user()])
        ws.users.get.return_value = self._scim_user()

        info = UsersManager(ws).get_user_details_by_email('ana@x.com', None)

        assert info.groups == []

    def test_the_current_user_gets_the_groups_through_the_apps_client(self):
        obo = MagicMock()
        obo.current_user.me.return_value = self._scim_user()
        obo.users.get.side_effect = RuntimeError('no scope')
        obo.service_principals.get.side_effect = RuntimeError('not a principal')
        app_client = MagicMock()
        app_client.users.list.return_value = iter([
            self._scim_user([SimpleNamespace(display='emea')]),
        ])

        info = UsersManager(app_client).get_current_user(obo)

        assert info.groups == ['emea']
        assert app_client.users.list.call_args.kwargs['filter'] == 'userName eq "ana@x.com"'

    def test_the_current_user_without_any_groups_has_none(self):
        obo = MagicMock()
        obo.current_user.me.return_value = self._scim_user()
        obo.users.get.return_value = self._scim_user()
        app_client = MagicMock()
        app_client.users.list.side_effect = RuntimeError('SCIM down')

        info = UsersManager(app_client).get_current_user(obo)

        assert info.groups == []


class TestEmailInRoleGroups:
    """The email no longer stands in as a group, so an email an admin put in a role's
    ``assigned_groups`` (the documented first-admin bootstrap) names that user."""

    def _role(self, groups):
        return SimpleNamespace(id='r', name='Admin', assigned_groups=groups, assigned_users=[])

    def test_role_matches_an_email_in_assigned_groups(self):
        role = self._role(['Ana@X.com'])

        assert role_matches(role, set(), 'ana@x.com')
        assert not role_matches(role, set(), 'ben@x.com')

    def test_a_service_principals_id_in_assigned_groups_matches_it(self):
        """Before, a principal's id (its ``email`` when it has none) stood in as its group."""
        app_id = '11111111-2222-3333-4444-555555555555'
        role = self._role([app_id])

        assert role_matches(role, set(), app_id)
        assert _RecipientMembership(_user(app_id), [role]).member_of(role)

    def test_the_notification_role_membership_matches_it_too(self):
        role = self._role(['ana@x.com'])

        assert _RecipientMembership(_user('Ana@x.com'), [role]).member_of(role)
        assert not _RecipientMembership(_user('ben@x.com'), [role]).member_of(role)


def test_group_owners_expand_through_nested_groups():
    """#1784's owner expansion now reads the members at any depth."""
    from src.common.workflow_executor import _group_member_user_names

    set_group_directory(GroupDirectory(client_factory=_ws))

    assert _group_member_user_names(['emea']) == ['ben@x.com', 'cy@x.com', 'ana@x.com']


def test_the_test_override_gives_no_groups_for_an_unknown_user():
    """``X-Test-User-Email`` without groups, for a user SCIM doesn't know: no groups,
    not the email as one."""
    from databricks.sdk.errors import NotFound

    from src.common.authorization import _try_resolve_test_override

    request = SimpleNamespace(headers={'X-Test-Token': 't', 'X-Test-User-Email': 'ana@x.com'})
    manager = MagicMock()
    manager.get_user_details_by_email.side_effect = NotFound('no such user')

    info = _try_resolve_test_override(request, SimpleNamespace(TEST_USER_TOKEN='t'), manager)

    assert info.email == 'ana@x.com'
    assert info.groups == []


# ----- review of the #1865/#1890 merges ---------------------------------------

class TestEmailIdentifiersInRoleGroups:
    """#1890 x #1990: an ``assigned_groups`` entry names the user by any of its
    identifiers that is an email (#1842), never by a non-email user name: a
    workspace group may be named like someone's user name."""

    def _role(self, groups):
        return SimpleNamespace(id='r', name='Admin', assigned_groups=groups, assigned_users=[])

    @pytest.fixture(autouse=True)
    def _identifiers(self):
        from src.common.user_identity import register_user_identifiers

        # One SCIM user: first email, UPN, and a non-email user name
        register_user_identifiers('scim-ana', ['ana@x.com', 'ana.upn@corp.x.com', 'ana'])
        yield

    def test_an_upn_in_assigned_groups_names_the_user(self):
        role = self._role(['Ana.UPN@corp.x.com'])

        assert role_matches(role, set(), 'ana@x.com')
        assert _RecipientMembership(_user('ana@x.com'), [role]).member_of(role)

    def test_a_group_named_like_the_user_name_is_not_the_user(self):
        role = self._role(['ana'])

        assert not role_matches(role, set(), 'ana@x.com')
        assert not _RecipientMembership(_user('ana@x.com'), [role]).member_of(role)
        # Its members still hold it through the group
        assert role_matches(role, {'ana'}, 'ben@x.com')

    def test_assigned_users_match_every_identifier(self):
        role = SimpleNamespace(id='r', name='Admin', assigned_groups=[], assigned_users=['ana'])

        assert role_matches(role, set(), 'ana@x.com')


class TestBellReadsHaveOneDeadline:
    """The bell checks every group a notification is addressed to, on the request
    thread. A slow workspace must not hold it for 30 s per group (#1865 review)."""

    def _directory(self, clock, step):
        groups = {'groups': [
            {'id': f'g{i}', 'displayName': f'team-{i}', 'members': [f'user:u{i}@x.com']}
            for i in range(5)
        ]}
        ws = _ws(groups)
        real_get = ws.users.get.side_effect

        def _slow(uid):
            clock.now += step
            return real_get(uid)

        ws.users.get.side_effect = _slow
        return ws, GroupDirectory(client_factory=lambda: ws, clock=clock, expansion_deadline=15)

    def test_groups_after_the_deadline_are_not_read(self):
        clock = _Clock()
        ws, directory = self._directory(clock, step=10)
        membership = _RecipientMembership(_user('ana@x.com'), [], directory=directory)

        membership.add_directory_groups([f'team-{i}' for i in range(5)])

        # 10 s per group: the second one passes the 15 s, the rest isn't read
        assert ws.groups.list.call_count == 2

    def test_a_cached_group_still_counts_after_the_deadline(self):
        clock = _Clock()
        ws, directory = self._directory(clock, step=10)
        directory.members('team-4')
        membership = _RecipientMembership(_user('u4@x.com'), [], directory=directory)

        membership.add_directory_groups([f'team-{i}' for i in range(5)])

        assert 'team-4' in membership.recipient_keys().groups

    def test_the_deadline_is_only_the_bells(self):
        """A later check (the row-by-row decision) reads the group again."""
        clock = _Clock()
        ws, directory = self._directory(clock, step=10)
        _RecipientMembership(_user('ana@x.com'), [], directory=directory).add_directory_groups(
            [f'team-{i}' for i in range(5)],
        )

        assert _RecipientMembership(_user('u4@x.com'), [], directory=directory).in_group('team-4')

    def test_a_past_deadline_reads_nothing(self):
        clock = _Clock()
        ws, directory = self._directory(clock, step=0)

        assert not directory.is_member(['u1@x.com'], 'team-1', deadline=clock.now - 1)
        assert directory.id_verdict(['u1@x.com'], 'g1', deadline=clock.now - 1) is None
        ws.groups.list.assert_not_called()
        ws.groups.get.assert_not_called()


def test_the_migration_lookup_keeps_trying_after_a_failed_name(monkeypatch):
    """t3's backfill: one transient error must not leave every later group name-only
    (a back-off as long as the lookup budget would)."""
    import importlib.util
    from pathlib import Path

    from src.common import workspace_client

    ws = _ws({'groups': [{'id': '1001', 'displayName': 'approvers', 'members': []}]})
    real_list = ws.groups.list.side_effect
    calls = {'n': 0}

    def _flaky(**kw):
        calls['n'] += 1
        if calls['n'] == 1:
            raise RuntimeError('timeout')
        return real_list(**kw)

    ws.groups.list.side_effect = _flaky
    monkeypatch.setattr(workspace_client, 'get_directory_lookup_client', lambda: ws)
    path = Path(__file__).resolve().parents[3] / 'alembic' / 'versions' / 't3_group_principal_ids.py'
    spec = importlib.util.spec_from_file_location('t3_group_principal_ids_review', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    lookup = migration._workspace_lookup()

    assert lookup('approvers') is None
    assert lookup('approvers') == ('1001', None)
