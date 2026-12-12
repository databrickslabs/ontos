"""Server-side group membership, for groups used as approvers and recipients (#1789).

The caller's token groups (SCIM ``user.groups``) name only the groups the user is a
direct member of, and nothing when the SCIM read fails. A group approver
(``group:<name>``) then reached only part of its members, or none. Here the members
of a group are read from the workspace, with the app's own client:

- ``ws.groups.list(filter='displayName eq "<name>"')`` finds the group;
- its ``members`` are users (``Users/<id>``), service principals or groups
  (``Groups/<id>``). A nested group is expanded too, so a member of a group inside
  the approver group is a member (transitively, cycle-safe, ``MAX_DEPTH`` levels);
- a user member is read with ``ws.users.get(id)`` for its user name and emails.

Results are cached (``MEMBERS_TTL_SECONDS``), so the bell and the approval check
don't read the workspace on every call: a change of membership in the workspace counts
within ``MEMBERS_TTL_SECONDS``. A group that can't be read is "unknown" (``None``),
cached for a shorter time (``FAILURE_TTL_SECONDS``): it grants nothing, and the
workspace isn't asked again on every check while it is unreachable. A group read in
part (a member or nested group failed) keeps the members found, for the shorter time.
"""

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

from src.common.logging import get_logger

logger = get_logger(__name__)

MEMBERS_TTL_SECONDS = 300.0
FAILURE_TTL_SECONDS = 60.0
# Nesting deeper than this is not expanded (a guard, not a product limit)
MAX_DEPTH = 10


@dataclass(frozen=True)
class GroupMembers:
    """The transitive user members of one group."""

    # Display name of the group as the workspace has it
    display_name: str
    # Workspace (SCIM) id of the group
    group_id: str
    # User names, in the order they were found (one per user)
    user_names: Tuple[str, ...]
    # User names and emails, lowercased: what a caller's identity is compared with
    identities: FrozenSet[str]
    # Display names of the groups nested in it (any depth)
    nested_groups: Tuple[str, ...] = ()
    # False when a member or a nested group couldn't be read: the members found
    # count, and the group is read again after FAILURE_TTL_SECONDS
    complete: bool = True


def scim_quote(value: str) -> str:
    """``value`` as a quoted SCIM string literal (backslash and double quote escaped)."""
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _ref_kind(member: Any) -> Optional[str]:
    """``users``, ``groups`` or ``serviceprincipals`` from a member's ``$ref``, if any."""
    ref = str(getattr(member, 'ref', None) or '').strip().lower()
    if not ref:
        return None
    return ref.split('/', 1)[0]


def _default_client() -> Any:
    from src.common.workspace_client import get_workspace_client

    return get_workspace_client()


