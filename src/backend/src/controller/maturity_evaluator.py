"""Maturity evaluation engine.

Evaluates an entity against admin-configured maturity levels.
Levels are cumulative: evaluation stops at the first level where a required gate fails.
"""
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.compliance_dsl import (
    UNKNOWN,
    ASTNode,
    BinaryOp,
    CaseExpression,
    Evaluator,
    FunctionCall,
    PropertyAccess,
    TokenType,
    UnaryOp,
    parse_assert_expression,
)
from src.common.logging import get_logger
from src.common.run_identity import RunIdentity
from src.common.uc_table_enrichment import (
    COLUMN_TAG_FUNCTIONS,
    COLUMN_TAGS,
    LINEAGE,
    REASON_DISABLED,
    REASON_NO_WAREHOUSE,
    REASON_QUERY_FAILED,
    TAGS,
    UNAVAILABLE_KEY,
    CatalogRows,
    WarehouseSqlRunner,
    fields_read,
    mark_unavailable,
    unavailable_fields_read,
)
from src.controller.entity_dict_builder import (
    SNAPSHOT_UC_TABLE_KEY,
    UC_TABLE_FIELDS,
    UC_TABLE_READ,
    UC_TABLE_UNAUTHENTICATED,
    build_asset_dict,
    build_data_product_dict,
    build_data_contract_dict,
    build_authority_relation_dict,
)
from src.models.tags import TAG_NAMESPACE_SEPARATOR
from src.models.maturity import (
    MaturityReport,
    MaturityNotice,
    LevelResult,
    GateResult,
)
from src.repositories.maturity_repository import maturity_repo

logger = get_logger(__name__)

_ENTITY_DICT_BUILDERS = {
    "DataProduct": build_data_product_dict,
    "DataContract": build_data_contract_dict,
    "AuthorityRelation": build_authority_relation_dict,
}

# Codes for a UC-backed asset whose table couldn't be read (by ``uc_table_status``)
_UC_STATUS_CODES = {
    "client_unavailable": "maturity_uc_table_client_unavailable",
    "unreadable": "maturity_uc_table_unreadable",
    # A refused token reads to the user as an unreadable table
    UC_TABLE_UNAUTHENTICATED: "maturity_uc_table_unreadable",
    "read_failed": "maturity_uc_table_read_failed",
}
_UC_STATUS_MESSAGES = {
    "client_unavailable": "Unity Catalog can't be reached, so the fields of table {tableName} "
                          "are missing.",
    "unreadable": "Table {tableName} can't be read from Unity Catalog, so its fields are missing.",
    UC_TABLE_UNAUTHENTICATED: "Table {tableName} can't be read from Unity Catalog, so its "
                              "fields are missing.",
    "read_failed": "Table {tableName} could not be read from Unity Catalog, so its fields "
                   "are missing.",
}
GATE_ERROR_CODE = "maturity_gate_error"
_UC_FIELD_IN_RULE = re.compile(
    r"\.(" + "|".join(sorted(UC_TABLE_FIELDS, key=len, reverse=True)) + r")\b"
)

# Field groups of a UC table that come from the system tables (``uc_table_enrichment``);
# key columns stay on the table listing's ``tables.get`` and are not read here
UC_DATA_GROUPS = frozenset((TAGS, COLUMN_TAGS, LINEAGE))
# The entity fields of those groups, and the group each is read with
_UC_DATA_FIELD_GROUP = {
    'tags': TAGS,
    # Counted on the merged tags (``_merge_uc_view``), so they need the table's tags too
    'tag_count': TAGS,
    'has_tags': TAGS,
    'column_tags': COLUMN_TAGS,
    'upstream_count': LINEAGE,
    'downstream_count': LINEAGE,
}
UC_DATA_FIELDS = frozenset(_UC_DATA_FIELD_GROUP)
# The fields derived from ``tags``: set with it, and missing when it is
_TAG_COUNT_FIELDS = frozenset(('tag_count', 'has_tags'))
# The tag fields an asset has of its own (they read its own tags when the table's aren't)
_TAG_FIELDS = _TAG_COUNT_FIELDS | {'tags'}
# Not-evaluated codes of a gate on those fields, by why they are missing (the UI translates them)
UC_DATA_CODES = {
    REASON_DISABLED: 'maturity_uc_data_disabled',
    REASON_NO_WAREHOUSE: 'maturity_uc_data_no_warehouse',
}
UC_DATA_UNAVAILABLE_CODE = 'maturity_uc_data_unavailable'
_SETTLED_READ_REASONS = frozenset((REASON_DISABLED, REASON_NO_WAREHOUSE))
# Codes of a configuration state (the setting is off, no warehouse is configured): they stay
# until an admin changes it, so a gate with one is a certain "not met", not an uncertain read
UC_DATA_SETTLED_CODES = frozenset((UC_DATA_CODES[REASON_DISABLED],
                                   UC_DATA_CODES[REASON_NO_WAREHOUSE]))
