"""An alias conflict recovers once the identifier is gone (#1890 review).

An identifier two SCIM users carried was marked ambiguous for good: when SCIM
removed it from one of them, re-resolving that user didn't clear the mark,
so the other user's roles and notifications assigned through it stayed
unmatched until the process restarted. The conflict is now re-evaluated when
a user's identifiers change, and a user not resolved again within the
identity TTL no longer holds a claim.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common import user_identity
from src.common.user_identity import known_identifiers, register_user_identifiers
from src.controller.authorization_manager import normalize_email, role_matches
from src.controller.notifications_manager import _RecipientMembership
from src.controller.users_manager import UsersManager
from src.models.users import UserInfo

UPN = "lena.sippl@innio.com"
SHARED = "team.mailbox@innio.com"
LENA = "u-lena"
LIVIA = "u-livia"


def _role(users):
    return SimpleNamespace(
        id="r1", name="Steward", assigned_groups=[], assigned_users=list(users),
        is_admin=False, feature_permissions={},
    )


def _scim_user(user_id, user_name, emails):
    return SimpleNamespace(
        id=user_id, user_name=user_name, display_name=user_name,
        emails=[SimpleNamespace(value=e) for e in emails], groups=[],
    )


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(user_identity, "_now", lambda: now[0])
    return now


def test_the_conflict_clears_when_the_other_user_loses_the_identifier():
    # Lena's first SCIM email is the shared one; her role is assigned by UPN
    register_user_identifiers(LENA, [UPN, SHARED])
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    assert role_matches(_role([UPN]), set(), normalize_email(SHARED)) is False

    # SCIM removes the shared address from Livia; her next resolution says so
    register_user_identifiers(LIVIA, ["livia.b@innio.com"])

    assert known_identifiers(SHARED) == {UPN, SHARED}
    assert role_matches(_role([UPN]), set(), normalize_email(SHARED)) is True
    assert role_matches(_role([SHARED]), set(), normalize_email(UPN)) is True
    # Livia keeps only her own identifiers
    assert known_identifiers("livia.b@innio.com") == {"livia.b@innio.com"}


def test_the_conflict_clears_when_the_identifier_moves_to_one_user():
    register_user_identifiers(LENA, [UPN, SHARED])
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    register_user_identifiers(LENA, [UPN])  # removed from Lena instead

    assert known_identifiers("livia.b@innio.com") == {"livia.b@innio.com", SHARED}
    assert known_identifiers(UPN) == {UPN}


def test_the_conflict_holds_while_both_users_carry_the_identifier(clock):
    register_user_identifiers(LENA, [UPN, SHARED])
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    clock[0] += user_identity._RECORD_TTL_SECONDS - 1
    register_user_identifiers(LENA, [UPN, SHARED])

    assert known_identifiers(SHARED) == {SHARED}


def test_a_claim_not_resolved_again_within_the_ttl_lapses(clock):
    register_user_identifiers(LENA, [UPN, SHARED])
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    # Livia isn't resolved again (SCIM dropped the address, or her account);
    # Lena keeps signing in
    clock[0] += user_identity._RECORD_TTL_SECONDS + 1
    register_user_identifiers(LENA, [UPN, SHARED])

    assert known_identifiers(SHARED) == {UPN, SHARED}
    assert known_identifiers("livia.b@innio.com") == {"livia.b@innio.com"}


def test_a_lapsed_user_falls_back_to_the_given_email(clock):
    register_user_identifiers(LENA, [UPN, SHARED])
    clock[0] += user_identity._RECORD_TTL_SECONDS + 1

    assert known_identifiers(SHARED) == {SHARED}


def test_scim_removal_recovers_on_the_next_lookup_without_a_restart():
    """End to end through UsersManager: conflict, SCIM removes it, next lookups match.

    Lena's second SCIM email is also on Livia's record. A role and a
    notification addressed to it don't reach Lena while both carry it; once
    SCIM drops it from Livia they do, in the same process.
    """
    mail = "lena@jenbacher.com"
    lena = _scim_user(LENA, UPN, [mail, SHARED])
    livia_before = _scim_user(LIVIA, "livia.b@innio.com", ["livia@jenbacher.com", SHARED])
    livia_after = _scim_user(LIVIA, "livia.b@innio.com", ["livia@jenbacher.com"])
    ws = MagicMock()
    manager = UsersManager(ws_client=ws)

    def _resolve(scim_user, email):
        ws.users.list.return_value = iter([scim_user])
        return manager.get_user_details_by_email(user_email=email, real_ip=None)

    _resolve(lena, UPN)
    _resolve(livia_before, "livia.b@innio.com")
    me = _resolve(lena, UPN)
    assert me.email == mail
    # The conflict: neither the role nor the notification reaches Lena
    assert role_matches(_role([SHARED]), set(), normalize_email(me.email)) is False
    assert _RecipientMembership(me, roles=[]).is_user(SHARED) is False

    _resolve(livia_after, "livia.b@innio.com")  # SCIM removed the address from Livia
    me = _resolve(lena, UPN)

    assert role_matches(_role([SHARED]), set(), normalize_email(me.email)) is True
    membership = _RecipientMembership(me, roles=[])
    assert membership.is_user(SHARED) is True
    assert membership.member_of(_role([SHARED])) is True
    # And Livia no longer matches it
    livia = _resolve(livia_after, "livia.b@innio.com")
    assert role_matches(_role([SHARED]), set(), normalize_email(livia.email)) is False
