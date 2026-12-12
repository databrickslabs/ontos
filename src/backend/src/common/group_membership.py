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

A stored group principal may carry the group's workspace id (``group_principals``):
it is read by that id (``ws.groups.get``), so a renamed group keeps its members, and
by its name only when the workspace doesn't have the id or can't be read for it.

The reads use the app's short-timeout client (``get_directory_lookup_client``):
after a failed read no other is tried for ``FAILURE_TTL_SECONDS``, and reading one
group gives up after ``LOAD_DEADLINE_SECONDS``, so a request or a workflow step never
waits minutes for an unreachable workspace (#1865 review).
"""

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple, Union

from src.common.group_principals import GroupRef, group_ref_from_workspace
from src.common.logging import get_logger

logger = get_logger(__name__)

MEMBERS_TTL_SECONDS = 300.0
FAILURE_TTL_SECONDS = 60.0
# Nesting deeper than this is not expanded (a guard, not a product limit)
MAX_DEPTH = 10
# Reading one group (its members and nested groups) gives up after this long: the
# reads run while a request or a workflow step waits (#1865 review)
LOAD_DEADLINE_SECONDS = 30.0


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
    # The IdP's id of the group (SCIM ``externalId``), when the workspace has one
    external_id: Optional[str] = None


@dataclass(frozen=True)
class _Lookup:
    """A cached read: the members, or ``None``; ``failed`` when the workspace failed
    (rather than not having the group)."""

    members: Optional[GroupMembers]
    failed: bool = False
    # The workspace answered that it has no group of the stored id (deleted)
    gone: bool = False


GroupSpec = Union[str, GroupRef]


def scim_quote(value: str) -> str:
    """``value`` as a quoted SCIM string literal (backslash and double quote escaped)."""
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _ref_kind(member: Any) -> Optional[str]:
    """``users``, ``groups`` or ``serviceprincipals`` from a member's ``$ref``, if any."""
    ref = str(getattr(member, 'ref', None) or '').strip().lower()
    if not ref:
        return None
    return ref.split('/', 1)[0]


def _is_not_found(error: Exception) -> bool:
    from databricks.sdk.errors import NotFound

    return isinstance(error, NotFound)


def _default_client() -> Any:
    # Short timeouts: the SDK's defaults wait 300 s for an unreachable workspace
    from src.common.workspace_client import get_directory_lookup_client

    return get_directory_lookup_client()


def _as_ref(group: GroupSpec) -> GroupRef:
    return group if isinstance(group, GroupRef) else GroupRef(str(group or '').strip())


class GroupDirectory:
    """Cached, transitive group membership read from the workspace."""

    def __init__(
        self,
        client_factory: Optional[Callable[[], Any]] = None,
        *,
        ttl: float = MEMBERS_TTL_SECONDS,
        failure_ttl: float = FAILURE_TTL_SECONDS,
        max_depth: int = MAX_DEPTH,
        load_deadline: float = LOAD_DEADLINE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        on_gone: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._client_factory = client_factory or _default_client
        # Called with a stored id the workspace answered NotFound for (a deleted
        # group): the admins are told (``gone_group_alerts``, #1990)
        self._on_gone = on_gone
        self._ttl = ttl
        self._failure_ttl = failure_ttl
        self._max_depth = max_depth
        self._load_deadline = load_deadline
        self._clock = clock
        self._lock = threading.Lock()
        # 'name:<lowercased name>' / 'id:<group id>' -> (expires at, lookup)
        self._cache: Dict[str, Tuple[float, _Lookup]] = {}
        # lowercased name -> (expires at, ref or None): ``find``
        self._refs: Dict[str, Tuple[float, Optional[GroupRef]]] = {}
        # Until when the workspace is known to be unavailable (no client, or a read
        # failed): no read is tried before then, so a step or request doesn't wait
        # for it again on every group
        self._client_down_until = 0.0

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._refs.clear()
            self._client_down_until = 0.0

    # ----- queries ---------------------------------------------------------

    def members(
        self, group_name: Optional[str], group_id: Optional[str] = None,
    ) -> Optional[GroupMembers]:
        """The transitive members of the group; ``None`` when it can't be read.

        With ``group_id`` (a stored id, #1789) the group of that id, whatever its
        name now; when the workspace doesn't have that id, or can't be read for it,
        the group of that name (the fallback). A group the workspace doesn't have is
        unknown too: it has no members to grant.
        """
        return self._lookup(group_name, group_id).members

    def members_by_id(self, group_id: Optional[str]) -> Optional[GroupMembers]:
        """The transitive members of the group of that workspace id; ``None`` when the
        workspace doesn't have it or can't be read."""
        gid = str(group_id or '').strip()
        if not gid:
            return None
        return self._cached('id:' + gid, lambda: self._load_by_id(gid)).members

    def id_verdict(self, identities: Iterable[Optional[str]], group_id: Optional[str]) -> Optional[bool]:
        """Whether a user is in the group of that stored id, as far as the workspace
        can tell: ``True`` / ``False``, or ``None`` when it can't (the id couldn't be
        read, or the group was read only in part and the user isn't among the members
        found). A group the workspace no longer has (deleted) is ``False``."""
        gid = str(group_id or '').strip()
        if not gid:
            return None
        wanted = {str(i).strip().lower() for i in identities if i and str(i).strip()}
        lookup = self._cached('id:' + gid, lambda: self._load_by_id(gid))
        if lookup.gone:
            return False
        group = lookup.members
        if group is None:
            return None
        if wanted & group.identities:
            return True
        return False if group.complete else None

    def is_member(
        self, identities: Iterable[Optional[str]], group_name: Optional[str],
        group_id: Optional[str] = None,
    ) -> bool:
        """Whether a user (its email or user name, any case) is in the group, at any depth."""
        wanted = {str(i).strip().lower() for i in identities if i and str(i).strip()}
        if not wanted:
            return False
        group = self.members(group_name, group_id)
        return bool(group is not None and wanted & group.identities)

    def member_user_names(
        self, groups: Iterable[GroupSpec], *, complete_only: bool = False,
    ) -> List[str]:
        """User names of the members of the groups, at any depth, each once.

        ``complete_only``: when a group couldn't be read, or was read only in part,
        nobody (``[]``), not the members found: a caller that falls back when nobody
        resolves (owner approvals, #1784) then does, rather than reaching part of the
        members only. A group the workspace doesn't have adds nobody either way.
        """
        out: List[str] = []
        seen = set()
        for spec in groups:
            ref = _as_ref(spec)
            lookup = self._lookup(ref.name, ref.group_id)
            group = lookup.members
            if complete_only and (lookup.failed or (group is not None and not group.complete)):
                logger.warning(
                    "Group %s could not be read in full: its members are not used", ref.name,
                )
                return []
            if group is None:
                continue
            for user_name in group.user_names:
                if user_name.lower() not in seen:
                    seen.add(user_name.lower())
                    out.append(user_name)
        return out

    def find(self, group_name: Optional[str]) -> Optional[GroupRef]:
        """The workspace's group of that exact name (ignoring case), with its ids.

        ``None`` when the workspace doesn't have it or can't be read. Cached like
        ``members``. Used to store a group principal with its ids (#1789).
        """
        name = (group_name or '').strip()
        if not name:
            return None
        key = name.lower()
        now = self._clock()
        with self._lock:
            cached = self._refs.get(key)
            if cached and cached[0] > now:
                return cached[1]
            if self._client_down_until > now:
                return None
        ref, _ = self._find(name)
        with self._lock:
            ttl = self._ttl if ref is not None else self._failure_ttl
            self._refs[key] = (self._clock() + ttl, ref)
        return ref

    # ----- cache -----------------------------------------------------------

    def _lookup(self, group_name: Optional[str], group_id: Optional[str]) -> _Lookup:
        gid = str(group_id or '').strip()
        if gid:
            by_id = self._cached('id:' + gid, lambda: self._load_by_id(gid))
            if by_id.members is not None:
                return by_id
            if by_id.gone:
                # Deleted: a group created later under its name is another group
                # and gets nothing (the name is the fallback for an id that can't
                # be read, not for one the workspace no longer has)
                return by_id
        name = (group_name or '').strip()
        if not name:
            return _Lookup(None)
        by_name = self._cached('name:' + name.lower(), lambda: self._load(name))
        if gid and by_name.members is None:
            return _Lookup(None, failed=by_id.failed or by_name.failed)
        return by_name

    def _cached(self, key: str, load: Callable[[], _Lookup]) -> _Lookup:
        now = self._clock()
        with self._lock:
            cached = self._cache.get(key)
            if cached and cached[0] > now:
                return cached[1]
            if self._client_down_until > now:
                return _Lookup(None, failed=True)
        result = load()
        with self._lock:
            # A group not read in full, or not found, is read again after the short time
            complete = result.members is not None and result.members.complete
            ttl = self._ttl if complete else self._failure_ttl
            self._cache[key] = (self._clock() + ttl, result)
        return result

    def _workspace_failed(self) -> None:
        with self._lock:
            self._client_down_until = self._clock() + self._failure_ttl

    # ----- workspace reads -------------------------------------------------

    def _client(self) -> Optional[Any]:
        try:
            return self._client_factory()
        except Exception:
            logger.warning(
                "Group membership not read: no workspace client (retrying in %ss)",
                self._failure_ttl, exc_info=True,
            )
            self._workspace_failed()
            return None

    def _find(self, group_name: str) -> Tuple[Optional[GroupRef], bool]:
        ws = self._client()
        if ws is None:
            return None, True
        try:
            found = list(ws.groups.list(
                filter=f'displayName eq {scim_quote(group_name)}',
                attributes='id,displayName,externalId',
            ))
        except Exception:
            logger.warning("Failed to look up group %s", group_name, exc_info=True)
            self._workspace_failed()
            return None, True
        group = next(
            (g for g in found if str(getattr(g, 'display_name', '') or '').lower() == group_name.lower()),
            None,
        )
        if group is None:
            logger.info("Group %s not found in the workspace", group_name)
            return None, False
        return group_ref_from_workspace(group, group_name), False

    def _load(self, group_name: str) -> _Lookup:
        ws = self._client()
        if ws is None:
            return _Lookup(None, failed=True)
        try:
            found = list(ws.groups.list(
                filter=f'displayName eq {scim_quote(group_name)}',
                attributes='id,displayName,externalId,members',
            ))
        except Exception:
            logger.warning("Failed to look up group %s", group_name, exc_info=True)
            self._workspace_failed()
            return _Lookup(None, failed=True)
        # Only the group of that exact name (ignoring case): never another one
        group = next(
            (g for g in found if str(getattr(g, 'display_name', '') or '').lower() == group_name.lower()),
            None,
        )
        if group is None or not getattr(group, 'id', None):
            logger.info("Group %s not found in the workspace", group_name)
            return _Lookup(None)
        return _Lookup(self._expand(ws, group, group_name))

    def _load_by_id(self, group_id: str) -> _Lookup:
        ws = self._client()
        if ws is None:
            return _Lookup(None, failed=True)
        try:
            group = ws.groups.get(group_id)
        except Exception as e:
            if _is_not_found(e):
                logger.warning(
                    "Group id %s is no longer in the workspace: its approvals and "
                    "ownership reach nobody", group_id,
                )
                self._report_gone(group_id)
                return _Lookup(None, gone=True)
            logger.warning("Failed to read group id %s", group_id, exc_info=True)
            self._workspace_failed()
            return _Lookup(None, failed=True)
        # Only the group of that id (a client that answers otherwise is not trusted)
        if group is None or str(getattr(group, 'id', None) or '') != group_id:
            logger.info("Group id %s not found in the workspace", group_id)
            return _Lookup(None)
        return _Lookup(self._expand(ws, group, group_id))

    def _report_gone(self, group_id: str) -> None:
        if self._on_gone is None:
            return
        try:
            self._on_gone(group_id)
        except Exception:
            # The alert must never change the membership answer
            logger.error("Could not report gone group id %s", group_id, exc_info=True)

    def _expand(self, ws: Any, group: Any, fallback_name: str) -> GroupMembers:
        user_names: List[str] = []
        identities = set()
        nested: List[str] = []
        visited = {str(group.id)}
        failures: List[str] = []
        deadline = self._clock() + self._load_deadline
        self._collect(ws, group, 0, visited, user_names, identities, nested, failures, deadline)
        external_id = getattr(group, 'external_id', None)
        return GroupMembers(
            display_name=str(getattr(group, 'display_name', None) or fallback_name),
            group_id=str(group.id),
            user_names=tuple(user_names),
            identities=frozenset(identities),
            nested_groups=tuple(nested),
            complete=not failures,
            external_id=str(external_id) if isinstance(external_id, str) and external_id else None,
        )

    def _collect(
        self, ws: Any, group: Any, depth: int, visited: set,
        user_names: List[str], identities: set, nested: List[str], failures: List[str],
        deadline: float,
    ) -> None:
        for member in getattr(group, 'members', None) or []:
            member_id = str(getattr(member, 'value', None) or '').strip()
            if not member_id:
                continue
            if self._clock() > deadline:
                if 'deadline' not in failures:
                    logger.warning(
                        "Group %s: reading its members took longer than %ss; the rest is not read",
                        getattr(group, 'display_name', None), self._load_deadline,
                    )
                    failures.append('deadline')
                return
            kind = _ref_kind(member)
            if kind == 'serviceprincipals':
                self._add_service_principal(ws, member_id, identities, group, failures)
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
                # Not read in full: the owner expansion falls back, as for a failure
                failures.append(member_id)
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
            self._collect(
                ws, child, depth + 1, visited, user_names, identities, nested, failures, deadline,
            )

    @staticmethod
    def _add_service_principal(
        ws: Any, member_id: str, identities: set, group: Any, failures: List[str],
    ) -> None:
        """A service principal member counts by its application id (what an M2M
        caller's identity is). It is no user name: it gets no owner approvals."""
        try:
            principal = ws.service_principals.get(member_id)
        except Exception:
            logger.warning(
                "Failed to read a service principal in group %s",
                getattr(group, 'display_name', None), exc_info=True,
            )
            failures.append(member_id)
            return
        application_id = getattr(principal, 'application_id', None) if principal else None
        if isinstance(application_id, str) and application_id.strip():
            identities.add(application_id.strip().lower())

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
    """The app's group directory (one cache per process). A stored id the workspace
    no longer has is reported to the admins (``gone_group_alerts``)."""
    global _directory
    with _directory_lock:
        if _directory is None:
            from src.common.gone_group_alerts import report_gone_group

            _directory = GroupDirectory(on_gone=report_gone_group)
        return _directory


def set_group_directory(directory: Optional[GroupDirectory]) -> None:
    """Replace the app's group directory (tests); ``None`` builds a new one on next use."""
    global _directory
    with _directory_lock:
        _directory = directory