_UC_DATA_MESSAGES = {
    'maturity_uc_data_disabled': "Tags, column tags and lineage of table {tableName} aren't "
                                 "read for maturity gates on this deployment, so the gate isn't "
                                 "met.",
    'maturity_uc_data_no_warehouse': "No SQL warehouse is configured, so the tags and lineage of "
                                     "table {tableName} can't be read for the gate.",
    'maturity_uc_data_unavailable': "The tags and lineage of table {tableName} could not be read "
                                    "from Unity Catalog, so the gate isn't evaluated.",
}


class MaturityUcAuthenticationError(CodedValueError):
    """Unity Catalog refused the token the evaluation reads with (expired or revoked)."""

    code = "maturity_uc_authentication_failed"

    def __init__(self, table_name: Optional[str]):
        super().__init__(
            "Unity Catalog refused the token while reading table {tableName}.".format(
                tableName=table_name),
            tableName=table_name,
        )


def _default_workspace_client():
    from src.common.workspace_client import get_workspace_client
    return get_workspace_client()


def uc_data_config() -> Tuple[bool, str]:
    """Whether asset gates read the UC tags and lineage (``MATURITY_UC_DATA_ENABLED``), and
    the SQL warehouse they are read through ('' when none is configured)."""
    from src.common.config import get_settings
    try:
        settings = get_settings()
    except Exception:
        logger.warning("Settings unavailable; asset gates don't read Unity Catalog tags or lineage")
        return False, ""
    return bool(settings.MATURITY_UC_DATA_ENABLED), (settings.DATABRICKS_WAREHOUSE_ID or "").strip()


def uc_data_groups(levels: Iterable[Any]) -> Set[str]:
    """The UC data groups (tags, column tags, lineage) that the gates of ``levels`` read.

    Only these are loaded: a level set that reads none reads no system table.
    """
    groups: Set[str] = set()
    for level in levels:
        for gate in level.gates or []:
            if gate.compliance_policy is not None:
                groups |= {_UC_DATA_FIELD_GROUP[f]
                           for f in _assert_fields(gate.compliance_policy.rule) & UC_DATA_FIELDS}
    return groups & UC_DATA_GROUPS


def _assert_ast(rule: Optional[str]) -> Optional[ASTNode]:
    """The rule's ASSERT, parsed as the gate itself is evaluated (None when it doesn't parse)."""
    try:
        return parse_assert_expression(rule or "")
    except Exception:
        return None


def _assert_fields(rule: Optional[str]) -> Set[str]:
    """The entity fields the rule's ASSERT reads (none when the rule doesn't parse)."""
    return fields_read(_assert_ast(rule))


def _uc_data_notice(reason: str, table_name: Optional[str]) -> MaturityNotice:
    """Why a gate's UC data are missing: a coded notice naming the table."""
    code = UC_DATA_CODES.get(reason, UC_DATA_UNAVAILABLE_CODE)
    return MaturityNotice(
        code=code,
        message=_UC_DATA_MESSAGES[code].format(tableName=table_name),
        params={"tableName": table_name},
    )


def _gate_notice(
    rule: Optional[str], entity: Dict[str, Any], uc_notice: Optional[MaturityNotice],
    uc_data_on: bool, tags_notice: Optional[MaturityNotice] = None,
) -> Tuple[Optional[MaturityNotice], Set[str]]:
    """Why a gate may lack UC fields, and the fields whose value is open.

    The table's own fields (and, when the UC data setting is on, its tags and
    lineage) depend on the table being readable: when it isn't, ``uc_notice`` says so
    and they are all open. Otherwise a UC data field that wasn't loaded gives its
    reason: open after a failed read, which the next one may give; read as null (no
    open field) for a configuration state (``UC_DATA_SETTLED_CODES``).

    ``tags_notice`` is the one ``_add_uc_data`` returned when a configuration state kept the
    table's tags unread: they leave the asset's fields unmarked (its own tags are the tags),
    and a gate on them that isn't met gets the notice's code, as a column tag gate does.

    The notice is returned whenever the rule reads such a field; ``evaluate`` keeps it
    only where it explains the result (``_gate_outcome``).
    """
    fields = _assert_fields(rule)
    table_fields = UC_DATA_FIELDS if uc_data_on else UC_DATA_FIELDS - _TAG_FIELDS
    if uc_notice is not None and (_UC_FIELD_IN_RULE.search(rule or "") or fields & table_fields):
        return uc_notice, set(UC_TABLE_FIELDS) | table_fields
    # A field derived from the tags is missing when they are (marked under ``tags``)
    unavailable = unavailable_fields_read(entity, sorted(UC_DATA_FIELDS))
    if tags_notice is not None and "tags" not in unavailable:
        reason = next(r for r, code in UC_DATA_CODES.items() if code == tags_notice.code)
        unavailable["tags"] = {"reason": reason}
    if "tags" in unavailable:
        unavailable.update({f: unavailable["tags"] for f in _TAG_COUNT_FIELDS})
    missing = {f: unavailable[f] for f in fields & UC_DATA_FIELDS if f in unavailable}
    if not missing:
        return None, set()
    open_fields = {f for f, m in missing.items() if m["reason"] not in _SETTLED_READ_REASONS}
    first = sorted(open_fields or missing)[0]
    return _uc_data_notice(missing[first]["reason"], entity.get("uc_table_name")), open_fields


