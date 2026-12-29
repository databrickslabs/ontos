"""Property semantic identity shared with frontend/lib/semantic-property-identity.ts.

Roots retain contract#schema#name verbatim. Nested paths use contract/property/
followed by RFC3986-encoded schema and name segments. The first separator after
an internal contract id is / rather than #: no arbitrary root name (including
path-looking names) can collide. Never interpret a legacy leaf link as nested.
"""
from typing import Any, Iterator, Sequence
from urllib.parse import quote, unquote

NESTED_PROPERTY_MARKER = '/property/'


def nested_property_prefix(contract_id: str, schema_name: str = None) -> str:
    prefix = f'{contract_id}{NESTED_PROPERTY_MARKER}'
    return prefix if schema_name is None else prefix + quote(schema_name, safe='') + '/'


def property_entity_id(contract_id: str, schema_name: str, path: Sequence[str]) -> str:
    if not path:
        raise ValueError('A property path must contain a name')
    if len(path) == 1:
        return f'{contract_id}#{schema_name}#{path[0]}'
    return nested_property_prefix(contract_id, schema_name) + '/'.join(quote(s, safe='') for s in path)


def parse_nested_property_id(entity_id: str):
    owner, marker, suffix = entity_id.partition(NESTED_PROPERTY_MARKER)
    # A marker inside a legacy schema/property name is literal, never a path.
    if not marker or '#' in owner:
        return None
    parts = suffix.split('/')
    if len(parts) < 3:
        return None
    try:
        decoded = [unquote(p, errors='strict') for p in parts]
    except UnicodeDecodeError:
        return None
    # Reject malformed/noncanonical percent escapes, including encoded separators
    # that would otherwise admit multiple identities for the same path.
    if any(quote(p, safe='') != raw for p, raw in zip(decoded, parts)):
        return None
    return owner, decoded[0], decoded[1:]


def property_identity_parts(entity_id: str):
    nested = parse_nested_property_id(entity_id)
    if nested:
        return nested
    parts = entity_id.split('#', 2)
    return (parts[0], parts[1], [parts[2]]) if len(parts) == 3 else None


def walk_property_documents(properties: list[Any], parent: tuple[str, ...] = ()) -> Iterator:
    for value in properties or []:
        document = value.model_dump() if hasattr(value, 'model_dump') else value
        if not isinstance(document, dict):
            continue
        path = (*parent, document.get('name', 'column'))
        yield document, path
        yield from walk_property_documents(document.get('properties') or [], path)


def stored_property_paths(rows):
    """Resolve stored parent ids without relying on query order; refuse corrupt trees."""
    by_id = {row.id: row for row in rows}
    paths = {}
    for row in rows:
        chain, seen = [], set()
        current = row
        while current.id not in paths:
            if current.id in seen:
                raise ValueError('Invalid schema property hierarchy: cycle')
            seen.add(current.id)
            chain.append(current)
            if not current.parent_property_id:
                break
            if current.parent_property_id not in by_id:
                raise ValueError('Invalid schema property hierarchy: parent outside schema object')
            current = by_id[current.parent_property_id]
        for item in reversed(chain):
            paths[item.id] = (*paths.get(item.parent_property_id, ()), item.name)
    return paths
