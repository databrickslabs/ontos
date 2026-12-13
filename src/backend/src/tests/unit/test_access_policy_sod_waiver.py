"""The separation-of-duties waiver for access policy approvals (#1776) is refused while the caller
acts as an applied role (the role switcher), even for a workspace admin or a direct Ontos admin."""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import asyncio  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

import pytest  # noqa: E402

import src.routes.access_policies_routes as routes  # noqa: E402

EMAIL = 'approver@example.com'


def _request(applied_role_id=None, authorization_manager=None, settings_manager='default'):
    if settings_manager == 'default':
        settings_manager = MagicMock()
        settings_manager.get_applied_role_override_for_user.return_value = applied_role_id
    state = SimpleNamespace(authorization_manager=authorization_manager, settings_manager=settings_manager)
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _user(groups=()):
    return SimpleNamespace(email=EMAIL, username=EMAIL, groups=list(groups))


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


def test_applied_role_is_looked_up_for_the_caller_email(workspace_admin):
    request = _request(None, _auth(False))
    _waiver(request, _user(['admins']))
    request.app.state.settings_manager.get_applied_role_override_for_user.assert_called_with(EMAIL)


def test_a_non_admin_cannot_waive(not_workspace_admin):
    assert _waiver(_request(None, _auth(False)), _user()) is False


def test_no_email_cannot_waive(workspace_admin):
    user = SimpleNamespace(email=None, username=None, groups=['admins'])
    assert _waiver(_request(None, _auth(True)), user) is False


def test_missing_settings_manager_falls_back_to_the_admin_checks(workspace_admin):
    request = _request(None, _auth(False), settings_manager=None)
    assert _waiver(request, _user(['admins'])) is True