def _gate_outcome(
    rule: Optional[str], entity: Dict[str, Any], passed: bool, errored: bool,
    notice: Optional[MaturityNotice], open_fields: Set[str],
) -> Tuple[bool, bool, Optional[MaturityNotice], bool]:
    """``(passed, errored, notice, certain)`` of a gate evaluated with its missing UC
    fields read as null (``passed``, ``errored``).

    A configuration state keeps the fields null until an admin changes it: the result
    stands, and the notice only says why a gate isn't met. A failed read leaves fields
    open: the result stands when no value of them could change it, else the gate is
    not evaluated (uncertain) and keeps the notice.
    """
    if notice is None:
        return passed, errored, None, True
    if not open_fields:
        if passed:
            return True, False, None, True
        return False, False, notice, True
    if _open_verdict(rule, entity, open_fields) is passed:
        return passed, errored, None, True
    return False, False, notice, False


class _OpenFieldsEvaluator(Evaluator):
    """Evaluates an ASSERT whose ``open_fields`` could hold any value: what reads them
    is UNKNOWN, combined with Kleene logic (``UNKNOWN OR TRUE`` is TRUE); the other
    fields keep the general DSL semantics.

    An open ``tags`` is the asset's own tags plus the table's unread ones: ``HAS_TAG``
    of an own tag is TRUE, any other tag read is UNKNOWN (the table's value wins).
    """

    def __init__(self, obj: Dict[str, Any], open_fields: Set[str]):
        super().__init__(obj)
        self.open_fields = open_fields

    def evaluate(self, node: ASTNode) -> Any:
        if isinstance(node, PropertyAccess) and node.property in self.open_fields:
            return UNKNOWN
        return super().evaluate(node)

    def evaluate_function(self, node: FunctionCall) -> Any:
        args = [self.evaluate(a) for a in node.args]
        if any(a is UNKNOWN for a in args):
            return UNKNOWN
        if "tags" in self.open_fields and node.name == "HAS_TAG":
            return True if args and args[0] in (self.obj.get("tags") or {}) else UNKNOWN
        if "tags" in self.open_fields and node.name == "TAG":
            return UNKNOWN
        if "column_tags" in self.open_fields and node.name in COLUMN_TAG_FUNCTIONS:
            return UNKNOWN
        return super().evaluate_function(node)

    def evaluate_unary_op(self, node: UnaryOp) -> Any:
        if node.op == TokenType.NOT and self.evaluate(node.operand) is UNKNOWN:
            return UNKNOWN
        return super().evaluate_unary_op(node)

    def evaluate_binary_op(self, node: BinaryOp) -> Any:
        if node.op in (TokenType.AND, TokenType.OR):
            return self._kleene(node.op, node)
        left, right = self.evaluate(node.left), self.evaluate(node.right)
        if left is UNKNOWN or right is UNKNOWN or (
                isinstance(right, list) and any(v is UNKNOWN for v in right)):
            return UNKNOWN
        return super().evaluate_binary_op(node)

    def evaluate_case(self, node: CaseExpression) -> Any:
        subject = self.evaluate(node.subject) if node.subject else None
        if subject is UNKNOWN:
            return UNKNOWN
        for condition, result in node.when_clauses:
            value = self.evaluate(condition)
            if value is UNKNOWN:
                return UNKNOWN
            if (subject == value) if node.subject else value:
                return self.evaluate(result)
        return self.evaluate(node.else_clause) if node.else_clause else None


def _open_verdict(rule: Optional[str], entity: Dict[str, Any],
                  open_fields: Set[str]) -> Optional[bool]:
    """The rule's result whatever its ``open_fields`` hold, or None when they could change
    it (or it can't be told: an evaluation error counts as could)."""
    ast = _assert_ast(rule)
    if ast is None:
        return None
    try:
        result = _OpenFieldsEvaluator(entity, open_fields).evaluate(ast)
        return None if result is UNKNOWN else bool(result)
    except Exception:
        return None


def _uc_table_view(entity: Dict[str, Any]) -> Dict[str, Any]:
    """The table entity ``uc_table_enrichment`` reads for an asset's UC table.

    ``columns`` holds copies of the asset's columns: the column tags are set on them,
    and ``_merge_uc_view`` merges them into the asset's own.
    """
    catalog, schema, name = str(entity["uc_table_name"]).split(".")
    return {
        "catalog": catalog,
        "schema": schema,
        "name": name,
        "full_name": entity["uc_table_name"],
        "columns": [dict(c) for c in entity.get("columns") or []],
    }


