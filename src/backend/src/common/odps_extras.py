"""
Per-element ODPS metadata kept as JSON next to an element's own columns.

An ODPS element (port, SBOM, support channel, team member) can carry an ``id``, ``tags``,
``customProperties``, ``authoritativeDefinitions`` and, in v1.1.0, ``deprecated``,
``synonyms`` and ``context``. The element tables hold these in one ``extra_json`` column
(the same shape contract servers use for their roles and custom properties), so the
export gives back what the import read.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Mapping, Optional

# Keys of an element payload (an API/ODPS dict, ``element_id`` for the ODPS ``id``) and of
# the stored JSON (``id``).
EXTRA_KEYS = (
    "tags", "customProperties", "authoritativeDefinitions", "deprecated", "synonyms", "context",
)
ID_KEY = "element_id"
STORED_ID = "id"


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _stored(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """The extras a payload holds, keyed as stored (empty values left out)."""
    found: Dict[str, Any] = {}
    element_id = payload.get(ID_KEY, payload.get("elementId"))
    if not _is_empty(element_id):
        found[STORED_ID] = str(element_id)
    for key in EXTRA_KEYS:
        if key in payload and not _is_empty(payload[key]):
            found[key] = payload[key]
    return found


def extras_json(payload: Mapping[str, Any]) -> Optional[str]:
    """The ``extra_json`` text of an element payload, None when it holds none."""
    found = _stored(payload)
    return json.dumps(found) if found else None


def merge_extras(stored: Optional[str], payload: Mapping[str, Any]) -> Optional[str]:
    """``stored`` with the extras the payload names replaced (a null or empty one clears
    it); the ones it leaves out stay, as for the other fields of a port update."""
    merged = read_extras(stored)
    sent = {ID_KEY: payload.get(ID_KEY, payload.get("elementId"))} if (
        ID_KEY in payload or "elementId" in payload) else {}
    sent.update({k: payload[k] for k in EXTRA_KEYS if k in payload})
    if ID_KEY in sent:
        merged.pop(STORED_ID, None)
    for key in EXTRA_KEYS:
        if key in sent:
            merged.pop(key, None)
    merged.update(_stored(sent))
    return json.dumps(merged) if merged else None


def read_extras(text: Optional[str]) -> Dict[str, Any]:
    """The stored extras as a dict (empty when none, or the text isn't a JSON object)."""
    if not text:
        return {}
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def mentions_extras(payload: Mapping[str, Any]) -> bool:
    return ID_KEY in payload or "elementId" in payload or any(k in payload for k in EXTRA_KEYS)


def import_payload(document: Dict[str, Any]) -> Dict[str, Any]:
    """An ODPS document as a product payload: the ``id`` of each port, SBOM, support channel
    and team member becomes its ``element_id`` (a port's ``id`` in the API is the stored
    row's, so the document's would be mistaken for it). Other keys stay as they are."""
    payload = dict(document)

    def renamed(items):
        out = []
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and "id" in item and ID_KEY not in item:
                value = item["id"]
                item = {k: v for k, v in item.items() if k != "id"}
                item[ID_KEY] = None if value is None else str(value)
            out.append(item)
        return out if isinstance(items, list) else items

    for section in ("inputPorts", "managementPorts", "support"):
        if section in payload:
            payload[section] = renamed(payload[section])
    if "outputPorts" in payload and isinstance(payload["outputPorts"], list):
        ports = [dict(p) if isinstance(p, dict) else p for p in renamed(payload["outputPorts"])]
        for port in ports:
            if isinstance(port, dict) and isinstance(port.get("sbom"), list):
                port["sbom"] = renamed(port["sbom"])
        payload["outputPorts"] = ports
    team = payload.get("team")
    if isinstance(team, dict) and "members" in team:
        payload["team"] = {**team, "members": renamed(team["members"])}
    return payload
