"""A role assigned by user matches every identifier of that user (#1842).

The picker stores the Entra UPN (SCIM userName); ``UserInfo.email`` is the first
SCIM email. When they differ, the role must still match. Identifiers that two
SCIM users share never link them.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common.user_identity import known_identifiers, register_user_identifiers
from src.controller.authorization_manager import AuthorizationManager, normalize_email, role_matches
from src.controller.notifications_manager import _RecipientMembership
from src.controller.users_manager import UsersManager
from src.models.users import UserInfo

UPN = "lena.sippl@innio.com"
MAIL = "Lena.Sippl@jenbacher.com"
LENA = "u-lena"
LIVIA = "u-livia"


def _role(users, groups=(), is_admin=False):
    return SimpleNamespace(
        id="r1", name="Admin", assigned_groups=list(groups), assigned_users=list(users),
        is_admin=is_admin, feature_permissions={},
    )


def _scim_user(user_name, emails, user_id="u1"):
    return SimpleNamespace(
        id=user_id, user_name=user_name, display_name="Lena",
        emails=[SimpleNamespace(value=e) for e in emails], groups=[],
    )


class TestRegistry:
    def test_unknown_identifier_is_only_itself(self):
        assert known_identifiers(" A@x.com ") == {"a@x.com"}
        assert known_identifiers(None, "") == set()

    def test_registered_identifiers_expand_case_insensitively(self):
        register_user_identifiers(LENA, [UPN, MAIL, None])
        assert known_identifiers(MAIL.upper()) == {UPN, MAIL.lower()}
        assert known_identifiers(UPN) == {UPN, MAIL.lower()}

    def test_a_single_identifier_records_a_user_with_only_that_identifier(self):
        register_user_identifiers(LENA, [UPN])
        assert known_identifiers(UPN) == {UPN}

    def test_user_without_a_stable_key_records_nothing(self):
        register_user_identifiers(None, [UPN, MAIL])
        assert known_identifiers(UPN) == {UPN}

    def test_re_resolution_replaces_the_recorded_identifiers(self):
        register_user_identifiers(LENA, [UPN, MAIL])
        register_user_identifiers(LENA, [UPN, "lena.new@innio.com"])
        assert known_identifiers(MAIL) == {MAIL.lower()}
        assert known_identifiers(UPN) == {UPN, "lena.new@innio.com"}

    def test_shared_identifier_does_not_link_two_users(self):
        shared = "shared@innio.com"
        register_user_identifiers(LENA, [UPN, MAIL, shared])
        register_user_identifiers(LIVIA, ["livia.b@innio.com", "livia@jenbacher.com", shared])
        # Each user still expands through their own, unshared identifiers
        assert known_identifiers(MAIL) == {UPN, MAIL.lower()}
        assert known_identifiers("livia@jenbacher.com") == {"livia.b@innio.com", "livia@jenbacher.com"}
        # The shared identifier expands for nobody; it still matches itself
        assert known_identifiers(shared) == {shared}


class TestRoleMatches:
    def test_upn_stored_email_resolved_does_not_match_unknown_user(self):
        # Before the user is resolved nothing links the two: the old behaviour
        assert role_matches(_role([UPN]), set(), normalize_email(MAIL)) is False

    def test_upn_stored_matches_the_first_scim_email(self):
        register_user_identifiers(LENA, [UPN, MAIL])
        assert role_matches(_role([UPN]), set(), normalize_email(MAIL)) is True

    def test_email_stored_matches_when_resolved_by_upn(self):
        register_user_identifiers(LENA, [UPN, MAIL])
        assert role_matches(_role([MAIL]), set(), normalize_email(UPN)) is True

    def test_second_scim_email_matches_when_resolved_by_upn(self):
        register_user_identifiers(LENA, [UPN, MAIL, "lena@old.example"])
        assert role_matches(_role(["lena@old.example"]), set(), normalize_email(UPN)) is True

    def test_mixed_case_stored_identifiers_match(self):
        register_user_identifiers(LENA, [UPN, MAIL])
        assert role_matches(_role([UPN.upper()]), set(), normalize_email(MAIL.lower())) is True
        assert role_matches(_role([MAIL]), set(), normalize_email(UPN.upper())) is True

    def test_other_users_identifiers_do_not_match(self):
        register_user_identifiers(LENA, [UPN, MAIL])
        assert role_matches(_role(["livia@innio.com"]), set(), normalize_email(MAIL)) is False

    def test_two_users_do_not_match_each_other(self):
        register_user_identifiers(LENA, [UPN, MAIL, "lena@old.example"])
        register_user_identifiers(LIVIA, ["livia.b@innio.com", "livia@jenbacher.com"])
        assert role_matches(_role(["livia.b@innio.com"]), set(), normalize_email(MAIL)) is False
        assert role_matches(_role([UPN]), set(), normalize_email("livia@jenbacher.com")) is False
        assert role_matches(_role(["livia@jenbacher.com"]), set(), normalize_email(UPN)) is False

    def test_shared_email_does_not_hand_one_users_role_to_the_other(self):
        shared = "shared@innio.com"
        register_user_identifiers(LENA, [UPN, shared])
        register_user_identifiers(LIVIA, ["livia.b@innio.com", shared])
        # Lena's admin role is assigned by her UPN; Livia's by her own UPN
        admin_lena = _role([UPN])
        assert role_matches(admin_lena, set(), normalize_email("livia.b@innio.com")) is False
        assert role_matches(_role(["livia.b@innio.com"]), set(), normalize_email(UPN)) is False

    def test_group_match_does_not_need_an_identifier(self):
        assert role_matches(_role([], groups=["Analysts"]), {"analysts"}, None) is True

    def test_admin_check_uses_the_aliases(self):
        register_user_identifiers(LENA, [UPN, MAIL])
        settings = MagicMock()
        settings.list_app_roles.return_value = [_role([UPN], is_admin=True)]
        assert AuthorizationManager(settings).is_user_ontos_admin([], user_email=MAIL) is True


class TestUsersManagerRecords:
    def test_current_user_records_username_and_every_email(self):
        client = MagicMock()
        client.current_user.me.return_value = _scim_user(UPN, [MAIL, "lena@old.example"])
        client.users.get.return_value = _scim_user(UPN, [MAIL])

        info = UsersManager(ws_client=MagicMock()).get_current_user(obo_client=client)

        assert info.email == MAIL  # identity unchanged: first SCIM email
        assert known_identifiers(MAIL) == {UPN, MAIL.lower(), "lena@old.example"}

    def test_lookup_by_email_records_username_and_emails(self):
        ws = MagicMock()
        ws.users.list.return_value = iter([_scim_user(UPN, [MAIL])])

        info = UsersManager(ws_client=ws).get_user_details_by_email(user_email=UPN, real_ip=None)

        assert info.email == MAIL
        assert known_identifiers(UPN) == {UPN, MAIL.lower()}


@pytest.mark.parametrize("recipient", [UPN, f"user:{UPN}"])
def test_notification_recipient_by_upn_reaches_the_user(recipient):
    register_user_identifiers(LENA, [UPN, MAIL])
    user = UserInfo(email=MAIL, username="lsippl", user="Lena", ip=None, groups=[])
    membership = _RecipientMembership(user, roles=[])
    assert membership.is_user(recipient)
    assert membership.member_of(_role([UPN])) is True
