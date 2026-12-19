"""A role assigned by user matches the user's SCIM userName or primary email (#1842).

The principal picker stores the Entra UPN (the SCIM ``userName``); ``UserInfo.email``
is the first SCIM email. When they differ, a role assigned by the UPN must still
match. Matching uses only the identifiers SCIM guarantees unique per workspace:
the resolved caller's ``userName`` (``UserInfo.username``) and their primary
email (``UserInfo.email``). Secondary SCIM emails are never expanded, because two
users can share one: matching fails closed, whatever the process has resolved
before (#1890).
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common.authorization import effective_permissions_for_request, is_ontos_admin
from src.common.features import FeatureAccessLevel
from src.controller.authorization_manager import (
    AuthorizationManager,
    normalize_email,
    role_matches,
    user_identifiers,
)
from src.controller.notifications_manager import _RecipientMembership
from src.controller.settings_manager import SettingsManager
from src.controller.users_manager import UsersManager
from src.models.users import UserInfo

UPN = "lena.berg@corp.example.com"
MAIL = "Lena.Berg@brand.example.com"
OLD = "lena@old.example.com"
SHARED = "team-inbox@corp.example.com"
LIVIA_UPN = "livia.roth@corp.example.com"
LIVIA_MAIL = "livia@brand.example.com"


def _role(users, groups=(), is_admin=False, name="Admin", role_id="r1", perms=None):
    return SimpleNamespace(
        id=role_id, name=name, assigned_groups=list(groups), assigned_users=list(users),
        is_admin=is_admin, feature_permissions=perms or {}, can_adopt_entity_ids=False,
        approval_privileges={},
    )


def _scim_user(user_id, user_name, emails):
    return SimpleNamespace(
        id=user_id, user_name=user_name, display_name=user_id,
        emails=[SimpleNamespace(value=e) for e in emails],
        groups=[SimpleNamespace(display="analysts")],
    )


# Lena and Livia share a secondary SCIM email. Lena lists it after her own, Livia
# has it as her primary (first) email.
LENA_SCIM = _scim_user("u-lena", UPN, [MAIL, OLD, SHARED])
LIVIA_SCIM = _scim_user("u-livia", LIVIA_UPN, [SHARED, LIVIA_MAIL])
DIRECTORY = {u.id: u for u in (LENA_SCIM, LIVIA_SCIM)}


def _obo_client(me):
    """An OBO client whose ``me()`` is ``me``, over a directory that holds both users."""
    client = MagicMock()
    client.current_user.me.return_value = me
    client.users.get.side_effect = lambda user_id: DIRECTORY[user_id]
    client.users.list.side_effect = lambda **_: iter(DIRECTORY.values())
    return client


def _resolve(me):
    client = _obo_client(me)
    info = UsersManager(ws_client=MagicMock()).get_current_user(obo_client=client)
    return info, client


def _auth(*roles):
    settings = MagicMock()
    settings.list_app_roles.return_value = list(roles)
    settings.get_applied_role_override_for_user.return_value = None
    return AuthorizationManager(settings), settings


def _request(auth_manager, settings_manager):
    return SimpleNamespace(
        state=SimpleNamespace(),
        app=SimpleNamespace(state=SimpleNamespace(
            authorization_manager=auth_manager, settings_manager=settings_manager,
        )),
    )


class TestUserIdentifiers:
    def test_email_and_username_normalized(self):
        assert user_identifiers(f" {MAIL} ", UPN.upper()) == {MAIL.lower(), UPN}

    def test_empty_values_left_out(self):
        assert user_identifiers(None, "") == set()
        assert user_identifiers(MAIL) == {MAIL.lower()}


class TestRoleMatches:
    def test_upn_stored_matches_by_the_username(self):
        assert role_matches(_role([UPN]), set(), normalize_email(MAIL), UPN) is True

    def test_upn_stored_does_not_match_the_email_alone(self):
        # Without the username nothing links the two: the old behaviour
        assert role_matches(_role([UPN]), set(), normalize_email(MAIL)) is False

    def test_primary_email_stored_still_matches(self):
        assert role_matches(_role([MAIL]), set(), normalize_email(MAIL), UPN) is True

    def test_mixed_case_and_padding_match(self):
        assert role_matches(_role([f" {UPN.upper()} "]), set(), normalize_email(MAIL), UPN) is True
        assert role_matches(_role([MAIL.lower()]), set(), normalize_email(MAIL.upper()), None) is True

    def test_a_secondary_email_never_matches(self):
        # Out of scope (#1890): a role stored under a secondary SCIM email fails closed
        assert role_matches(_role([OLD]), set(), normalize_email(MAIL), UPN) is False

    def test_another_users_identifiers_do_not_match(self):
        assert role_matches(_role([LIVIA_UPN]), set(), normalize_email(MAIL), UPN) is False
        assert role_matches(_role([UPN]), set(), normalize_email(LIVIA_MAIL), LIVIA_UPN) is False

    def test_group_match_needs_no_identifier(self):
        assert role_matches(_role([], groups=["Analysts"]), {"analysts"}, None) is True

    def test_no_identifier_and_no_group_never_matches(self):
        assert role_matches(_role([UPN]), set(), None, None) is False


class TestIncompleteCacheIsolation:
    """Only one holder of the shared email is resolved; the other exists in the
    (mocked) directory. Nothing expands to the shared email or through it, in either
    resolution order, and resolving a user makes no directory listing. The order
    matters for any process-wide state a resolution leaves behind (the removed
    alias registry was module-level, so a fresh ``UsersManager`` still shared it)."""

    @pytest.mark.parametrize("first", [None, LIVIA_SCIM])
    def test_resolved_holder_is_matched_by_its_own_identifiers_only(self, first):
        if first is not None:
            _resolve(first)
        lena, client = _resolve(LENA_SCIM)
        assert (lena.email, lena.username) == (MAIL, UPN)
        email = normalize_email(lena.email)
        assert role_matches(_role([UPN]), set(), email, lena.username) is True
        assert role_matches(_role([SHARED]), set(), email, lena.username) is False
        assert role_matches(_role([OLD]), set(), email, lena.username) is False
        assert role_matches(_role([LIVIA_UPN]), set(), email, lena.username) is False
        client.users.list.assert_not_called()

    @pytest.mark.parametrize("first", [None, LENA_SCIM])
    def test_the_other_holder_does_not_get_the_first_holders_roles(self, first):
        if first is not None:
            _resolve(first)
        livia, client = _resolve(LIVIA_SCIM)
        # Livia's primary email is the shared one: it matches itself, nothing more
        assert (livia.email, livia.username) == (SHARED, LIVIA_UPN)
        email = normalize_email(livia.email)
        for lenas in (UPN, MAIL, OLD):
            assert role_matches(_role([lenas]), set(), email, livia.username) is False
        assert role_matches(_role([LIVIA_UPN]), set(), email, livia.username) is True
        client.users.list.assert_not_called()

    def test_a_caller_known_by_the_shared_email_alone_gets_none_of_the_holders_roles(self):
        # The #1890 P1: only Lena is resolved, Livia exists in the directory. A caller
        # known by the shared email alone (another worker, a recorded recipient) was
        # expanded to Lena's identifiers and got her roles.
        lena, _ = _resolve(LENA_SCIM)
        shared = normalize_email(SHARED)
        for lenas in (UPN, MAIL, OLD):
            assert role_matches(_role([lenas]), set(), shared) is False
        auth, _ = _auth(_role([UPN], is_admin=True))
        assert auth.is_user_ontos_admin([], SHARED) is False
        caller = UserInfo(email=SHARED, username=None, user="?", ip=None, groups=[])
        assert _RecipientMembership(caller, roles=[]).member_of(_role([UPN])) is False

    def test_admin_and_permissions_stay_apart(self):
        lena, _ = _resolve(LENA_SCIM)
        livia, _ = _resolve(LIVIA_SCIM)
        admin = _role([UPN], is_admin=True)
        writer = _role([UPN], name="Writer", role_id="r2",
                       perms={"data-products": FeatureAccessLevel.ADMIN})
        auth, _ = _auth(admin, writer)
        assert auth.is_user_ontos_admin([], lena.email, lena.username) is True
        assert auth.is_user_ontos_admin([], livia.email, livia.username) is False
        assert auth.get_user_effective_role_ids(
            [], user_email=livia.email, user_username=livia.username) == set()
        assert auth.get_user_effective_role_ids(
            [], user_email=lena.email, user_username=lena.username) == {"r1", "r2"}

    def test_notification_recipients_stay_apart(self):
        lena, _ = _resolve(LENA_SCIM)
        livia, _ = _resolve(LIVIA_SCIM)
        lena_member = _RecipientMembership(lena, roles=[])
        livia_member = _RecipientMembership(livia, roles=[])
        assert lena_member.is_user(UPN) and lena_member.is_user(f"user:{UPN}")
        assert not lena_member.is_user(SHARED) and not lena_member.is_user(OLD)
        assert not livia_member.is_user(UPN) and not livia_member.is_user(MAIL)
        assert livia_member.member_of(_role([UPN])) is False
        assert lena_member.member_of(_role([UPN])) is True


class TestAuthorizationPaths:
    def test_admin_check_uses_the_username(self):
        auth, _ = _auth(_role([UPN], is_admin=True))
        assert auth.is_user_ontos_admin([], user_email=MAIL, user_username=UPN) is True
        assert auth.is_user_ontos_admin([], user_email=MAIL) is False

    def test_is_ontos_admin_passes_the_resolved_username(self):
        auth, settings = _auth(_role([UPN], is_admin=True))
        user = UserInfo(email=MAIL, username=UPN, user="Lena", ip=None, groups=[])
        assert is_ontos_admin(_request(auth, settings), user) is True

    def test_request_permissions_use_the_username_and_cache_per_username(self, monkeypatch):
        from src.common import authorization

        monkeypatch.setattr(authorization, "lookup_user_team_roles", lambda *a, **k: [])
        role = _role([UPN], name="Writer", perms={"data-products": FeatureAccessLevel.ADMIN})
        auth, settings = _auth(role)
        request = _request(auth, settings)
        with_name = effective_permissions_for_request(
            request, MAIL, [], auth, user_username=UPN)
        assert settings.list_app_roles.call_count == 1
        # Same email and username: served from the request cache
        assert effective_permissions_for_request(
            request, MAIL, [], auth, user_username=UPN.upper()) is with_name
        assert settings.list_app_roles.call_count == 1
        # Same email without the username: its own entry, not the cached grant
        without = effective_permissions_for_request(request, MAIL, [], auth)
        assert settings.list_app_roles.call_count == 2
        assert with_name["data-products"] == FeatureAccessLevel.ADMIN
        assert without["data-products"] == FeatureAccessLevel.NONE

    def test_role_switcher_membership_uses_the_username(self):
        held = _role([UPN], name="Steward", role_id="held")
        manager = SettingsManager.__new__(SettingsManager)
        manager.get_app_role = lambda role_id: held
        manager._applied_role_overrides = {}
        manager.set_applied_role_override_for_user(
            MAIL, "held", caller_groups=[], caller_is_admin=False, user_username=UPN)
        assert manager._applied_role_overrides[MAIL] == "held"
        with pytest.raises(PermissionError):
            manager.set_applied_role_override_for_user(
                MAIL, "held", caller_groups=[], caller_is_admin=False)
