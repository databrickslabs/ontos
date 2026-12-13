"""The separation-of-duties waiver for access policy approvals (#1776) is refused while the caller
acts as a lower applied role (the role switcher), even for a workspace admin or a direct Ontos admin.
An applied admin role does not refuse it, and a dangling applied role counts as no override."""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import src.routes.access_policies_routes as routes

EMAIL = 'approver@example.com'
LOWER_ROLE = SimpleNamespace(name='Viewer', is_admin=False)
ADMIN_ROLE = SimpleNamespace(name='Admin', is_admin=True)


def _request(applied_role_id=None, authorization_manager=None, settings_manager='default', role=LOWER_ROLE):
    if settings_manager == 'default':
        settings_manager = MagicMock()
        settings_manager.get_applied_role_override_for_user.return_value = applied_role_id
        settings_manager.get_app_role.return_value = role
    state = SimpleNamespace(authorization_manager=authorization_manager, settings_manager=settings_manager)
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _user(groups=(), email=EMAIL):
    return SimpleNamespace(email=email, username=EMAIL, groups=list(groups))


def _auth(is_ontos_admin: bool):
    manager = MagicMock()
    manager.is_user_ontos_admin.return_value = is_ontos_admin
    return manager


@pytest.fixture
def workspace_admin(monkeypatch):
    monkeypatch.setattr(routes, 'is_user_admin', lambda groups, settings: True)


@pytest.fixture
def not_workspace_admin(monkeypatch):
    monkeypatch.setattr(routes, 'is_user_admin', lambda groups, settings: False)


def _waiver(request, user):
    return asyncio.run(routes._is_sod_waiver(request, user))


def _is_admin(request, user):
    return asyncio.run(routes._is_admin(request, user))


def test_workspace_admin_waives_without_an_applied_role(workspace_admin):
    assert _waiver(_request(None, _auth(False)), _user(['admins'])) is True


def test_direct_ontos_admin_waives_without_an_applied_role(not_workspace_admin):
    assert _waiver(_request(None, _auth(True)), _user()) is True


def test_workspace_admin_acting_as_a_lower_role_cannot_waive(workspace_admin):
    request = _request('role-viewer-id', _auth(False))
    assert _waiver(request, _user(['admins'])) is False


def test_direct_ontos_admin_acting_as_a_lower_role_cannot_waive(not_workspace_admin):
    request = _request('role-viewer-id', _auth(True))
    assert _waiver(request, _user()) is False


def test_workspace_admin_acting_as_an_admin_role_can_waive(workspace_admin):
    request = _request('role-admin-id', _auth(False), role=ADMIN_ROLE)
    assert _waiver(request, _user(['admins'])) is True


def test_direct_ontos_admin_acting_as_an_admin_role_can_waive(not_workspace_admin):
    request = _request('role-admin-id', _auth(True), role=ADMIN_ROLE)
    assert _waiver(request, _user()) is True


def test_dangling_applied_role_is_no_override(workspace_admin):
    # The role was deleted after it was applied: the permission resolver falls back to the caller's roles.
    request = _request('role-deleted-id', _auth(False), role=None)
    assert _waiver(request, _user(['admins'])) is True


def test_applied_role_is_looked_up_for_the_caller_email(workspace_admin):
    request = _request(None, _auth(False))
    _waiver(request, _user(['admins']))
    request.app.state.settings_manager.get_applied_role_override_for_user.assert_called_with(EMAIL)


def test_override_is_keyed_by_the_exact_user_email(workspace_admin):
    # Overrides are stored under the exact user.email, case-sensitively: the guard must see the same key.
    settings_manager = MagicMock()
    overrides = {'Approver@Example.com': 'role-viewer-id'}
    settings_manager.get_applied_role_override_for_user.side_effect = overrides.get
    settings_manager.get_app_role.return_value = LOWER_ROLE
    request = _request(authorization_manager=_auth(False), settings_manager=settings_manager)
    assert _waiver(request, _user(['admins'], email='Approver@Example.com')) is False
    settings_manager.get_applied_role_override_for_user.assert_called_with('Approver@Example.com')


def test_username_is_not_used_as_the_override_key(workspace_admin):
    # No user.email, so no override applies: the resolver ignores it the same way.
    request = _request(None, _auth(False))
    user = SimpleNamespace(email=None, username=EMAIL, groups=['admins'])
    assert _waiver(request, user) is True
    request.app.state.settings_manager.get_applied_role_override_for_user.assert_not_called()


def test_a_non_admin_cannot_waive(not_workspace_admin):
    assert _waiver(_request(None, _auth(False)), _user()) is False


def test_no_email_cannot_waive(workspace_admin):
    user = SimpleNamespace(email=None, username=None, groups=['admins'])
    assert _waiver(_request(None, _auth(True)), user) is False


def test_missing_settings_manager_refuses_the_waiver(workspace_admin):
    request = _request(None, _auth(False), settings_manager=None)
    assert _waiver(request, _user(['admins'])) is False


def test_lookup_failure_is_logged_and_refuses_the_waiver(workspace_admin, monkeypatch):
    settings_manager = MagicMock()
    settings_manager.get_applied_role_override_for_user.side_effect = RuntimeError('db down')
    calls = []
    monkeypatch.setattr(routes.logger, 'warning', lambda *args: calls.append(args))
    assert _waiver(_request(authorization_manager=_auth(False), settings_manager=settings_manager), _user(['admins'])) is False
    assert len(calls) == 1
    assert calls[0][0].endswith('%s')
    assert str(calls[0][1]) == 'db down'


def test_workspace_admin_acting_as_a_lower_role_is_not_an_access_policies_admin(workspace_admin, monkeypatch):
    async def feature_admin(*args):
        return True
    monkeypatch.setattr(routes, 'is_user_feature_admin', feature_admin)
    assert _is_admin(_request('role-viewer-id', _auth(False)), _user(['admins'])) is False


def test_workspace_admin_is_an_access_policies_admin_without_an_applied_role(workspace_admin, monkeypatch):
    async def feature_admin(*args):
        return True
    monkeypatch.setattr(routes, 'is_user_feature_admin', feature_admin)
    assert _is_admin(_request(None, _auth(False)), _user(['admins'])) is True


def test_admin_applied_role_keeps_access_policies_admin(workspace_admin, monkeypatch):
    async def feature_admin(*args):
        return True
    monkeypatch.setattr(routes, 'is_user_feature_admin', feature_admin)
    assert _is_admin(_request('role-admin-id', _auth(False), role=ADMIN_ROLE), _user(['admins'])) is True
