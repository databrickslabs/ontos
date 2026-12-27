"""Stable ids for stored group principals (#1789).

A group used as an approver, a recipient or an owner-team member was stored by its
display name only. A rename in the workspace then cut it off: the name no longer
matches, or matches another group created under the old name. A stored group
principal now carries, next to its display name:

- ``id``: the workspace (SCIM) id of the group, the primary key;
- ``external_id``: the IdP's id of the group when the workspace has one (SCIM
  ``externalId``; the Entra object id for a group provisioned from Entra ID).

Matching prefers the id and falls back to the name (``GroupDirectory``): a principal
whose id can't be read in the workspace, or that has none (stored before, or not
found when stored), is matched by its name as before. A principal whose id the
workspace no longer has (the group was deleted) reaches nobody: a group created
later under the same name is another group.

**Where the ids are stored**

- In a ``group:`` principal string (workflow step ``approvers`` / ``recipients``
  and the notifications and approval targets resolved from them): the ids follow
  the name as ``group:<name>;id=<id>`` or ``group:<name>;id=<id>;ext=<external id>``.
  The string goes everywhere the name went (notification rows, ``require_all``
  targets), so nothing else needs another column. A legacy ``group:<name>`` is the
  same principal without ids.
- In a team member row (``member_type='group'``): the ``member_group_id`` and
  ``member_group_external_id`` columns next to ``member_identifier``.

The ids are looked up when the principal is saved (a workflow, a team member) and,
for a team's group stored before by its name only, on its first lookup through
``GroupDirectory`` (the lazy backfill). Migration ``t3_group_principal_ids`` only
adds the columns; it doesn't read the workspace. A group the workspace can't be
read for, or doesn't have, is stored by its name only.
"""

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

from src.common.logging import get_logger

logger = get_logger(__name__)

GROUP_PRINCIPAL_PREFIX = 'group:'

# Characters of a stored id: SCIM ids are digits, Entra object ids GUIDs. Kept
# strict, so only a real suffix is read as one (a group name may contain ``;``).
_ID_CHARS = r'[A-Za-z0-9._-]+'
_ID_SUFFIX_RE = re.compile(rf';id=(?P<id>{_ID_CHARS})(?:;ext=(?P<ext>{_ID_CHARS}))?$')
_VALID_ID_RE = re.compile(rf'^{_ID_CHARS}$')

# Step config keys whose value is an approvers / recipients spec
PRINCIPAL_CONFIG_KEYS = ('approvers', 'approver_role', 'recipients', 'reviewer_role')


@dataclass(frozen=True)
class GroupRef:
    """A stored group principal: its display name, and its ids when known."""

    name: str
    group_id: Optional[str] = None
    external_id: Optional[str] = None
    # Read by ``group_id`` only, never by ``name`` (a business-owner group, #1795): a
    # failed id read stays a failure, and another group with the name gets nothing
    id_only: bool = False

    @property
    def key(self) -> str:
        """The name as it's compared (ignoring case and surrounding spaces)."""
        return self.name.strip().lower()

    def with_ids(self, group_id: Optional[str], external_id: Optional[str]) -> 'GroupRef':
        return GroupRef(self.name, _valid_id(group_id), _valid_id(external_id) if group_id else None)

    def suffix(self) -> str:
        """``;id=<id>[;ext=<external id>]``, or ``''`` without an id."""
        if not self.group_id:
            return ''
        out = f';id={self.group_id}'
        if self.external_id:
            out += f';ext={self.external_id}'
        return out


def _valid_id(value: Optional[str]) -> Optional[str]:
    text = str(value or '').strip()
    return text if text and _VALID_ID_RE.match(text) else None


def split_group_ids(value: str) -> GroupRef:
    """A group principal without its ``group:`` prefix (``<name>[;id=..[;ext=..]]``).

    The name is returned as written (still escaped, if it was).
    """
    text = (value or '').strip()
    match = _ID_SUFFIX_RE.search(text)
    if not match or not text[:match.start()].strip():
        return GroupRef(text)
    return GroupRef(text[:match.start()].strip(), match.group('id'), match.group('ext'))


def parse_group_principal(value: Optional[str]) -> Optional[GroupRef]:
    """The group a ``group:<name>[;id=..]`` string names; ``None`` for anything else."""
    text = (value or '').strip()
    # Case-sensitive, as the resolver reads it (``GROUP:x`` is no group principal)
    if not text.startswith(GROUP_PRINCIPAL_PREFIX):
        return None
    ref = split_group_ids(text[len(GROUP_PRINCIPAL_PREFIX):])
    return ref if ref.name else None


def format_group_principal(ref: GroupRef) -> str:
    """``group:<name>`` followed by its ids, if any."""
    return f'{GROUP_PRINCIPAL_PREFIX}{ref.name}{ref.suffix()}'


