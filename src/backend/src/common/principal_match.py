"""Whether a stored user principal names a given caller.

A principal may be stored as an email or a username, padded, in any case, and
with a ``user:`` (reviewer picker, workflow resolver) or ``urn:user:`` (concept
owners) prefix. It names the caller when its key is one of the caller's
username or email keys (as in #2066).
"""

from typing import Optional, Set

_USER_PREFIXES = ('urn:user:', 'user:')


def principal_key(value: Optional[str]) -> str:
    """``value`` trimmed, lower-cased and without a ``user:``/``urn:user:`` prefix."""
    key = str(value or '').strip().lower()
    for prefix in _USER_PREFIXES:
        if key.startswith(prefix):
            key = key[len(prefix):].strip()
            break
    return key


def identity_keys(*values: Optional[str]) -> Set[str]:
    """The :func:`principal_key` of each non-empty value (a caller's username and email)."""
    return {k for k in (principal_key(v) for v in values) if k}


def names_one_of(value: Optional[str], identities: Set[str]) -> bool:
    """Whether ``value`` is one of ``identities`` (from :func:`identity_keys`)."""
    key = principal_key(value)
    return bool(key and key in identities)
