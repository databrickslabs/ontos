"""An alias conflict recovers once the identifier is gone (#1890 review).

An identifier two SCIM users carried was marked ambiguous for good: when SCIM
removed it from one of them, re-resolving that user didn't clear the mark,
so the other user's roles and notifications assigned through it stayed
unmatched until the process restarted. The conflict is now re-evaluated when
a user's identifiers change, on positive evidence only: a holder is resolved
again without it, or is re-read from SCIM once their record is older than the
identity TTL. A lapse or an eviction alone never hands the identifier to the
other holder (fails closed).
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
        emails=[SimpleNamespace(value=e) for e in emails],
        # With groups, so the group lookup doesn't call users.get itself
        groups=[SimpleNamespace(display="staff")],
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


def test_a_lapsed_holder_keeps_the_conflict_until_re_read(clock):
    """Isaac review: a lapse alone must not hand the identifier to the other holder."""
    register_user_identifiers(LENA, [UPN, SHARED])
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    clock[0] += user_identity._RECORD_TTL_SECONDS + 1
    register_user_identifiers(LENA, [UPN, SHARED])

    # A check on the stored shared address (Livia's, say) doesn't reach Lena's roles
    assert known_identifiers(SHARED) == {SHARED}
    assert role_matches(_role([UPN]), set(), normalize_email(SHARED)) is False
    # Livia's record is due for a re-read, once per TTL
    assert user_identity.stale_conflicting_users(LENA) == [LIVIA]
    assert user_identity.stale_conflicting_users(LENA) == []
    clock[0] += user_identity._RECORD_TTL_SECONDS
    assert user_identity.stale_conflicting_users(LENA) == [LIVIA]


def test_a_fresh_holder_is_not_re_read(clock):
    register_user_identifiers(LENA, [UPN, SHARED])
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    clock[0] += user_identity._RECORD_TTL_SECONDS - 1

    assert user_identity.stale_conflicting_users(LENA) == []


def test_an_evicted_holder_keeps_the_conflict(monkeypatch):
    monkeypatch.setattr(user_identity, "_MAX_USERS", 2)
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    register_user_identifiers(LENA, [UPN, SHARED])
    register_user_identifiers("u-third", ["third@innio.com"])  # evicts Livia

    assert known_identifiers("livia.b@innio.com") == {"livia.b@innio.com"}
    assert known_identifiers(SHARED) == {SHARED}
    # Evicted, so due for a re-read; SCIM saying she's gone settles it
    assert user_identity.stale_conflicting_users(LENA) == [LIVIA]
    user_identity.forget_user(LIVIA)
    assert known_identifiers(SHARED) == {UPN, SHARED}


def test_a_user_gone_from_scim_releases_the_identifier():
    register_user_identifiers(LENA, [UPN, SHARED])
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    user_identity.forget_user(LIVIA)

    assert known_identifiers(SHARED) == {UPN, SHARED}
    assert known_identifiers("livia.b@innio.com") == {"livia.b@innio.com"}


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


def _lookup_manager(scim_by_id):
    """A UsersManager whose users.get answers from ``scim_by_id`` (NotFound when absent)."""
    from databricks.sdk.errors import NotFound

    ws = MagicMock()

    def _get(user_id):
        user = scim_by_id.get(user_id)
        if user is None:
            raise NotFound("no such user")
        if isinstance(user, Exception):
            raise user
        return user

    ws.users.get.side_effect = _get
    return ws, UsersManager(ws_client=ws)


def _re_reads(ws, user_id):
    """users.get calls for ``user_id``."""
    return sum(1 for c in ws.users.get.call_args_list if c.args and c.args[0] == user_id)


def _resolve_by_email(ws, manager, scim_user, email):
    ws.users.list.return_value = iter([scim_user])
    return manager.get_user_details_by_email(user_email=email, real_ip=None)


def test_the_callers_next_lookup_re_reads_a_stale_holder_and_matches(clock):
    """Livia doesn't sign in again; Lena's next lookup after the TTL re-reads her from SCIM."""
    mail = "lena@jenbacher.com"
    lena = _scim_user(LENA, UPN, [mail, SHARED])
    livia_before = _scim_user(LIVIA, "livia.b@innio.com", [SHARED])
    scim = {LIVIA: _scim_user(LIVIA, "livia.b@innio.com", ["livia@jenbacher.com"])}
    ws, manager = _lookup_manager(scim)

    _resolve_by_email(ws, manager, lena, UPN)
    _resolve_by_email(ws, manager, livia_before, "livia.b@innio.com")
    me = _resolve_by_email(ws, manager, lena, UPN)
    assert role_matches(_role([SHARED]), set(), normalize_email(me.email)) is False
    assert _re_reads(ws, LIVIA) == 0  # Livia's record is fresh

    clock[0] += user_identity._RECORD_TTL_SECONDS + 1
    me = _resolve_by_email(ws, manager, lena, UPN)

    assert _re_reads(ws, LIVIA) == 1
    assert role_matches(_role([SHARED]), set(), normalize_email(me.email)) is True
    assert _RecipientMembership(me, roles=[]).is_user(SHARED) is True


def test_a_holder_deleted_from_scim_releases_on_the_next_lookup(clock):
    lena = _scim_user(LENA, UPN, ["lena@jenbacher.com", SHARED])
    ws, manager = _lookup_manager({})  # Livia is gone
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    _resolve_by_email(ws, manager, lena, UPN)
    clock[0] += user_identity._RECORD_TTL_SECONDS + 1

    me = _resolve_by_email(ws, manager, lena, UPN)

    assert role_matches(_role([SHARED]), set(), normalize_email(me.email)) is True


def test_a_failed_re_read_keeps_the_conflict(clock):
    lena = _scim_user(LENA, UPN, ["lena@jenbacher.com", SHARED])
    ws, manager = _lookup_manager({LIVIA: PermissionError("forbidden")})
    register_user_identifiers(LIVIA, ["livia.b@innio.com", SHARED])
    _resolve_by_email(ws, manager, lena, UPN)
    clock[0] += user_identity._RECORD_TTL_SECONDS + 1

    me = _resolve_by_email(ws, manager, lena, UPN)

    assert _re_reads(ws, LIVIA) == 1
    assert role_matches(_role([SHARED]), set(), normalize_email(me.email)) is False
    # and isn't retried before the TTL passes again
    _resolve_by_email(ws, manager, lena, UPN)
    assert _re_reads(ws, LIVIA) == 1


def test_every_scim_match_of_an_email_is_recorded():
    """Isaac review: a second match carries the identifier too, so it stays ambiguous."""
    ws = MagicMock()
    ws.users.list.return_value = iter([
        _scim_user(LENA, SHARED, [UPN]),
        _scim_user(LIVIA, SHARED, ["livia.b@innio.com"]),
    ])
    UsersManager(ws_client=ws).get_user_details_by_email(user_email=SHARED, real_ip=None)

    assert known_identifiers(SHARED) == {SHARED}
    assert known_identifiers(UPN) == {UPN}
    assert known_identifiers("livia.b@innio.com") == {"livia.b@innio.com"}


def test_a_user_without_a_scim_id_is_not_recorded():
    """Isaac review: no user_name fallback key, so nobody conflicts with themselves."""
    ws = MagicMock()
    ws.users.list.return_value = iter([_scim_user(None, UPN, ["lena@jenbacher.com"])])
    UsersManager(ws_client=ws).get_user_details_by_email(user_email=UPN, real_ip=None)

    assert known_identifiers(UPN) == {UPN}
