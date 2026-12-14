"""The identifiers one workspace user is known by (#1842).

A user can carry several identifiers that are all "their email": the SCIM
``userName`` (the Entra UPN on Entra-provisioned workspaces) and every SCIM
``emails`` entry. Ontos keeps ``UserInfo.email`` as the first SCIM email, while
the principal picker persists the Entra UPN. When the two differ, a role
assigned to the user by email (``assigned_users``) silently never matched.

Identity resolution records the identifiers of each SCIM user, keyed by the
SCIM user id; role and recipient matching expand an email to the identifiers
of the same user. Two rules keep distinct users apart:

- An identifier that two SCIM users both carry is ambiguous and is never
  expanded, so it can't link them.
- A user's set is replaced on each resolution, so identifiers the workspace
  no longer lists stop matching.

Ambiguity is re-evaluated whenever a user's identifiers change, and only on
positive evidence. Once SCIM drops the identifier from one of the two users
and that user is resolved again (or SCIM no longer knows them), it belongs
to the other user alone and expands again. A holder that isn't resolved
again is not assumed to have dropped it: when another holder is resolved,
``stale_conflicting_users`` names the holders not resolved within
``_RECORD_TTL_SECONDS`` (the TTL of the directory cache) so the caller can
re-read them from SCIM, at most once per TTL each. Until then the identifier
stays ambiguous: a lapse or an eviction never hands it to the other holder.

The registry is per process and bounded. A user who has not been resolved in
this process yet is matched by the given email alone, as before.
"""

import threading
import time
from collections import OrderedDict
from collections.abc import Iterable

_MAX_USERS = 10_000
# As long as the directory cache keeps a lookup (directory_manager._CACHE_TTL_SECONDS)
_RECORD_TTL_SECONDS = 5 * 60

_now = time.monotonic

_lock = threading.Lock()
# SCIM user id -> (identifiers that user was last resolved with, when), oldest first
_by_user: "OrderedDict[str, tuple[frozenset[str], float]]" = OrderedDict()
# identifier -> SCIM user ids carrying it; ambiguous when more than one
_claims: dict[str, set[str]] = {}
# Users evicted from _by_user while sharing identifiers: their shared claims
# stay (fail closed) until SCIM says otherwise. Only users with a conflict land here.
_tombstones: dict[str, frozenset[str]] = {}
# SCIM user id -> when stale_conflicting_users last named it (one re-read per TTL)
_rechecked: dict[str, float] = {}


def _norm(value: str | None) -> str | None:
    return (str(value) if value is not None else "").strip().lower() or None


def _release(user_key: str, identifiers: Iterable[str]) -> None:
    for ident in identifiers:
        holders = _claims.get(ident)
        if holders is None:
            continue
        holders.discard(user_key)
        if not holders:
            del _claims[ident]


def _held(user_key: str) -> frozenset[str]:
    record = _by_user.get(user_key)
    return record[0] if record else _tombstones.get(user_key, frozenset())


def _owner(ident: str) -> str | None:
    """The one user carrying ``ident``, or None when nobody or several do."""
    holders = _claims.get(ident)
    if holders and len(holders) == 1:
        return next(iter(holders))
    return None


def register_user_identifiers(user_key: str | None, identifiers: Iterable[str | None]) -> None:
    """Record ``identifiers`` as the current identifiers of the SCIM user ``user_key``.

    Replaces what was recorded for that user. An identifier another user also
    carries is ambiguous and is not expanded for either user, until one of
    them is resolved again without it.
    """
    if not user_key:
        return
    key = str(user_key)
    ids = frozenset(n for n in (_norm(i) for i in identifiers) if n)
    with _lock:
        previous = _held(key)
        _by_user.pop(key, None)
        _tombstones.pop(key, None)
        _release(key, previous - ids)
        if not ids:
            return
        for ident in ids:
            _claims.setdefault(ident, set()).add(key)
        _by_user[key] = (ids, _now())
        while len(_by_user) > _MAX_USERS:
            evicted_key, (evicted_ids, _) = _by_user.popitem(last=False)
            shared = frozenset(i for i in evicted_ids if len(_claims.get(i, ())) > 1)
            _release(evicted_key, evicted_ids - shared)
            if shared:
                _tombstones[evicted_key] = shared


def forget_user(user_key: str | None) -> None:
    """SCIM no longer knows ``user_key``: drop every identifier they carried."""
    if not user_key:
        return
    key = str(user_key)
    with _lock:
        _release(key, _held(key))
        _by_user.pop(key, None)
        _tombstones.pop(key, None)
        _rechecked.pop(key, None)


def stale_conflicting_users(user_key: str | None) -> list[str]:
    """The other holders of ``user_key``'s shared identifiers worth re-reading from SCIM.

    Those not resolved within the TTL (or evicted), each at most once per TTL.
    Re-registering them with what SCIM lists now settles the conflict either way.
    """
    if not user_key:
        return []
    key = str(user_key)
    with _lock:
        now = _now()
        for other, at in list(_rechecked.items()):
            if now - at >= _RECORD_TTL_SECONDS:
                del _rechecked[other]
        others: set[str] = set()
        for ident in _held(key):
            holders = _claims.get(ident, set())
            if len(holders) > 1:
                others.update(holders - {key})
        due = []
        for other in sorted(others):
            record = _by_user.get(other)
            if record and now - record[1] < _RECORD_TTL_SECONDS:
                continue
            if other in _rechecked:
                continue
            _rechecked[other] = now
            due.append(other)
        return due


def known_identifiers(*values: str | None) -> set[str]:
    """The given identifiers, normalized, plus the unambiguous identifiers of the same user."""
    result: set[str] = set()
    with _lock:
        for value in values:
            n = _norm(value)
            if not n:
                continue
            result.add(n)
            owner = _owner(n)
            if owner is None:
                continue
            result.update(ident for ident in _held(owner) if _owner(ident) == owner)
    return result


def clear_user_identifiers() -> None:
    """Forget every recorded identifier (tests)."""
    with _lock:
        _by_user.clear()
        _claims.clear()
        _tombstones.clear()
        _rechecked.clear()
