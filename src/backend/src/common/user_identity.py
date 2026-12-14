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

Ambiguity is re-evaluated whenever a user's identifiers change: once SCIM
drops the identifier from one of the two users and that user is resolved
again, it belongs to the other user alone and expands again. A user's record
also lapses when they aren't resolved again within ``_RECORD_TTL_SECONDS``
(the TTL of the directory cache), so a claim of a user who no longer signs
in can't keep another user's identifier ambiguous until a restart. Every
request resolves its caller first, so the caller's own record is always
fresh when it is matched.

The registry is per process and bounded. A user who has not been resolved in
this process yet (or not within the TTL) is matched by the given email alone,
as before.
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
# SCIM user id -> (identifiers that user was last resolved with, expiry), oldest first
_by_user: "OrderedDict[str, tuple[frozenset[str], float]]" = OrderedDict()
# identifier -> SCIM user ids currently carrying it; ambiguous when more than one
_claims: dict[str, set[str]] = {}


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


def _expire(now: float) -> None:
    """Drop the records not refreshed within the TTL (oldest first; call with the lock)."""
    while _by_user:
        key, (ids, expires_at) = next(iter(_by_user.items()))
        if expires_at > now:
            break
        del _by_user[key]
        _release(key, ids)


def _owner(ident: str) -> str | None:
    """The one user carrying ``ident``, or None when nobody or several do."""
    holders = _claims.get(ident)
    if holders and len(holders) == 1:
        return next(iter(holders))
    return None


def register_user_identifiers(user_key: str | None, identifiers: Iterable[str | None]) -> None:
    """Record ``identifiers`` as the current identifiers of the SCIM user ``user_key``.

    Replaces what was recorded for that user and restarts its TTL. An
    identifier another user also carries is ambiguous and is not expanded for
    either user, until one of them no longer carries it.
    """
    if not user_key:
        return
    key = str(user_key)
    ids = frozenset(n for n in (_norm(i) for i in identifiers) if n)
    with _lock:
        now = _now()
        _expire(now)
        previous, _ = _by_user.pop(key, (frozenset(), 0.0))
        _release(key, previous - ids)
        if not ids:
            return
        for ident in ids:
            _claims.setdefault(ident, set()).add(key)
        _by_user[key] = (ids, now + _RECORD_TTL_SECONDS)
        while len(_by_user) > _MAX_USERS:
            evicted_key, (evicted_ids, _) = _by_user.popitem(last=False)
            _release(evicted_key, evicted_ids)


def known_identifiers(*values: str | None) -> set[str]:
    """The given identifiers, normalized, plus the unambiguous identifiers of the same user."""
    result: set[str] = set()
    with _lock:
        _expire(_now())
        for value in values:
            n = _norm(value)
            if not n:
                continue
            result.add(n)
            owner = _owner(n)
            if owner is None:
                continue
            ids, _ = _by_user.get(owner, (frozenset(), 0.0))
            result.update(ident for ident in ids if _owner(ident) == owner)
    return result


def clear_user_identifiers() -> None:
    """Forget every recorded identifier (tests)."""
    with _lock:
        _by_user.clear()
        _claims.clear()
