"""The separation-of-duties waiver for access policy approvals (#1776) is refused while the caller
acts as a lower applied role (the role switcher), even for a workspace admin or a direct Ontos admin.
An applied admin role does not refuse it, and a dangling applied role counts as no override."""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

import src.routes.access_policies_routes as routes
from src.controller.access_policy_releases_manager import PolicyReleaseManager
from src.controller.access_policies_manager import KIND_POLICY, AccessPoliciesManager
from src.models.access_policies import AccessPolicyCreate, StatusChangeRequest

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
    monkeypatch.setattr('src.common.authorization.is_user_admin', lambda groups, settings, user_email=None: True)


@pytest.fixture
def not_workspace_admin(monkeypatch):
    monkeypatch.setattr('src.common.authorization.is_user_admin', lambda groups, settings, user_email=None: False)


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


def test_feature_admin_without_workspace_or_ontos_admin_cannot_waive(not_workspace_admin, monkeypatch):
    # A Data Governance Officer holds the Access Policies feature admin grant, which is not a waiver.
    async def feature_admin(*args):
        return True
    monkeypatch.setattr(routes, 'is_user_feature_admin', feature_admin)
    assert _is_admin(_request(None, _auth(False)), _user()) is True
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
# ------------------------------------------------ route level, real database

AUTHOR = 'author@example.com'
RULES = {'permission': [{'assignee': 'everyone', 'target': 'uc:main', 'action': 'read'}]}


def _change_status(db: Session, entity_id: str, status: str, user, request):
    """Call the real policy status route handler (the closure registered for policies)."""
    endpoint = next(r.endpoint for r in routes.router.routes if getattr(r, 'name', '') == 'change_status_policy')
    return asyncio.run(endpoint(entity_id, request, db, user, StatusChangeRequest(status=status), True))


def _under_review_policy(db: Session, mgr: AccessPoliciesManager):
    p = mgr.create(db, KIND_POLICY, AccessPolicyCreate(name='SoD', rules=RULES), AUTHOR)
    mgr.change_status(db, KIND_POLICY, p.id, 'under_review', AUTHOR)
    return p


def _timeline(db: Session, entity_id: str) -> list:
    from src.controller.comments_manager import CommentsManager
    entity_type = AccessPoliciesManager.spec(KIND_POLICY).entity_type
    return [c.comment for c in CommentsManager().list_comments(db, entity_type=entity_type, entity_id=entity_id).comments]


def test_feature_admin_author_cannot_approve_own_version(db_session: Session, monkeypatch):
    async def feature_admin(*args):
        return True
    monkeypatch.setattr(routes, 'is_user_feature_admin', feature_admin)
    monkeypatch.setattr('src.common.authorization.is_user_admin', lambda groups, settings, user_email=None: False)
    mgr = routes.manager
    p = _under_review_policy(db_session, mgr)
    user = _user(email=AUTHOR)
    with pytest.raises(Exception) as e:
        _change_status(db_session, p.id, 'approved', user, _request(None, _auth(False)))
    assert getattr(e.value, 'status_code', None) == 403
    assert mgr.get(db_session, KIND_POLICY, p.id).status == 'under_review'


def test_workspace_admin_author_approves_and_the_waiver_is_on_the_timeline(db_session: Session, monkeypatch):
    monkeypatch.setattr('src.common.authorization.is_user_admin', lambda groups, settings, user_email=None: True)
    mgr = routes.manager
    p = _under_review_policy(db_session, mgr)
    user = _user(['admins'], email=AUTHOR)
    row = _change_status(db_session, p.id, 'approved', user, _request(None, _auth(False)))
    assert row['status'] == 'approved'
    assert any('Separation of duties waived' in text for text in _timeline(db_session, p.id))


def test_author_acting_as_a_lower_role_cannot_approve_even_as_workspace_admin(db_session: Session, monkeypatch):
    monkeypatch.setattr('src.common.authorization.is_user_admin', lambda groups, settings, user_email=None: True)
    mgr = routes.manager
    p = _under_review_policy(db_session, mgr)
    user = _user(['admins'], email=AUTHOR)
    with pytest.raises(Exception) as e:
        _change_status(db_session, p.id, 'approved', user, _request('role-viewer-id', _auth(False)))
    assert getattr(e.value, 'status_code', None) == 403
    assert not any('Separation of duties waived' in text for text in _timeline(db_session, p.id))



class _FakeReleases:
    """Stands in for the release manager: records how the route asked for a release status change."""

    def __init__(self):
        self.kwargs = None

    def change_status(self, db, release_id, status, user, comment=None, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(created_by=None, submitted_by=None, approved_by=None, plan={}, changes={})

    def to_read_dict(self, row):
        return {}

    # The real predicates: the route asks them for the SoD flags it returns with every release.
    is_revocation_only = staticmethod(lambda row: False)  # these tests are never revocation-only
    release_authors = staticmethod(lambda db, row: (row.created_by, row.submitted_by, None))  # no recompiler here
    is_approver_or_submitter = staticmethod(PolicyReleaseManager.is_approver_or_submitter)


def _release_approval(request, user):
    payload = routes.StatusChangeRequest(status='approved')
    return asyncio.run(routes.change_release_status('rel-1', request, MagicMock(), user, payload, None, True))


def test_feature_admin_approving_a_release_gets_no_sod_waiver(not_workspace_admin, monkeypatch):
    fake = _FakeReleases()
    monkeypatch.setattr(routes, 'releases', fake)

    async def feature_admin(*args):
        return True
    monkeypatch.setattr(routes, 'is_user_feature_admin', feature_admin)
    _release_approval(_request(None, _auth(False)), _user())
    assert fake.kwargs['may_waive_sod'] is False


def test_workspace_admin_approving_a_release_may_waive_sod(workspace_admin, monkeypatch):
    fake = _FakeReleases()
    monkeypatch.setattr(routes, 'releases', fake)
    _release_approval(_request(None, _auth(False)), _user(['admins']))
    assert fake.kwargs['may_waive_sod'] is True


def test_workspace_admin_acting_as_a_lower_role_gets_no_release_waiver(workspace_admin, monkeypatch):
    fake = _FakeReleases()
    monkeypatch.setattr(routes, 'releases', fake)
    _release_approval(_request('role-viewer-id', _auth(False)), _user(['admins']))
    assert fake.kwargs['may_waive_sod'] is False
