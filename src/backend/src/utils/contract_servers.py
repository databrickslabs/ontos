"""The ODCS fields of a contract server.

A server row has the common fields (``id``, ``server``, ``type``,
``description``, ``environment``) as columns and its ``roles`` and
``customProperties`` as JSON. Every other field of the server's type
(``host``, ``port``, ``format``, ``stagingDir``, ``serviceName`` ...) is a
key/value row, so the fields of every ODCS server type round-trip, including
the ones a type requires (``format`` for azure, ``dataset`` for bigquery ...).
"""
from typing import Any, Dict, List, Optional

from src.utils.odcs_values import dumps, strict_loads

# Server fields that are columns of the server row (or JSON columns), not key/value rows
SERVER_COLUMNS = ('id', 'server', 'type', 'description', 'environment', 'roles',
                  'customProperties', 'properties')
# The server fields ``ServerConfig`` has its own field for: an update payload
# (dumped without its nulls) leaves out a cleared one, so the ``properties`` map
# never fills them
NAMED_FIELDS = ('host', 'port', 'database', 'schema', 'catalog', 'project', 'account',
                'region', 'location')
# Named fields the contract page's server form doesn't show: a save keeps them
FORM_UNSENT_FIELDS = ('catalog', 'project', 'account', 'region')
# ODCS server fields that are not strings
_INTEGER_FIELDS = ('port',)


def _text_port(key: str, value: Any) -> bool:
    """A stored ``port`` that is no number (``${PORT}``): the read keeps it in the
    ``properties`` map, since ``ServerConfig.port`` takes only numbers."""
    return key == 'port' and isinstance(value, str) and not value.strip().isdigit()


def property_values(server: Dict[str, Any]) -> Dict[str, str]:
    """The key/value rows of an ODCS server: the entries of the Ontos
    ``properties`` map (the server form's extra fields), then its type's fields,
    which win: a map read back from a stored server can still hold an edited
    field (a top-level value and a ``ServerConfig`` field leave the map's entry
    out). A top-level null doesn't: the contract API returns a ``${PORT}`` port
    as ``port: null`` plus the map's entry, and a page save sends it back so."""
    values: Dict[str, str] = {}
    extra = server.get('properties')
    extra_items = [(k, v) for k, v in (extra if isinstance(extra, dict) else {}).items()
                   if server.get(k) is None and (k not in NAMED_FIELDS or _text_port(k, v))]
    items = extra_items + list(server.items())
    for key, value in items:
        if key in SERVER_COLUMNS or value is None:
            continue
        values[key] = value if isinstance(value, str) else dumps(value)
    return values


def odcs_property_value(key: str, text: Optional[str]) -> Any:
    """A stored server field as ODCS has it: ``port`` as a number, a JSON
    object or array decoded, any other text as is."""
    if text is None:
        return None
    if key in _INTEGER_FIELDS:
        try:
            return int(text)
        except ValueError:
            return text
    if text[:1] in ('[', '{'):
        try:
            return strict_loads(text)
        except ValueError:
            return text
    return text


def json_list_text(value: Any) -> Optional[str]:
    """``roles`` / ``customProperties`` for their JSON column."""
    return dumps(value) if value else None


def json_list(text: Optional[str]) -> Optional[List[Any]]:
    """A JSON column back as a list (``None`` when empty or unreadable)."""
    if not text:
        return None
    try:
        value = strict_loads(text)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, list) and value else None


def keep_unsent_server_fields(servers: List[Dict[str, Any]], stored: List[Any]) -> None:
    """Complete the servers of a contract page save with the stored ``roles``,
    ``customProperties`` and ``catalog`` / ``project`` / ``account`` / ``region``
    of a server the payload names without them. A server is matched by its ODCS
    id, else by its ``server`` identifier.

    The null rule for servers: a key **left out** keeps the stored value, a key
    **sent as null** clears it. The server form sends null for a field it
    clears and for the previous type's fields on a type change; an older client
    that leaves the keys out keeps them. (The schema editor's
    ``keep_unsent_fields`` differs: there null counts as not sent.)"""
    by_id = {s.stable_id: s for s in stored if s.stable_id}
    by_name = {s.server: s for s in stored if s.server}
    for server in servers:
        row = by_id.get(server.get('id')) or by_name.get(server.get('server'))
        if row is None:
            continue
        if not server.get('id') and row.stable_id:
            server['id'] = row.stable_id
        if 'roles' not in server and row.roles_json:
            server['roles'] = json_list(row.roles_json)
        if 'customProperties' not in server and row.custom_properties_json:
            server['customProperties'] = json_list(row.custom_properties_json)
        # named fields an older server form neither shows nor sends
        rows = {p.key: p.value for p in getattr(row, 'properties', None) or []}
        for key in FORM_UNSENT_FIELDS:
            if key not in server and rows.get(key) is not None:
                server[key] = rows[key]
