"""A small SCIM directory for the mock workspace client (``MOCK_WORKSPACE_CLIENT=true``).

The mock client is a ``MagicMock``: it has no users or groups, so group approvers
can't be tried locally. With ``MOCK_WORKSPACE_DIRECTORY`` naming a JSON file, its
``users`` and ``groups`` APIs answer from that file, as the workspace's SCIM API does:

.. code-block:: json

    {
      "users": [{"userName": "ann@example.com", "displayName": "Ann"}],
      "groups": [
        {"displayName": "approvers", "members": ["user:ann@example.com", "group:emea"]},
        {"displayName": "emea", "externalId": "5f0c...", "members": ["user:bob@example.com"]}
      ]
    }

- a group's ``members`` are users and groups (``Users/<id>`` / ``Groups/<id>``
  references), direct members only: a nested group is a member, not its members;
- a user's ``groups`` are the groups it is a direct member of (SCIM ``user.groups``);
- ``users.list`` / ``groups.list`` take the ``userName eq "<x>"`` and
  ``displayName eq "<x>"`` filters, the only ones the app sends for these reads.

Ids are derived from the names unless the file gives them (``id``). A group may have
an ``externalId`` (the IdP's id, as for a group provisioned from Entra ID).
"""

import json
import re
from typing import Any, Dict, Iterator, List, Optional

from databricks.sdk.errors import NotFound
from databricks.sdk.service.iam import ComplexValue, Group, User

_FILTER_RE = re.compile(r'^\s*(\w+)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*$', re.IGNORECASE)


def _unquote(value: str) -> str:
    return re.sub(r'\\(.)', r'\1', value)


def _member(value: str) -> str:
    """A member as ``user:<name>`` / ``group:<name>``; anything else is an error."""
    kind, sep, name = str(value).strip().partition(':')
    kind = kind.strip().lower()
    if not sep or kind not in ('user', 'group') or not name.strip():
        raise ValueError(f'Mock directory: a member is user:<name> or group:<name>, not {value!r}')
    return f'{kind}:{name.strip()}'


class MockDirectory:
    """Users and groups for the mock client, from a JSON document."""

    def __init__(self, data: Dict[str, Any]) -> None:
        self._users: Dict[str, Dict[str, Any]] = {}
        self._groups: Dict[str, Dict[str, Any]] = {}
        for raw in data.get('users') or []:
            user_name = str(raw['userName']).strip()
            self._users[str(raw.get('id') or f'u-{user_name.lower()}')] = {
                'userName': user_name,
                'displayName': raw.get('displayName') or user_name,
                'emails': list(raw.get('emails') or ([user_name] if '@' in user_name else [])),
            }
        for raw in data.get('groups') or []:
            name = str(raw['displayName']).strip()
            self._groups[str(raw.get('id') or f'g-{name.lower()}')] = {
                'displayName': name,
                'externalId': raw.get('externalId'),
                'members': [_member(m) for m in raw.get('members') or []],
            }
        # Users named only as members exist too
        for group in self._groups.values():
            for member in group['members']:
                if member.startswith('user:') and self._user_id(member[5:]) is None:
                    user_name = member[5:].strip()
                    self._users[f'u-{user_name.lower()}'] = {
                        'userName': user_name, 'displayName': user_name,
                        'emails': [user_name] if '@' in user_name else [],
                    }

    @classmethod
    def from_file(cls, path: str) -> 'MockDirectory':
        with open(path, encoding='utf-8') as handle:
            return cls(json.load(handle))

    # ----- lookups -----------------------------------------------------------

    def _user_id(self, user_name: str) -> Optional[str]:
        wanted = user_name.strip().lower()
        return next((uid for uid, u in self._users.items() if u['userName'].lower() == wanted), None)

    def _group_id(self, name: str) -> Optional[str]:
        wanted = name.strip().lower()
        return next((gid for gid, g in self._groups.items() if g['displayName'].lower() == wanted), None)

    def _member_refs(self, group: Dict[str, Any]) -> List[ComplexValue]:
        refs: List[ComplexValue] = []
        for member in group['members']:
            kind, _, name = member.partition(':')
            if kind == 'user':
                uid = self._user_id(name)
                if uid:
                    refs.append(ComplexValue(value=uid, ref=f'Users/{uid}', display=name))
            elif kind == 'group':
                gid = self._group_id(name)
                if gid:
                    refs.append(ComplexValue(
                        value=gid, ref=f'Groups/{gid}', display=self._groups[gid]['displayName'],
                    ))
        return refs

    def _group(self, gid: str) -> Group:
        group = self._groups[gid]
        return Group(
            id=gid, display_name=group['displayName'], external_id=group.get('externalId'),
            members=self._member_refs(group),
        )

    def _user(self, uid: str) -> User:
        user = self._users[uid]
        direct = [
            ComplexValue(value=gid, display=g['displayName'], ref=f'Groups/{gid}')
            for gid, g in self._groups.items()
            if f"user:{user['userName']}".lower() in {m.lower() for m in g['members']}
        ]
        return User(
            id=uid,
            user_name=user['userName'],
            display_name=user['displayName'],
            emails=[ComplexValue(value=e, primary=i == 0) for i, e in enumerate(user['emails'])],
            groups=direct,
            active=True,
        )

    # ----- SDK surface -------------------------------------------------------

    @staticmethod
    def _filter(filter: Optional[str], attribute: str) -> Optional[str]:
        if not filter:
            return None
        match = _FILTER_RE.match(filter)
        if not match or match.group(1).lower() != attribute.lower():
            raise ValueError(f'Mock directory: unsupported filter {filter!r}')
        return _unquote(match.group(2))

    def list_users(self, filter: Optional[str] = None, **_: Any) -> Iterator[User]:
        wanted = self._filter(filter, 'userName')
        for uid, user in self._users.items():
            if wanted is None or user['userName'].lower() == wanted.lower():
                yield self._user(uid)

    def get_user(self, id: str) -> User:
        if id not in self._users:
            raise NotFound(f'User {id} not found')
        return self._user(id)

    def list_groups(self, filter: Optional[str] = None, **_: Any) -> Iterator[Group]:
        wanted = self._filter(filter, 'displayName')
        for gid, group in self._groups.items():
            if wanted is None or group['displayName'].lower() == wanted.lower():
                yield self._group(gid)

    def get_group(self, id: str) -> Group:
        if id not in self._groups:
            raise NotFound(f'Group {id} not found')
        return self._group(id)

    def install(self, mock_client: Any) -> None:
        """Answer the mock client's ``users`` and ``groups`` reads from this directory."""
        mock_client.users.list.side_effect = self.list_users
        mock_client.users.get.side_effect = self.get_user
        mock_client.groups.list.side_effect = self.list_groups
        mock_client.groups.get.side_effect = self.get_group