def _merge_uc_view(entity: Dict[str, Any], view: Dict[str, Any], groups: Set[str]) -> None:
    """Copy the fields of ``groups`` from the table view to the asset entity.

    The asset keeps its own assigned tags: ``tags`` is the union, the table's tags
    winning on a name both have, and ``tag_count`` / ``has_tags`` count its distinct tags. A
    group that couldn't be read is marked unavailable, except the table's tags when a
    configuration state keeps them unread (no warehouse): the asset's own tags are then
    the tags, and ``_add_uc_data`` says so.
    """
    unavailable = view.get(UNAVAILABLE_KEY) or {}
    for field, group in _UC_DATA_FIELD_GROUP.items():
        if group not in groups or field in _TAG_COUNT_FIELDS:
            # The tag counts are set with the tags
            continue
        if field in unavailable:
            if field == "tags" and unavailable[field]["reason"] in _SETTLED_READ_REASONS:
                continue
            entity.setdefault(UNAVAILABLE_KEY, {})[field] = unavailable[field]
        elif field == "tags":
            own = entity.get("tags") or {}
            entity["tags"] = {**own, **view["tags"]}
            # The asset's own assignments plus the table's tags it doesn't have
            entity["tag_count"] = (entity.get("tag_count") or 0) + len(
                _tags_not_own(view["tags"], own))
            entity["has_tags"] = entity["tag_count"] > 0
        elif field == "column_tags":
            _merge_column_tags(entity, view)
        else:
            entity[field] = view[field]


def _tags_not_own(table_tags: Dict[str, Any], own: Dict[str, Any]) -> Set[str]:
    """The table's tag names that are none of the asset's own tags.

    ``own`` is keyed as ``tag_values`` keys it: each tag by its fully qualified name, and
    by its name when unambiguous. A table tag matches an own tag by either.
    """
    own_names = set(own) | {
        key.split(TAG_NAMESPACE_SEPARATOR, 1)[1]
        for key in own if TAG_NAMESPACE_SEPARATOR in key
    }
    return {name for name in table_tags if name not in own_names}


def _merge_column_tags(entity: Dict[str, Any], view: Dict[str, Any]) -> None:
    """Add the table's column tags to the asset's columns (the view's copies, in the same
    order), keeping what else each column holds; ``column_tags`` maps each column to them.
    """
    column_tags: Dict[Any, Dict[str, Any]] = {}
    for own, read in zip(entity.get("columns") or [], view.get("columns") or []):
        own["tags"] = {**(own.get("tags") or {}), **(read.get("tags") or {})}
        column_tags[own.get("name")] = own["tags"]
    entity["column_tags"] = column_tags


