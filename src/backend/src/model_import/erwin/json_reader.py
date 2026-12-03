"""Reader for erwin Data Modeler JSON exports.

erwin's JSON export is undocumented. It is a flat array: a header object, then
one object per model object::

    [
      {"Version": "1.0", "Encoding": "UTF-8", "Description": "...Erwin Generated JSON File..."},
      {"O_Id": "1886", "O_Type": "1075838979", "Parent_Id": "1", "Name": "Duty Requirement",
       "Properties": {"1073742126": ["Duty Requirement", "kString"],
                      "1073742128": ["{B559881B-…}+00000000", "kLongId"], …}},
      …
    ]

Object types and properties are erwin metamodel IDs, not names, and references
are short IDs (``O_Id``) rather than GUIDs. Only stored values are exported;
values erwin derives (physical names, physical types, most null options) are
missing, so ``builder.py`` fills them from domains and keys.

This reader translates the metamodel IDs it knows to the property names of the
XML export and the short IDs to GUIDs (``kLongId``), producing the same
``RawModel`` as ``xml_reader``. Objects therefore keep the IDs they have in an
XML export of the same model, so XML and JSON imports of one model match up.
UDP values are keyed by the ID of their ``Property_Type`` object, whose name
(e.g. ``Entity.Logical.Notes``) becomes the ``UDP:<name>`` key.

The ID tables were derived by matching objects of the same model exported as
XML and JSON (erwin Data Modeler 15, file version 10.10). That model had no
views, subtype symbols, validation rules, schemas or defaults, so their IDs are
not known yet: objects of unrecognised types are skipped with a warning that
suggests the XML export, and unknown properties are ignored.
"""
from __future__ import annotations

import json
from typing import IO, Any, Dict, List, Optional, Union

from src.common.logging import get_logger
from src.model_import.erwin.xml_reader import ErwinParseError, RawModel, RawObject

logger = get_logger(__name__)

# erwin metamodel class IDs (O_Type)
TYPE_NAMES: Dict[str, str] = {
    "1075838978": "Model",
    "1075838979": "Entity",
    "1075838981": "Attribute",
    "1075838983": "Domain",
    "1075838985": "Key_Group",
    "1075838986": "Key_Group_Member",
    "1075839014": "Subject_Area",
    "1075839016": "Relationship",
    "1075839215": "Schema",
    "1075839056": "Naming_Options",
    "1073741828": "Property_Type",
}

# Diagram, display and generation settings: no model content
IGNORED_TYPES = {
    "1073741825", "1075839045", "1075839048", "1075839049", "1075839055",
    "1075839231", "1075839234", "1075839271", "1075839272", "1075839273", "1075839291",
    "1075839316", "1075839334", "1075839335", "1075839454", "1075839455", "1090519042",
    "1090519047", "1090519048", "1090519049", "1090519050", "1090519053",
}

# erwin metamodel property IDs, named as in the XML export
PROP_NAMES: Dict[str, str] = {
    "1073742026": "Built_In_Id",
    "1073742125": "Definition",
    "1073742126": "Name",
    "1073742128": "Long_Id",
    "1075848978": "Type",
    "1075849004": "Key_Group_Type",
    "1075849013": "Relationship_Ref",
    "1075849017": "Attribute_Ref",
    "1075849056": "Physical_Data_Type",
    "1075849062": "Null_Option_Type",
    "1075849136": "Parent_Attribute_Ref",
    "1075849137": "Parent_Relationship_Ref",
    "1075849148": "Comment",
    "1075849159": "Cardinality",
    "1075849165": "Key_Group_Ref",
    "1075849176": "Physical_Name",
    "1075849198": "Max_Length",
    "1075849201": "Logical_Data_Type",
    "1075849452": "Parent_Domain_Ref",
    "1075849662": "Hide_In_Logical",
    "1075849663": "Hide_In_Physical",
    "1075849705": "Parent_To_Child_Verb_Phrase",
    "1075849763": "Parent_Entity_Ref",
    "1075849764": "Child_Entity_Ref",
    "1075850192": "Child_Relationships_Ref",
    "1075850195": "Parent_Relationships_Ref",
    "1075850196": "Key_Group_Members_Order_Ref",
    "1075850197": "Attributes_Order_Ref",
    "1075851284": "Auto_Attached_Objects_Ref",
    "1075851285": "User_Attached_Objects_Ref",
}

# Model: [target server code, major version, minor version]
_TARGET_SERVER = "1075850284"
_LONG_ID = "1073742128"
# Property_Type (UDP definition): default value and owning class ID
_UDP_DEFAULT = "1075859044"
_UDP_OWNER_CLASS = "1075859045"
_REF_KINDS = {"kShortId", "kShortIdVector"}
_VECTOR_KINDS = {"kShortIdVector", "kIntegerVector", "kStringVector", "kLongIdVector"}


def _value(entry: Any) -> tuple:
    """(value, kind) of a property entry ``[value, kind]``."""
    if isinstance(entry, list) and len(entry) >= 2:
        return entry[0], entry[1]
    return entry, None