class GroupDirectory:
    """Cached, transitive group membership read from the workspace."""

    def __init__(
        self,
        client_factory: Optional[Callable[[], Any]] = None,
        *,
        ttl: float = MEMBERS_TTL_SECONDS,
        failure_ttl: float = FAILURE_TTL_SECONDS,
        max_depth: int = MAX_DEPTH,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client_factory = client_factory or _default_client
        self._ttl = ttl
        self._failure_ttl = failure_ttl
        self._max_depth = max_depth
        self._clock = clock
        self._lock = threading.Lock()
        # lowercased group name -> (expires at, members or None when unknown)
        self._cache: Dict[str, Tuple[float, Optional[GroupMembers]]] = {}
        # Until when the client is known to be unavailable
        self._client_down_until = 0.0

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._client_down_until = 0.0

    # ----- queries ---------------------------------------------------------

    def members(self, group_name: Optional[str]) -> Optional[GroupMembers]:
        """The transitive members of ``group_name``; ``None`` when it can't be read.

        A group the workspace doesn't have is unknown too: it has no members to grant.
        """
        name = (group_name or '').strip()
        if not name:
            return None
        key = name.lower()
        now = self._clock()
        with self._lock:
            cached = self._cache.get(key)
            if cached and cached[0] > now:
                return cached[1]
            if self._client_down_until > now:
                return None
        result = self._load(name)
        with self._lock:
            ttl = self._ttl if result is not None and result.complete else self._failure_ttl
            self._cache[key] = (self._clock() + ttl, result)
        return result

    def is_member(self, identities: Iterable[Optional[str]], group_name: Optional[str]) -> bool:
        """Whether a user (its email or user name, any case) is in the group, at any depth."""
        wanted = {str(i).strip().lower() for i in identities if i and str(i).strip()}
        if not wanted:
            return False
        group = self.members(group_name)
        return bool(group is not None and wanted & group.identities)

    def member_user_names(self, group_names: Iterable[str]) -> List[str]:
        """User names of the members of the groups, at any depth, each once."""
        out: List[str] = []
        seen = set()
        for group_name in group_names:
            group = self.members(group_name)
            if group is None:
                continue
            for user_name in group.user_names:
                if user_name.lower() not in seen:
                    seen.add(user_name.lower())
                    out.append(user_name)
        return out

    # ----- workspace reads -------------------------------------------------

    def _client(self) -> Optional[Any]:
        try:
            return self._client_factory()
        except Exception:
            logger.warning(
                "Group membership not read: no workspace client (retrying in %ss)",
                self._failure_ttl, exc_info=True,
            )
            with self._lock:
                self._client_down_until = self._clock() + self._failure_ttl
            return None

    def _load(self, group_name: str) -> Optional[GroupMembers]:
        ws = self._client()
        if ws is None:
            return None
        try:
            found = list(ws.groups.list(
                filter=f'displayName eq {scim_quote(group_name)}',
                attributes='id,displayName,members',
            ))
        except Exception:
            logger.warning("Failed to look up group %s", group_name, exc_info=True)
            return None
        # Only the group of that exact name (ignoring case): never another one
        group = next(
            (g for g in found if str(getattr(g, 'display_name', '') or '').lower() == group_name.lower()),
            None,
        )
        if group is None or not getattr(group, 'id', None):
            logger.info("Group %s not found in the workspace", group_name)
            return None
        user_names: List[str] = []
        identities = set()
        nested: List[str] = []
        visited = {str(group.id)}
        failures: List[str] = []
        self._collect(ws, group, 0, visited, user_names, identities, nested, failures)
        return GroupMembers(
            display_name=str(getattr(group, 'display_name', None) or group_name),
            group_id=str(group.id),
            user_names=tuple(user_names),
            identities=frozenset(identities),
            nested_groups=tuple(nested),
            complete=not failures,
        )

    def _collect(
        self, ws: Any, group: Any, depth: int, visited: set,
        user_names: List[str], identities: set, nested: List[str], failures: List[str],
    ) -> None:
        for member in getattr(group, 'members', None) or []:
            member_id = str(getattr(member, 'value', None) or '').strip()
            if not member_id:
                continue
            kind = _ref_kind(member)
            if kind == 'serviceprincipals':
                continue
            if kind != 'groups' and self._add_user(
                ws, member_id, user_names, identities, group, kind, failures,
            ):
                continue
            if kind not in (None, 'groups'):
                continue
            # A nested group (or a member of unknown kind that isn't a user)
            if member_id in visited:
                continue
            visited.add(member_id)
            if depth + 1 > self._max_depth:
                logger.warning(
                    "Group %s: nesting deeper than %d levels not expanded",
                    getattr(group, 'display_name', None), self._max_depth,
                )
                continue
            try:
                child = ws.groups.get(member_id)
            except Exception:
                logger.warning(
                    "Failed to read a group nested in %s", getattr(group, 'display_name', None),
                    exc_info=True,
                )
                failures.append(member_id)
                continue
            if child is None:
                continue
            child_name = getattr(child, 'display_name', None)
            if child_name:
                nested.append(str(child_name))
            self._collect(ws, child, depth + 1, visited, user_names, identities, nested, failures)

    @staticmethod
    def _add_user(
        ws: Any, member_id: str, user_names: List[str], identities: set,
        group: Any, kind: Optional[str], failures: List[str],
    ) -> bool:
        """Add the user ``member_id``; ``False`` when it isn't a user that could be read."""
        try:
            user = ws.users.get(member_id)
        except Exception:
            if kind == 'users':
                logger.warning(
                    "Failed to resolve a member of group %s", getattr(group, 'display_name', None),
                    exc_info=True,
                )
                failures.append(member_id)
                return True
            return False
        user_name = str(getattr(user, 'user_name', None) or '').strip() if user else ''
        if not user_name:
            return kind == 'users'
        if user_name.lower() not in identities:
            user_names.append(user_name)
        identities.add(user_name.lower())
        for email in getattr(user, 'emails', None) or []:
            value = str(getattr(email, 'value', None) or '').strip().lower()
            if value:
                identities.add(value)
        return True


_directory: Optional[GroupDirectory] = None
_directory_lock = threading.Lock()


def get_group_directory() -> GroupDirectory:
    """The app's group directory (one cache per process)."""
    global _directory
    with _directory_lock:
        if _directory is None:
            _directory = GroupDirectory()
        return _directory


def set_group_directory(directory: Optional[GroupDirectory]) -> None:
    """Replace the app's group directory (tests); ``None`` builds a new one on next use."""
    global _directory
    with _directory_lock:
        _directory = directory
