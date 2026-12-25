"""Confirmation tokens for destructive MCP tools (#2190).

With ``MCP_CONFIRM_DESTRUCTIVE`` on, the first call of a destructive tool returns a
preview and a token and changes nothing. The apply call repeats the token. A token is

* short lived (``MCP_CONFIRMATION_TTL_SECONDS``),
* single use: any apply attempt by its caller consumes it, success or not,
* bound to the caller, the tool and a hash of the exact arguments.

Where the tokens live: in this process's memory, keyed by the SHA-256 of the token so
a memory dump doesn't hold a usable one. The app runs as one process (``app.py`` starts
one uvicorn worker, and the MCP ``_sessions`` live in memory too), so a token issued by
one request is found by the next. A restart, or a second replica that didn't issue the
token, answers ``confirmation_token_invalid`` and the agent asks for a new preview: the
failure is closed, never an apply without a preview. If the app ever runs several
workers behind one endpoint, this store moves to a database table keyed the same way.
"""

import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger

logger = get_logger(__name__)

CONFIRMATION_REQUIRED_STATUS = "confirmation_required"
# Unknown, already used, or issued to another caller: not told apart, so a caller can't
# probe for other callers' tokens.
TOKEN_INVALID_CODE = "confirmation_token_invalid"
TOKEN_EXPIRED_CODE = "confirmation_token_expired"
# The token is the caller's own, but for another tool or other arguments.
TOKEN_MISMATCH_CODE = "confirmation_token_mismatch"
INVALID_ARGUMENTS_CODE = "invalid_arguments"

_MESSAGES = {
    TOKEN_INVALID_CODE: (
        "The confirmation token is not valid: it is unknown, was already used, or was "
        "issued to another caller. Call the tool again without a token for a new preview."
    ),
    TOKEN_EXPIRED_CODE: (
        "The confirmation token expired. Call the tool again without a token for a new "
        "preview."
    ),
    TOKEN_MISMATCH_CODE: (
        "The confirmation token was issued for another tool or other arguments, and is "
        "now void. Call the tool again without a token for a new preview."
    ),
}

# Outstanding tokens one caller may hold; the oldest is dropped past it.
MAX_TOKENS_PER_CALLER = 50
# Outstanding tokens in all; expired ones go first, then the oldest.
MAX_TOKENS_TOTAL = 5000


class ConfirmationError(CodedValueError):
    """A confirmation token the server refuses; ``code`` is one of the codes above."""

    def __init__(self, code: str):
        super().__init__(_MESSAGES[code])
        self.code = code


def arguments_digest(arguments: Dict[str, Any]) -> str:
    """SHA-256 of the arguments in a canonical form: any change to a value, a key or
    its type gives another digest."""
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def caller_binding(caller: Any, token_info: Any) -> str:
    """Who a token is issued to: the verified user (their email) behind this MCP token.

    A request with an API key only has no user: it is bound to the MCP token itself.
    A forwarded user is not interchangeable with another user, nor with the API key.
    """
    email = (getattr(caller, "email", None) or "").strip().lower()
    return "|".join((
        str(getattr(caller, "auth_path", "") or ""),
        email,
        str(getattr(token_info, "id", "") or ""),
    ))


def token_fingerprint(token: str) -> str:
    """A short, non-secret id of a token, for audit entries and logs."""
    return _hash(token)[:12]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class _Entry:
    caller: str
    tool: str
    arguments: str
    expires_at: float
    issued_at: float


@dataclass
class IssuedToken:
    token: str
    fingerprint: str
    expires_in_seconds: int
    arguments_sha256: str


class ConfirmationStore:
    """Issues and redeems confirmation tokens (see the module docstring)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._entries: Dict[str, _Entry] = {}
        self._lock = threading.Lock()

    def issue(
        self, caller: str, tool: str, arguments: Dict[str, Any], ttl_seconds: int
    ) -> IssuedToken:
        token = secrets.token_urlsafe(32)
        digest = arguments_digest(arguments)
        now = self._clock()
        entry = _Entry(caller, tool, digest, now + ttl_seconds, now)
        with self._lock:
            self._purge(now)
            self._entries[_hash(token)] = entry
            self._cap(caller)
        return IssuedToken(token, token_fingerprint(token), ttl_seconds, digest)

    def redeem(
        self, token: Any, caller: str, tool: str, arguments: Dict[str, Any]
    ) -> str:
        """Consume ``token`` for this call and return its fingerprint, or raise a
        ``ConfirmationError``.

        Another caller's token is answered as unknown and is left alone (they can't void
        it). The caller's own token is consumed by this attempt, whatever its outcome.
        """
        if not isinstance(token, str) or not token:
            raise ConfirmationError(TOKEN_INVALID_CODE)
        key = _hash(token)
        now = self._clock()
        with self._lock:
            self._purge(now, keep=key)
            entry = self._entries.get(key)
            if entry is None or not secrets.compare_digest(entry.caller, caller):
                raise ConfirmationError(TOKEN_INVALID_CODE)
            del self._entries[key]
        if now >= entry.expires_at:
            raise ConfirmationError(TOKEN_EXPIRED_CODE)
        if entry.tool != tool or not secrets.compare_digest(
            entry.arguments, arguments_digest(arguments)
        ):
            raise ConfirmationError(TOKEN_MISMATCH_CODE)
        return token_fingerprint(token)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)

    def _purge(self, now: float, keep: Optional[str] = None) -> None:
        # Expired entries go, except the one being redeemed: it answers "expired", not "unknown".
        for key in [k for k, e in self._entries.items() if now >= e.expires_at and k != keep]:
            del self._entries[key]

    def _cap(self, caller: str) -> None:
        mine = sorted(
            (k for k, e in self._entries.items() if e.caller == caller),
            key=lambda k: self._entries[k].issued_at,
        )
        for key in mine[: max(0, len(mine) - MAX_TOKENS_PER_CALLER)]:
            del self._entries[key]
        if len(self._entries) > MAX_TOKENS_TOTAL:
            oldest = sorted(self._entries, key=lambda k: self._entries[k].issued_at)
            for key in oldest[: len(self._entries) - MAX_TOKENS_TOTAL]:
                del self._entries[key]


# One store per process (the MCP handler is built per request).
confirmation_store = ConfirmationStore()