class MaturityEvaluator:
    """Evaluates maturity for Data Products, Data Contracts and table/view Assets.

    ``workspace_client`` (a client, or a callable returning one) reads the
    Unity Catalog table behind an asset; by default the app's client is used,
    only when an evaluated asset points to a UC table.

    ``run_identity``: whose permissions that table is read with. An evaluation
    a user starts (the asset maturity routes, an asset write) passes theirs, so
    a table they can't read stays unreadable for them; the default, the app's,
    is for runs no user started.
    """

    def __init__(self, workspace_client: Any = None, *,
                 run_identity: Optional[RunIdentity] = None,
                 stop_on_uc_auth_failure: bool = False):
        # A bulk run raises MaturityUcAuthenticationError on a refused token instead of
        # going on with the table as unreadable
        self._stop_on_uc_auth_failure = stop_on_uc_auth_failure
        if run_identity is not None:
            self._get_client = run_identity.workspace_client
        elif workspace_client is None:
            self._get_client: Callable[[], Any] = _default_workspace_client
        elif callable(workspace_client) and not hasattr(workspace_client, "tables"):
            self._get_client = workspace_client
        else:
            self._get_client = lambda: workspace_client

    def _build_entity_dict(self, db: Session, entity_type: str,
                           entity_id: str) -> Optional[Dict[str, Any]]:
        if entity_type == "Asset":
            return build_asset_dict(db, entity_id, get_workspace_client=self._get_client)
        return _ENTITY_DICT_BUILDERS[entity_type](db, entity_id)

    def load_catalog_rows(
        self, catalog: str, schemas: Iterable[str], groups: Iterable[str],
    ) -> CatalogRows:
        """The SQL groups of the tables of one catalog, read through the SQL warehouse.

        A bulk run calls it once per catalog chunk and passes the result to each asset
        (``uc_rows``); an evaluation without one calls it for its own table. With no
        warehouse configured, or no workspace client, every group is unavailable.
        """
        _, warehouse_id = uc_data_config()
        runner = None
        if warehouse_id:
            try:
                ws = self._get_client()
            except Exception:
                logger.warning("Workspace client unavailable for the UC data of catalog %s",
                               catalog, exc_info=True)
                ws = None
            if ws is not None:
                runner = WarehouseSqlRunner(ws, warehouse_id)
        return CatalogRows(
            catalog, schemas, groups, runner,
            unavailable_reason=REASON_NO_WAREHOUSE if not warehouse_id else REASON_QUERY_FAILED,
        )

    def _add_uc_data(
        self, entity: Dict[str, Any], groups: Set[str], uc_rows: Optional[CatalogRows],
    ) -> Optional[MaturityNotice]:
        """Add the tags, column tags and lineage of an asset's UC table (``groups``).

        Only for a table that was read: the fields are about it. With the setting off,
        column tags and lineage are marked unavailable (``disabled``) and the tags stay
        the asset's own. ``uc_rows`` is the catalog's rows from a bulk run; without
        it, or when they don't cover the table or ``groups``, the table's own statements
        are sent. Returns the notice that the table's tags were not read because of a
        configuration state, else None.
        """
        if not groups or entity.get("uc_table_status") != UC_TABLE_READ:
            return None
        uc_data_on, _ = uc_data_config()
        if not uc_data_on:
            for group in (COLUMN_TAGS, LINEAGE):
                if group in groups:
                    mark_unavailable([entity], group, REASON_DISABLED)
            return None
        view = _uc_table_view(entity)
        if uc_rows is None or not uc_rows.covers(view["catalog"], view["schema"], groups):
            # No run rows, or rows that don't hold this table (it moved during the run) or
            # these groups (a gate edited during the run): the table's own are read
            uc_rows = self.load_catalog_rows(view["catalog"], {view["schema"]}, groups)
        uc_rows.apply([view])
        _merge_uc_view(entity, view, groups)
        if TAGS not in groups:
            return None
        missing = (view.get(UNAVAILABLE_KEY) or {}).get("tags")
        if missing and missing["reason"] in _SETTLED_READ_REASONS:
            return _uc_data_notice(missing["reason"], view["full_name"])
        return None

    def evaluate(
        self,
        db: Session,
        *,
        entity_type: str,
        entity_id: str,
        persist: bool = True,
        evaluated_by: Optional[str] = None,
        uc_rows: Optional[CatalogRows] = None,
    ) -> Optional[MaturityReport]:
        """Evaluate maturity for an entity.

        Returns None if the entity is not found. Raises
        ``UnsupportedMaturityAssetTypeError`` for an asset that isn't a table
        or a view, and ``MaturityUcAuthenticationError`` (before storing anything)
        when built with ``stop_on_uc_auth_failure`` and Unity Catalog refuses the token.

        ``uc_rows``: the tags, column tags and lineage of the asset's catalog, read once
        by a bulk run for all its assets; None reads the asset's own (at most one
        statement per group).
        """
        if entity_type not in _ENTITY_DICT_BUILDERS and entity_type != "Asset":
            logger.warning("No entity dict builder for type: %s", entity_type)
            return None

        entity_dict = self._build_entity_dict(db, entity_type, entity_id)
        if entity_dict is None:
            return None
        if (self._stop_on_uc_auth_failure
                and entity_dict.get("uc_table_status") == UC_TABLE_UNAUTHENTICATED):
            raise MaturityUcAuthenticationError(entity_dict.get("uc_table_name"))

        entity_name = entity_dict.get("name")
        uc_notice = _uc_notice(entity_dict)

        # Load levels applicable to this entity type
        levels = maturity_repo.get_all_ordered(db, entity_type=entity_type)
        if not levels:
            return MaturityReport(
                entity_type=entity_type,
                entity_id=entity_id,
                entity_name=entity_name,
                evaluated_at=datetime.now(timezone.utc),
                evaluated_by=evaluated_by,
                notices=[uc_notice] if uc_notice else [],
            )

        uc_data_on = entity_type == "Asset" and uc_data_config()[0]
        tags_notice = None
        if entity_type == "Asset":
            tags_notice = self._add_uc_data(entity_dict, uc_data_groups(levels), uc_rows)

        if persist and entity_type == "Asset":
            # Two evaluations of one asset (two quick edits) run one after the other:
            # the second reads the snapshot the first stored, so it can't fire the same
            # change. Taken after the dict and its UC data are read, so the lock spans
            # neither the table read nor the warehouse statements.
            _lock_asset_row(db, entity_id)

        level_results = []
        achieved_order = None
        achieved_name = None
        total_gates_passed = 0
        total_gates = 0
        # Why the gates that couldn't be evaluated on UC fields couldn't be (a table or a
        # UC data notice), in the order they ran; the report shows each once
        entity_notices: List[MaturityNotice] = [uc_notice] if uc_notice else []
        if tags_notice is not None:
            entity_notices.append(tags_notice)
        # A required gate on UC table fields ran while the table couldn't be read
        uc_gate_ran = False
        uncertain_notice: Optional[MaturityNotice] = None
        # Levels whose result doesn't depend on UC fields, from the first level up
        prefix_len = 0
        prefix_order = None
        prefix_name = None
        prefix_open = True
        # The first level that isn't certain failed on a gate that doesn't need UC fields
        blocker_certain = False

        for level in levels:
            gates = level.gates or []
            gate_results = []
            all_required_pass = True
            level_certain_failure = False
            level_uses_uc = False

            for gate in gates:
                total_gates += 1
                policy = gate.compliance_policy
                if not policy:
                    gate_results.append(GateResult(
                        gate_id=str(gate.id),
                        policy_id=gate.compliance_policy_id,
                        policy_name="(missing policy)",
                        required=gate.required,
                        passed=False,
                        message="Compliance policy not found",
                    ))
                    if gate.required:
                        all_required_pass = False
                        level_certain_failure = True
                    continue

                passed, message, errored = self._evaluate_gate(
                    policy.rule, entity_dict, policy_name=policy.name,
                )
                notice, open_fields = _gate_notice(
                    policy.rule, entity_dict, uc_notice, uc_data_on, tags_notice)
                # Evaluated with the missing fields as null. A settled state makes that a
                # certain result; a failed read is uncertain (not evaluated, keeping the
                # stored level, as an unreadable table does) where the fields could change it
                passed, errored, notice, certain = _gate_outcome(
                    policy.rule, entity_dict, passed, errored, notice, open_fields)
                uses_uc_fields = not certain
                if uses_uc_fields and all(n.code != notice.code for n in entity_notices):
                    entity_notices.append(notice)
                if uses_uc_fields and gate.required:
                    uncertain_notice = uncertain_notice or notice
                uc_gate_ran = uc_gate_ran or (uses_uc_fields and gate.required)
                level_uses_uc = level_uses_uc or (uses_uc_fields and gate.required)
                if passed:
                    total_gates_passed += 1
                elif gate.required:
                    all_required_pass = False
                    level_certain_failure = level_certain_failure or not uses_uc_fields

                # A gate on UC fields the table couldn't provide says so with a
                # code, instead of a plain "value is null".
                if notice is None and errored:
                    # The error itself stays in the server log
                    notice = MaturityNotice(
                        code=GATE_ERROR_CODE,
                        message=f"Gate {policy.name} could not be evaluated.",
                        params={"gateName": policy.name},
                    )
                gate_results.append(GateResult(
                    gate_id=str(gate.id),
                    policy_id=gate.compliance_policy_id,
                    policy_name=policy.name,
                    required=gate.required,
                    passed=passed,
                    message=(notice.message if notice else message) if not passed else None,
                    message_code=notice.code if notice else None,
                    message_params=notice.params if notice else None,
                    evaluated=not uses_uc_fields,
                    failure_message=(policy.failure_message or None) if not passed else None,
                ))

            level_results.append(LevelResult(
                level_order=level.level_order,
                level_name=level.name,
                level_icon=level.icon,
                level_color=level.color,
                achieved=all_required_pass,
                gates=gate_results,
            ))

            if prefix_open:
                if all_required_pass and not level_uses_uc:
                    prefix_len += 1
                    prefix_order = level.level_order
                    prefix_name = level.name
                else:
                    prefix_open = False
                    blocker_certain = (not all_required_pass) and level_certain_failure

            if all_required_pass:
                achieved_order = level.level_order
                achieved_name = level.name
            else:
                # Cumulative: stop evaluating higher levels
                break

        now = datetime.now(timezone.utc)
        report = MaturityReport(
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            achieved_level_order=achieved_order,
            achieved_level_name=achieved_name,
            total_levels=len(levels),
            gates_passed=total_gates_passed,
            gates_total=total_gates,
            levels=level_results,
            evaluated_at=now,
            evaluated_by=evaluated_by,
            notices=list(entity_notices),
        )

        if uc_gate_ran:
            # The levels up to the first uncertain one don't depend on UC fields, and the
            # first other level adds to them when it certainly fails. The report holds only
            # those certain levels: what this reader's own data proves. A level stored from
            # someone else's UC read never reaches a reader who can't read the table.
            certain_levels = prefix_len + (1 if blocker_certain else 0)
            report.levels = report.levels[:certain_levels]
            report.gates_total = sum(len(lr.gates) for lr in report.levels)
            report.gates_passed = sum(1 for lr in report.levels for gr in lr.gates if gr.passed)
            report.achieved_level_order = prefix_order
            report.achieved_level_name = prefix_name
            report.notices = list(entity_notices)
            if not blocker_certain:
                # The table could take the asset higher
                report.notices.append(_partial_notice(uncertain_notice))
            achieved_order = prefix_order
            achieved_name = prefix_name
            if not persist:
                return report
            # Stored only when certain: the rest of the ladder can't be reached, or the
            # certain levels rise above the stored level. Anything else would be a drop or
            # a rise that the unreadable table could change, so the stored level stays.
            previous = maturity_repo.get_latest_snapshot(
                db, entity_type=entity_type, entity_id=entity_id
            )
            prev_order = previous.achieved_level_order if previous else None
            certain_rise = prefix_order is not None and (
                prev_order is None or prefix_order > prev_order
            )
            if not (blocker_certain or certain_rise):
                logger.warning(
                    "Maturity of %s %s not updated: its UC data could not be read (%s)",
                    entity_type, entity_id, uncertain_notice.code,
                )
                return report

        if persist:
            # Detect level change for trigger / change log
            prev_snapshot = maturity_repo.get_latest_snapshot(
                db, entity_type=entity_type, entity_id=entity_id
            )
            prev_level = prev_snapshot.achieved_level_order if prev_snapshot else None

            self._persist(db, report, uc_table_name=entity_dict.get("uc_table_name"))
            report.stored = True

            if achieved_order != prev_level:
                self._log_change(
                    db,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    from_level=prev_level,
                    to_level=achieved_order,
                    entity_name=entity_name,
                    evaluated_by=evaluated_by,
                    asset_type=entity_dict.get("asset_type"),
                    entity_data=_trigger_data(entity_type, entity_dict),
                )

        return report

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    def _evaluate_gate(rule: str, entity_dict: dict, *,
                       policy_name: Optional[str] = None) -> tuple[bool, Optional[str], bool]:
        """Evaluate a compliance DSL rule against an entity dict.

        Returns ``(passed, message, errored)``. A rule that can't be parsed or
        evaluated fails with ``errored=True`` and no message: the error is logged
        here, and the gate result gets ``maturity_gate_error``.
        """
        from src.common.compliance_dsl import evaluate_rule_on_object
        try:
            passed, message = evaluate_rule_on_object(rule or "", entity_dict)
        except Exception:
            logger.error("Maturity gate %r could not be evaluated", policy_name, exc_info=True)
            return False, None, True
        if passed or (message or "").startswith("Assertion failed:"):
            return passed, message, False
        # A parse/evaluation error or a rule without ASSERT: keep its text out of results
        logger.error("Maturity gate %r could not be evaluated: %s", policy_name, message)
        return False, None, True

    @staticmethod
    def _persist(db: Session, report: MaturityReport, *,
                 uc_table_name: Optional[str] = None) -> None:
        """Persist a snapshot and update the cached maturity level on the entity.

        An asset's gate results also record the UC table they were evaluated
        against (``uc_table_name``, null for none): the history shows a snapshot
        only to readers of that table, even after the asset points elsewhere.
        """
        table_marker = (
            {SNAPSHOT_UC_TABLE_KEY: uc_table_name} if report.entity_type == "Asset" else {}
        )
        gate_results_data = []
        for lr in report.levels:
            for gr in lr.gates:
                gate_results_data.append({
                    "level_order": lr.level_order,
                    "level_name": lr.level_name,
                    "gate_id": gr.gate_id,
                    "policy_id": gr.policy_id,
                    "policy_name": gr.policy_name,
                    "required": gr.required,
                    "passed": gr.passed,
                    "message": gr.message,
                    **({"message_code": gr.message_code,
                        "message_params": gr.message_params} if gr.message_code else {}),
                    **({} if gr.evaluated else {"evaluated": False}),
                    **table_marker,
                })

        maturity_repo.create_snapshot(
            db,
            entity_type=report.entity_type,
            entity_id=report.entity_id,
            achieved_level_order=report.achieved_level_order,
            achieved_level_name=report.achieved_level_name,
            total_levels=report.total_levels,
            gates_passed=report.gates_passed,
            gates_total=report.gates_total,
            gate_results_json=json.dumps(gate_results_data),
            evaluated_by=report.evaluated_by,
        )

        # Update cached maturity on entity table
        _update_entity_cache(
            db,
            entity_type=report.entity_type,
            entity_id=report.entity_id,
            level_order=report.achieved_level_order,
        )

        db.commit()


    @staticmethod
    def _log_change(
        db: Session,
        *,
        entity_type: str,
        entity_id: str,
        from_level: Optional[int],
        to_level: Optional[int],
        entity_name: Optional[str] = None,
        evaluated_by: Optional[str] = None,
        asset_type: Optional[str] = None,
        entity_data: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Log maturity change to change log and fire workflow trigger."""
        try:
            from src.controller.change_log_manager import ChangeLogManager
            cl = ChangeLogManager()
            cl.log_change_with_details(
                db,
                entity_type=entity_type,
                entity_id=entity_id,
                action="MATURITY_CHANGED",
                username=evaluated_by or "system",
                details=_change_log_details(entity_type, from_level, to_level),
            )
        except Exception as e:
            logger.warning(f"Failed to log maturity change: {e}")

        try:
            from src.common.workflow_triggers import TriggerRegistry
            from src.models.process_workflows import EntityType
            et_map = {
                "DataProduct": EntityType.DATA_PRODUCT,
                "DataContract": EntityType.DATA_CONTRACT,
                "AuthorityRelation": EntityType.AUTHORITY_RELATION,
                # Assets fire as the workflow entity type of their asset type
                "Asset:Table": EntityType.TABLE,
                "Asset:View": EntityType.VIEW,
                "Asset:Metric View": EntityType.METRIC_VIEW,
            }
            key = f"Asset:{asset_type}" if entity_type == "Asset" else entity_type
            et_enum = et_map.get(key)
            # Table/view events carry the UC full name as entity id (as the
            # self-service ones do); the asset id stays in the payload.
            trigger_id = (entity_data or {}).get("uc_table_name") or entity_id
            if et_enum:
                registry = TriggerRegistry(db)
                registry.on_maturity_change(
                    entity_type=et_enum,
                    entity_id=trigger_id,
                    entity_name=entity_name,
                    entity_data=entity_data,
                    from_level=from_level,
                    to_level=to_level,
                    user_email=evaluated_by,
                )
        except Exception as e:
            logger.warning(f"Failed to fire maturity trigger: {e}")


def _lock_asset_row(db: Session, asset_id: str) -> None:
    """Hold the asset's row lock until the evaluation commits (no-op if not a UUID)."""
    from src.db_models.assets import AssetDb
    try:
        asset_uuid = uuid.UUID(str(asset_id))
    except ValueError:
        return
    db.query(AssetDb.id).filter(AssetDb.id == asset_uuid).with_for_update().first()


def _change_log_details(entity_type: str, from_level: Optional[int],
                        to_level: Optional[int]) -> Optional[Dict[str, Any]]:
    """The levels a ``MATURITY_CHANGED`` row records, or None for an asset.

    An asset's levels can come from the evaluator's own Unity Catalog read, and the
    entity timeline shows change rows to every reader of the asset. So an asset's row
    only says that the level changed; the levels stay in the history, which is shown
    only to readers of the table.
    """
    if entity_type == "Asset":
        return None
    return {"from_maturity_level": from_level, "to_maturity_level": to_level}


def _update_entity_cache(db: Session, *, entity_type: str, entity_id: str,
                          level_order: Optional[int]) -> None:
    """Update the cached maturity_level_order on the entity table."""
    now = datetime.now(timezone.utc)
    if entity_type == "DataProduct":
        from src.db_models.data_products import DataProductDb
        db.query(DataProductDb).filter(DataProductDb.id == entity_id).update(
            {"maturity_level_order": level_order, "maturity_evaluated_at": now},
            synchronize_session=False,
        )
    elif entity_type == "DataContract":
        from src.db_models.data_contracts import DataContractDb
        db.query(DataContractDb).filter(DataContractDb.id == entity_id).update(
            {"maturity_level_order": level_order, "maturity_evaluated_at": now},
            synchronize_session=False,
        )
    elif entity_type == "AuthorityRelation":
        from src.db_models.authority_resolution import AuthorityRelationDb
        db.query(AuthorityRelationDb).filter(AuthorityRelationDb.id == entity_id).update(
            {"maturity_level_order": level_order, "maturity_evaluated_at": now},
            synchronize_session=False,
        )


def _uc_notice(entity_dict: Dict[str, Any]) -> Optional[MaturityNotice]:
    """Why the UC table fields of an asset are absent, or None when they aren't."""
    status = entity_dict.get("uc_table_status")
    code = _UC_STATUS_CODES.get(status)
    if not code:
        return None
    table_name = entity_dict.get("uc_table_name")
    return MaturityNotice(
        code=code,
        message=_UC_STATUS_MESSAGES[status].format(tableName=table_name),
        params={"tableName": table_name},
    )


PARTIAL_LEVEL_CODE = "maturity_level_partial"


def _partial_notice(uc_notice: MaturityNotice) -> MaturityNotice:
    """The report counts only the gates that don't need the unreadable table."""
    table_name = uc_notice.params.get("tableName")
    return MaturityNotice(
        code=PARTIAL_LEVEL_CODE,
        message=f"The level counts only the gates that don't need table {table_name}; "
                "the asset may reach a higher level.",
        params={"tableName": table_name},
    )


def _trigger_data(entity_type: str, entity_dict: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What a maturity workflow gets about an asset (the event id is its UC name)."""
    if entity_type != "Asset":
        return None
    return {
        "asset_id": entity_dict.get("id"),
        "asset_type": entity_dict.get("asset_type"),
        "location": entity_dict.get("location"),
        "uc_table_name": entity_dict.get("uc_table_name"),
    }


def evaluate_asset_maturity_on_change(
    asset_id: str,
    *,
    evaluated_by: Optional[str] = None,
    workspace_client: Any = None,
    run_identity: Optional[RunIdentity] = None,
) -> Optional[MaturityReport]:
    """Re-evaluate an asset after it changed (run as a background task).

    ``run_identity``: the identity of the user whose write triggered it.

    Opens its own session. Does nothing for asset types other than tables and
    views, or when no ``Asset`` maturity level exists, so most asset changes
    cost one query and no Unity Catalog call. Never raises: a failed
    evaluation must not fail the change that triggered it.
    """
    from src.common.database import get_db_session
    from src.controller.entity_dict_builder import MATURITY_ASSET_TYPES
    from src.db_models.assets import AssetDb

    try:
        with get_db_session() as db:
            if not maturity_repo.get_all_ordered(db, entity_type="Asset"):
                return None
            asset = db.get(AssetDb, uuid.UUID(str(asset_id)))
            type_name = asset.asset_type.name if asset and asset.asset_type else None
            if type_name not in MATURITY_ASSET_TYPES:
                return None
            return MaturityEvaluator(workspace_client, run_identity=run_identity).evaluate(
                db, entity_type="Asset", entity_id=str(asset_id),
                persist=True, evaluated_by=evaluated_by,
            )
    except Exception:
        logger.warning("Maturity re-evaluation failed for asset %s", asset_id, exc_info=True)
        return None
