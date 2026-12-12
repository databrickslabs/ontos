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

The registry is per process and bounded. A user who has not been resolved in
this process yet is matched by the given email alone, as before.
"""

import threading
from collections import OrderedDict
from collections.abc import Iterable

_MAX_USERS = 10_000

_lock = threading.Lock()
# SCIM user id -> identifiers that user was last resolved with
_by_user: "OrderedDict[str, frozenset[str]]" = OrderedDict()
# identifier -> owning SCIM user id, or "" when two users carry it
_claims: dict[str, str] = {}
_AMBIGUOUS = ""


def _norm(value: str | None) -> str | None:
    return (str(value) if value is not None else "").strip().lower() or None


def _release(user_key: str, identifiers: Iterable[str]) -> None:
    for ident in identifiers:
        if _claims.get(ident) == user_key:
            del _claims[ident]


def register_user_identifiers(user_key: str | None, identifiers: Iterable[str | None]) -> None:
    """Record ``identifiers`` as the current identifiers of the SCIM user ``user_key``.

    Replaces what was recorded for that user. An identifier another user already
    carries becomes ambiguous and is not expanded for either user.
    """
    if not user_key:
        return
    key = str(user_key)
    ids = {n for n in (_norm(i) for i in identifiers) if n}
    with _lock:
        previous = _by_user.pop(key, frozenset())
        _release(key, previous - ids)
        for ident in ids:
            owner = _claims.get(ident)
            if owner is None:
                _claims[ident] = key
            elif owner != key:
                _claims[ident] = _AMBIGUOUS
        if ids:
            _by_user[key] = frozenset(ids)
        while len(_by_user) > _MAX_USERS:
            evicted_key, evicted_ids = _by_user.popitem(last=False)
            _release(evicted_key, evicted_ids)


def known_identifiers(*values: str | None) -> set[str]:
    """The given identifiers, normalized, plus the unambiguous identifiers of the same user."""
    result: set[str] = set()
    with _lock:
        for value in values:
            n = _norm(value)
            if not n:
                continue
            result.add(n)
            owner = _claims.get(n)
            if not owner:
                continue
            for ident in _by_user.get(owner, frozenset()):
                if _claims.get(ident) == owner:
                    result.add(ident)
    return result


def clear_user_identifiers() -> None:
    """Forget every recorded identifier (tests)."""
    with _lock:
        _by_user.clear()
        _claims.clear()