def _items(value: Any, kind: Optional[str]) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    text = str(value)
    if kind in _VECTOR_KINDS and kind != "kStringVector":
        return [v.strip() for v in text.split(",") if v.strip()]
    return [text]


def read_erwin_json(source: Union[str, IO[bytes]]) -> RawModel:
    """Read an erwin JSON export into raw objects.

    ``source`` is a path or a binary file object.
    """
    try:
        if isinstance(source, str):
            with open(source, "rb") as f:
                data = json.load(f)
        else:
            data = json.load(source)
    except (ValueError, UnicodeDecodeError) as e:
        raise ErwinParseError(f"Invalid JSON: {e}") from e
    except RecursionError as e:
        raise ErwinParseError("Invalid JSON: nested too deeply.") from e
    except MemoryError as e:
        raise ErwinParseError("The JSON export is too large to read; export the model as XML instead.") from e

    if not isinstance(data, list) or not data:
        raise ErwinParseError("Not an erwin JSON export (expected a list of objects).")
    header: Dict[str, Any] = {}
    if isinstance(data[0], dict) and "O_Id" not in data[0]:
        header = data[0]
        data = data[1:]
    records = [o for o in data if isinstance(o, dict) and "O_Id" in o and "O_Type" in o]
    if not records:
        raise ErwinParseError("Not an erwin JSON export (no erwin objects found).")
    # erwin writes objects newest first; ascending short IDs give the document
    # order of the XML export (it decides the order of unlisted attributes).
    records.sort(key=lambda o: int(o["O_Id"]) if str(o["O_Id"]).isdigit() else 0)

    by_short: Dict[str, Dict[str, Any]] = {str(o["O_Id"]): o for o in records}

    def guid(short_id: str) -> Optional[str]:
        o = by_short.get(short_id)
        if not o:
            return None
        value, _ = _value((o.get("Properties") or {}).get(_LONG_ID))
        return str(value) if value else None

    # UDP definitions: name, owning class and default value (stated only on
    # objects that differ from the default, as in the XML export).
    udp_names: Dict[str, str] = {}
    udp_defaults: Dict[str, Dict[str, str]] = {}
    for o in records:
        if str(o["O_Type"]) != "1073741828" or not o.get("Name"):
            continue
        udp_names[str(o["O_Id"])] = str(o["Name"])
        p = o.get("Properties") or {}
        default, _ = _value(p.get(_UDP_DEFAULT))
        owner, _ = _value(p.get(_UDP_OWNER_CLASS))
        if default not in (None, "") and owner:
            udp_defaults.setdefault(str(owner), {})[f"UDP:{o['Name']}"] = str(default)

    objects: List[RawObject] = []
    skipped: Dict[str, int] = {}
    for o in records:
        type_name = TYPE_NAMES.get(str(o["O_Type"]))
        if not type_name:
            if str(o["O_Type"]) not in IGNORED_TYPES:
                skipped[str(o["O_Type"])] = skipped.get(str(o["O_Type"]), 0) + 1
            continue
        obj_id = guid(str(o["O_Id"]))
        if not obj_id:
            continue
        props: Dict[str, List[str]] = {}
        for prop_id, entry in (o.get("Properties") or {}).items():
            value, kind = _value(entry)
            if prop_id == _TARGET_SERVER and type_name == "Model":
                parts = _items(value, "kIntegerVector")
                if parts:
                    props["Target_Server"] = [parts[0]]
                if len(parts) > 1:
                    props["Target_Server_Version"] = [parts[1]]
                continue
            if prop_id in udp_names:
                key = f"UDP:{udp_names[prop_id]}"
            else:
                key = PROP_NAMES.get(prop_id)
            if not key:
                continue
            items = _items(value, kind)
            if kind in _REF_KINDS:
                items = [g for g in (guid(i) for i in items) if g]
            props[key] = items
        for key, default in udp_defaults.get(str(o["O_Type"]), {}).items():
            props.setdefault(key, [default])
        parent_id = guid(str(o.get("Parent_Id"))) if o.get("Parent_Id") is not None else None
        objects.append(RawObject(
            id=obj_id, type=type_name, name=o.get("Name") or None, parent_id=parent_id, props=props,
        ))

    if not any(o.type == "Model" for o in objects):
        raise ErwinParseError("No model object found; is this an erwin model export?")
    root = {"Format": "erwin_JSON"}
    if header.get("Version"):
        root["FormatVersion"] = str(header["Version"])
    warnings: List[str] = []
    if skipped:
        logger.info("erwin JSON: skipped unrecognised object types %s", skipped)
        warnings.append(
            f"{sum(skipped.values())} object(s) of {len(skipped)} type(s) Ontos cannot read from erwin JSON "
            "yet were skipped (views, subtypes, validation rules or schemas, for example). "
            "Export the model as XML to import them."
        )
    return RawModel(root_attributes=root, objects=objects, warnings=warnings)
