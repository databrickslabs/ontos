"""Map ODCS nested properties to the existing parent_property_id relation."""
from typing import Any, Dict, Iterator, List, Optional, Tuple
from uuid import uuid4


def property_rows(
    properties: List[Any], parent_id: Optional[str] = None,
) -> Iterator[Tuple[Dict[str, Any], str, Optional[str], int]]:
    """Read parents before children, with a separate position within each sibling list."""
    for position, value in enumerate(properties or []):
        document = value.model_dump() if hasattr(value, 'model_dump') else value
        row_id = str(uuid4())
        yield document, row_id, parent_id, position
        yield from property_rows(document.get('properties') or [], row_id)


def nest_properties(rows: List[Any], documents: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Nest already-serialized columns by their stored parent ids, in sibling order.

    A missing/cross-object parent or a cycle cannot describe an ODCS tree. Refuse
    that export rather than dropping columns, changing their meaning, or recursing
    forever. Validate every component, including a cycle with no root.
    """
    keys = [row.id if row.id is not None else id(row) for row in rows]
    parents = {key: row.parent_property_id for key, row in zip(keys, rows)}
    complete = set()
    for key in keys:
        path = set()
        current = key
        while current is not None and current not in complete:
            if current not in parents:
                raise ValueError('Invalid schema property hierarchy: parent outside schema object')
            if current in path:
                raise ValueError('Invalid schema property hierarchy: cycle')
            path.add(current)
            current = parents[current]
        complete.update(path)

    by_id = dict(zip(keys, documents))
    roots = []
    for key, document in zip(keys, documents):
        parent = parents[key]
        if parent is None:
            roots.append(document)
        else:
            by_id[parent].setdefault('properties', []).append(document)
    return roots
