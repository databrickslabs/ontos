"""Which MCP tools read, which change data, and which can't be undone (#2190).

Every registered tool is in ``TOOL_CLASSES`` (a unit test fails when a new tool is
missing). A name the table doesn't know counts as ``write``, so a tool added without
a class is gated rather than open.

* ``read``: changes nothing.
* ``write``: creates or changes data, or records something.
* ``destructive``: removes data or a link, and the change can't be undone through the
  tools. With ``MCP_CONFIRM_DESTRUCTIVE`` on, MCP asks for a preview and a
  confirmation token first (``src.tools.confirmation``).

``MCP_ALLOWED_WRITE_TOOLS`` (a comma-separated list of tool names) is the opt-in: when
it is set, only the write and destructive tools it names are listed and callable over
MCP. Unset keeps today's behaviour, every write tool the token's scopes and the
caller's levels allow.
"""

from typing import Any, FrozenSet, Optional

READ = "read"
WRITE = "write"
DESTRUCTIVE = "destructive"

# The refusal of a write tool the server setting doesn't name.
WRITE_TOOL_NOT_ENABLED_CODE = "write_tool_not_enabled"

_DESTRUCTIVE_TOOLS = (
    "delete_data_product",
    "delete_data_contract",
    "delete_domain",
    "delete_team",
    "delete_project",
    "delete_tag",
    "remove_tag_from_entity",
    "remove_semantic_link",
)

_WRITE_TOOLS = (
    "create_draft_data_product",
    "update_data_product",
    "create_draft_data_contract",
    "update_data_contract",
    "create_domain",
    "update_domain",
    "create_team",
    "update_team",
    "create_project",
    "update_project",
    "create_tag",
    "update_tag",
    "assign_tag_to_entity",
    "add_semantic_link",
    # Writes the AR's measurement
    "compute_dna_coefficient",
    # Records a decision row for a caller with the Use level
    "resolve_authority",
)

_READ_TOOLS = (
    "search_data_products", "get_data_product", "get_data_products", "list_data_products",
    "search_data_contracts", "get_data_contract", "get_data_contracts", "list_data_contracts",
    "check_access", "list_access_policies", "get_access_policy", "get_odrl_profile",
    "preview_access_release", "list_access_grants",
    "search_domains", "get_domain", "search_teams", "get_team", "search_projects",
    "get_project",
    "search_glossary_terms", "list_semantic_links", "find_entities_by_concept",
    "execute_sparql_query", "get_concept_hierarchy", "get_concept_neighbors",
    "global_search", "search_ontos_handbook", "get_app_state",
    "get_table_schema", "execute_analytics_query", "explore_catalog_schema",
    "get_data_product_costs",
    "search_tags", "get_tag", "list_entity_tags",
    "get_current_user", "list_catalogs", "get_catalog_details", "list_schemas",
    "find_authority_for_concept", "get_authority_relation",
)

TOOL_CLASSES = {
    **{name: READ for name in _READ_TOOLS},
    **{name: WRITE for name in _WRITE_TOOLS},
    **{name: DESTRUCTIVE for name in _DESTRUCTIVE_TOOLS},
}


def tool_class(name: str) -> str:
    """``read``, ``write`` or ``destructive``; a tool the table doesn't know is ``write``."""
    return TOOL_CLASSES.get(name, WRITE)


def is_mutating(name: str) -> bool:
    return tool_class(name) != READ


def is_destructive(name: str) -> bool:
    return tool_class(name) == DESTRUCTIVE


def allowed_write_tools(settings: Any) -> Optional[FrozenSet[str]]:
    """The names ``MCP_ALLOWED_WRITE_TOOLS`` lists; ``None`` when it is unset (every
    write tool stays available, as before). Set but empty means no write tool at all.

    Anything but a string (an unset or mocked setting) counts as unset.
    """
    raw = getattr(settings, "MCP_ALLOWED_WRITE_TOOLS", None)
    if not isinstance(raw, str):
        return None
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def write_tool_enabled(settings: Any, name: str) -> bool:
    """Whether MCP offers and runs ``name``: always for a read tool, and for a write or
    destructive tool unless the allowlist is set and doesn't name it."""
    if not is_mutating(name):
        return True
    allowed = allowed_write_tools(settings)
    return allowed is None or name in allowed


def confirmation_enabled(settings: Any) -> bool:
    """Whether destructive tools take two calls over MCP (``MCP_CONFIRM_DESTRUCTIVE``)."""
    return getattr(settings, "MCP_CONFIRM_DESTRUCTIVE", False) is True


def confirmation_ttl_seconds(settings: Any) -> int:
    """How long a confirmation token stays valid (``MCP_CONFIRMATION_TTL_SECONDS``)."""
    value = getattr(settings, "MCP_CONFIRMATION_TTL_SECONDS", None)
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_CONFIRMATION_TTL_SECONDS
    return min(max(value, MIN_CONFIRMATION_TTL_SECONDS), MAX_CONFIRMATION_TTL_SECONDS)


DEFAULT_CONFIRMATION_TTL_SECONDS = 300
MIN_CONFIRMATION_TTL_SECONDS = 10
MAX_CONFIRMATION_TTL_SECONDS = 3600
