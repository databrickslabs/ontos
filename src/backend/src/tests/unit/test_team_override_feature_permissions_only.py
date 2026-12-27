"""Team role overrides grant feature permissions only (#1453 open item 3, the #1776 rule).

A user whose only route to a privileged role is a team role override gets that role's
feature permissions (combined by highest level, #1245), but none of its flags:
- not an Ontos admin (``is_admin``): role switcher, admin-only endpoints, menus;
- no approval privileges (``ApprovalChecker``);
- no ``can_adopt_entity_ids`` (and the feature-admin fallback ignores team roles too);
- no deployment policy.
Holding the same role directly (``assigned_groups`` / ``assigned_users``) grants all of them.
"""
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from src.common import authorization
from src.common.authorization import (
    ApprovalChecker,
    PermissionChecker,
    get_user_details_from_sdk,
    user_can_adopt_entity_ids_for,
)
from src.common.deployment_dependencies import get_deployment_policy_manager
from src.common.features import FeatureAccessLevel
from src.common.manager_dependencies import get_auth_manager, get_settings_manager
from src.controller.authorization_manager import AuthorizationManager
from src.controller.deployment_policy_manager import DeploymentPolicyManager
from src.models.settings import AppRole, ApprovalEntity, DeploymentPolicy
from src.models.users import UserInfo

L = FeatureAccessLevel
EMAIL = "u@example.com"


def _roles(privileged_users=()):
    consumer = AppRole(
        id=uuid.uuid4(), name="Data Consumer", assigned_groups=["data-consumers"],
        feature_permissions={"data-products": L.READ_ONLY, "data-contracts": L.READ_ONLY},
        hidden_nav_features=["data-contracts"],
    )
    privileged = AppRole(
        id=uuid.uuid4(), name="Governance Admin", assigned_groups=[], assigned_users=list(privileged_users),
        feature_permissions={"data-products": L.ADMIN, "settings": L.ADMIN},
        is_admin=True,
        can_adopt_entity_ids=True,
        approval_privileges={ApprovalEntity.CONTRACTS: True},
        deployment_policy=DeploymentPolicy(allowed_catalogs=["prod"], require_approval=False),
    )
    return consumer, privileged


def _app(roles, team_role_id=None):
    """An app whose teams manager gives the user one team entry overriding to ``team_role_id``."""
    settings_manager = MagicMock()
    settings_manager.list_app_roles.return_value = list(roles)
    settings_manager.get_applied_role_override_for_user.return_value = None
    settings_manager.get_app_role.side_effect = lambda rid: next((r for r in roles if str(r.id) == rid), None)
    auth = AuthorizationManager(settings_manager=settings_manager)

    teams_manager = MagicMock()
    members = [] if team_role_id is None else [
        SimpleNamespace(member_identifier=EMAIL, member_type="user", app_role_override_id=team_role_id),
    ]
    teams_manager.get_role_override_members_for_user.return_value = members

    from src.routes import user_routes

    app = FastAPI()
    app.state.teams_manager = teams_manager
    app.state.settings_manager = settings_manager
    app.state.authorization_manager = auth
    app.include_router(user_routes.router)
    app.add_api_route("/probe/products-admin", lambda: {"ok": True},
                      dependencies=[Depends(PermissionChecker("data-products", L.ADMIN))])
    app.add_api_route("/probe/approve-contracts", lambda: {"ok": True},
                      dependencies=[Depends(ApprovalChecker(ApprovalEntity.CONTRACTS))])

    async def _user():
        return UserInfo(email=EMAIL, username="u", user="U", ip="127.0.0.1", groups=["data-consumers"])

    app.dependency_overrides[get_user_details_from_sdk] = _user
    app.dependency_overrides[get_auth_manager] = lambda: auth
    app.dependency_overrides[get_settings_manager] = lambda: settings_manager
    app.dependency_overrides[get_deployment_policy_manager] = lambda: DeploymentPolicyManager(settings_manager)
    return TestClient(app), auth


@pytest.fixture(autouse=True)
def _no_real_db(monkeypatch):
    def fake_get_db():
        yield MagicMock()
    monkeypatch.setattr(authorization, "get_db", fake_get_db)


USER = SimpleNamespace(email=EMAIL, groups=["data-consumers"])


class TestThroughATeamOverride:
    @pytest.fixture
    def setup(self):
        consumer, privileged = _roles()
        client, auth = _app([consumer, privileged], team_role_id=str(privileged.id))
        return client, auth

    def test_grants_the_roles_feature_permissions(self, setup):
        client, _ = setup

        perms = client.get("/api/user/permissions").json()

        assert perms["data-products"] == L.ADMIN.value
        assert perms["settings"] == L.ADMIN.value
        assert client.get("/probe/products-admin").status_code == 200

    def test_does_not_make_the_user_an_ontos_admin(self, setup):
        _, auth = setup

        assert auth.is_user_ontos_admin(USER.groups, USER.email) is False

    def test_grants_no_approval_privilege(self, setup):
        client, _ = setup

        assert client.get("/probe/approve-contracts").status_code == 403

    def test_grants_no_id_adoption(self, setup):
        _, auth = setup

        assert auth.user_can_adopt_entity_ids(USER.groups, USER.email) is False
        # Not through the feature-admin fallback either: Admin on data-products comes from the team
        assert user_can_adopt_entity_ids_for(auth, USER, "data-products") is False

    def test_grants_no_deployment_policy(self, setup):
        client, _ = setup

        policy = client.get("/api/user/deployment-policy").json()

        assert policy["allowed_catalogs"] == []
        assert policy["require_approval"] is True

    def test_menus_stay_hidden(self, setup):
        client, _ = setup

        assert client.get("/api/user/navigation").json()["hidden_features"] == ["data-contracts"]


class TestHeldDirectly:
    """The same role assigned to the user directly grants every flag."""

    @pytest.fixture
    def setup(self):
        consumer, privileged = _roles(privileged_users=[EMAIL])
        return _app([consumer, privileged])

    def test_grants_every_flag(self, setup):
        client, auth = setup

        assert client.get("/api/user/permissions").json()["data-products"] == L.ADMIN.value
        assert auth.is_user_ontos_admin(USER.groups, USER.email) is True
        assert client.get("/probe/approve-contracts").status_code == 200
        assert auth.user_can_adopt_entity_ids(USER.groups, USER.email) is True
        assert client.get("/api/user/deployment-policy").json()["allowed_catalogs"] == ["prod"]
        assert client.get("/api/user/navigation").json()["hidden_features"] == []


def test_navigation_loads_the_roles_once():
    consumer, privileged = _roles()
    settings_manager = MagicMock()
    settings_manager.list_app_roles.return_value = [consumer, privileged]
    auth = AuthorizationManager(settings_manager=settings_manager)

    auth.get_user_hidden_nav_features(["data-consumers"], user_email=EMAIL, team_role_ids=[str(privileged.id)])

    assert settings_manager.list_app_roles.call_count == 1