def group_ref_from_workspace(group: Any, fallback_name: str) -> Optional[GroupRef]:
    """The ref of a workspace (SCIM) group; ``None`` without a usable id."""
    group_id = _valid_id(getattr(group, 'id', None))
    if not group_id:
        return None
    name = str(getattr(group, 'display_name', None) or fallback_name).strip() or fallback_name
    return GroupRef(name, group_id, _valid_id(getattr(group, 'external_id', None)))


# ----- step configs --------------------------------------------------------

def spec_group_names(spec: Any) -> List[str]:
    """The names of the ``group:`` principals without ids in a spec, as written."""
    if not isinstance(spec, str):
        return []
    out = []
    for segment in spec.split(','):
        ref = parse_group_principal(segment)
        if ref is not None and not ref.group_id:
            out.append(ref.name)
    return out


def with_group_ids_in_spec(spec: Any, resolve: Dict[str, GroupRef]) -> Any:
    """``spec`` with the ids of its ``group:`` principals that have none.

    ``resolve`` maps a name as written in the spec (lowercased) to its looked-up
    ref. A principal with ids keeps them; one not in ``resolve`` stays name-only.
    The same principal twice (with and without ids) is kept once, with the ids
    it was stored with (not ones looked up again, which may be a namesake's).
    """
    if not isinstance(spec, str) or GROUP_PRINCIPAL_PREFIX not in spec:
        return spec
    stored = set()
    for raw in spec.split(','):
        ref = parse_group_principal(raw.strip())
        if ref is not None and ref.group_id:
            stored.add(ref.name.strip().lower())
    segments: List[str] = []
    seen = set()
    for raw in spec.split(','):
        segment = raw.strip()
        if not segment:
            continue
        ref = parse_group_principal(segment)
        if ref is not None:
            if not ref.group_id and ref.name.strip().lower() in stored:
                continue  # the occurrence with its stored ids is kept
            if not ref.group_id:
                found = resolve.get(ref.name.strip().lower())
                if found is not None and found.group_id:
                    # The name stays as written (escaped); the ids are added
                    ref = GroupRef(ref.name, found.group_id, found.external_id)
            segment = format_group_principal(ref)
            dedup = (GROUP_PRINCIPAL_PREFIX, ref.name.strip().lower())
        else:
            dedup = ('', segment)
        if dedup in seen:
            continue
        seen.add(dedup)
        segments.append(segment)
    return ','.join(segments)


def config_group_names(config: Optional[Dict[str, Any]]) -> List[str]:
    """The ``group:`` names without ids in a step config's principal specs."""
    if not isinstance(config, dict):
        return []
    names: List[str] = []
    for key in PRINCIPAL_CONFIG_KEYS:
        names.extend(spec_group_names(config.get(key)))
    return names


def with_group_ids_in_config(
    config: Optional[Dict[str, Any]], resolve: Dict[str, GroupRef],
) -> Optional[Dict[str, Any]]:
    """A copy of a step config with ids on its ``group:`` principals (see above)."""
    if not isinstance(config, dict):
        return config
    out = dict(config)
    for key in PRINCIPAL_CONFIG_KEYS:
        if key in out:
            out[key] = with_group_ids_in_spec(out[key], resolve)
    return out


def resolve_group_names(names: Iterable[str], decode=None) -> Dict[str, GroupRef]:
    """Look the names up in the workspace (``GroupDirectory.find``).

    ``decode`` turns a name as written into the group's name (the designer's
    ``%2C`` escapes). The result is keyed by the name as written, lowercased; a
    name that can't be resolved is left out, with a warning.
    """
    from src.common.group_membership import get_group_directory

    directory = get_group_directory()
    out: Dict[str, GroupRef] = {}
    for written in dict.fromkeys(n.strip() for n in names if n and n.strip()):
        name = decode(written) if decode else written
        found = directory.find(name)
        if found is None:
            logger.warning(
                "Group %s not resolved in the workspace: stored by its name only", name,
            )
            continue
        out[written.lower()] = found
    return out


def assigned_groups_name_user(
    assigned_groups: Iterable[Optional[str]], email: Optional[str], identities: Iterable[str],
) -> bool:
    """Whether a role's ``assigned_groups`` names the user itself, not a group.

    The user's email (a service principal's: its id) in ``assigned_groups`` is the
    documented bootstrap of the first admin when SCIM can't read groups; it is no
    longer one of the user's groups (#1789). The user's other identifiers (#1842)
    count too, but only those that are emails: a workspace group may be named like
    someone's user name or alias, and its members are not that user.
    """
    entries = {str(g).strip().lower() for g in assigned_groups or () if g and str(g).strip()}
    if not entries:
        return False
    email_norm = str(email or '').strip().lower()
    names = {i for i in identities if i and '@' in i}
    if email_norm:
        names.add(email_norm)
    return bool(names & entries)
