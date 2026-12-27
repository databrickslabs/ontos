"""
Domain Sync models.

Request/response shapes for syncing data domains between Ontos and Unity Catalog
(#761). UC domains nest up to five levels (a root plus four levels of subdomains);
Ontos domains nest arbitrarily via ``parent_id``. These models describe a
preview (dry-run) and the result of applying it, in either direction.

Every reason, warning and error the sync reports is a code plus parameters; the
English text is only a fallback for clients that do not translate the code.
"""

from enum import Enum
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from pydantic import BaseModel, Field


class SyncDirection(str, Enum):
    IMPORT_FROM_UC = "import_from_uc"
    EXPORT_TO_UC = "export_to_uc"


class SyncAction(str, Enum):
    CREATE = "create"      # a new domain would be / was created on the target
    MATCH = "match"        # already exists on the target; linked (uc_domain_id backfilled)
    SKIP = "skip"          # cannot be mapped (e.g. deeper than UC's 5 levels)
    ERROR = "error"        # failed while applying


# Reason codes -> English fallback text (``str.format`` with the params of the reason).
DOMAIN_SYNC_MESSAGES: Dict[str, str] = {
    "too_deep": "Unity Catalog supports up to {max} levels; this domain is at level {level}.",
    "too_deep_summary": "{total} domain(s) deeper than {max} levels were skipped.",
    "general_domain": "The default general domain is managed by Unity Catalog and is left alone.",
    "general_domain_parent": "The general domain cannot have subdomains.",
    "name_has_separator": "A domain name cannot contain '/': it separates the levels of the "
                          "Unity Catalog tag.",
    "parent_skipped": "The parent domain was skipped, so this domain was too.",
    "parent_unavailable": "The parent domain is not available in Unity Catalog; "
                          "cannot create the subdomain.",
    "parent_unreachable": "The domain's parent is not in the Unity Catalog domain list.",
    "parent_loop": "The domain's parent chain in Unity Catalog loops back on itself.",
    "name_in_use": "An Ontos domain named '{name}' already exists and is linked to another "
                   "Unity Catalog domain.",
    "name_matched_other_parent": "Linked by name to the existing Ontos domain '{name}', which "
                                 "has another parent in Ontos; it was not moved.",
    "uc_domain_taken": "The Unity Catalog domain '{tag_key}' is already linked to the Ontos "
                       "domain '{name}'.",
    "rename_not_propagated": "Renames are not propagated: the Unity Catalog domain keeps the "
                             "name '{uc_name}' because its tag key cannot change.",
    "move_not_propagated": "Moves are not propagated: the Unity Catalog domain stays at "
                           "'{tag_key}' because its parent cannot change.",
    "tag_policy_limit_reached": "The account reached its tag policy limit; the tag policy "
                                "'{tag_key}' was not created.",
    "tag_policy_missing": "The tag policy '{tag_key}' does not exist in Unity Catalog.",
    "tag_pattern_rejected": "Unity Catalog rejected the format of the tag key '{tag_key}'. "
                            "Check the domain name for characters a Unity Catalog tag key "
                            "doesn't allow.",
    "tag_key_immutable": "The tag key of a Unity Catalog domain cannot be changed.",
    "uc_domain_failed": "Unity Catalog rejected the domain; see the server log for details.",
    "anchor_not_found": "The anchor domain was not found.",
    "domain_permission_denied": "Access to Unity Catalog domains was denied. The caller needs "
                                "the MANAGE DISCOVER permission (UC domains are account-scoped).",
    "domain_sync_invalid_request": "The domain sync request is not valid.",
    "domain_sync_failed": "Domain sync failed; see the server log for details.",
}


def sync_message(code: str, **params: Any) -> Tuple[str, str, Dict[str, Any]]:
    """Return ``(code, English fallback text, params)`` for a sync reason code."""
    template = DOMAIN_SYNC_MESSAGES.get(code, code)
    try:
        text = template.format(**params)
    except (KeyError, IndexError):
        text = template
    return code, text, dict(params)


class DomainSyncMessage(BaseModel):
    """A warning of a sync run: a code and its params, plus an English fallback text."""
    code: str
    message: str
    params: Dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def of(cls, code: str, **params: Any) -> "DomainSyncMessage":
        c, text, p = sync_message(code, **params)
        return cls(code=c, message=text, params=p)


class DomainSyncNode(BaseModel):
    """One domain in a sync preview/result, annotated with the planned action."""
    name: str = Field(..., description="Domain name")
    level: int = Field(
        ..., description="Target level: 1 = root domain, 2..5 = subdomain, 6+ = too deep")
    action: SyncAction = Field(..., description="What will happen / happened for this node")
    reason: Optional[str] = Field(None, description="English fallback text of the reason")
    reason_code: Optional[str] = Field(
        None, description="Code of why it was skipped, errored or flagged")
    reason_params: Dict[str, Any] = Field(
        default_factory=dict, description="Params of the reason code")
    tag_key: Optional[str] = Field(
        None, description="Full UC tag key of the domain ('Parent/Child' for subdomains)")
    parent_name: Optional[str] = Field(None, description="Name of the parent domain on the target, if any")
    ontos_id: Optional[UUID] = Field(None, description="Matching/created Ontos domain id, if known")
    uc_domain_id: Optional[str] = Field(None, description="Matching/created UC domain id, if known")


class DomainSyncPreview(BaseModel):
    """Dry-run: what a sync would do. Creates nothing."""
    direction: SyncDirection
    nodes: List[DomainSyncNode] = Field(default_factory=list)
    to_create: int = 0
    to_match: int = 0
    to_skip: int = 0
    warnings: List[DomainSyncMessage] = Field(default_factory=list)


class DomainSyncResult(BaseModel):
    """Outcome of applying a sync."""
    direction: SyncDirection
    created: int = 0
    matched: int = 0
    skipped: int = 0
    errors: int = 0
    error_messages: List[str] = Field(
        default_factory=list, description="English fallback texts of the errors")
    nodes: List[DomainSyncNode] = Field(default_factory=list)


class ImportRequest(BaseModel):
    """Import UC domains into Ontos."""
    target_root_id: Optional[UUID] = Field(
        None,
        description="Ontos domain to place imported UC roots under. If omitted, UC "
        "root domains land at the Ontos top level.",
    )


class ExportRequest(BaseModel):
    """Export Ontos domains to UC.

    The anchor's direct children become UC root domains, its grandchildren become UC
    subdomains, and so on down to UC's fifth level; anything deeper is skipped.
    """
    anchor_domain_id: Optional[UUID] = Field(
        None,
        description="Ontos domain whose children map to UC roots. If omitted, Ontos "
        "top-level domains (no parent) map to UC roots.",
    )


def reason_fields(code: str, **params: Any) -> Dict[str, Any]:
    """The ``reason*`` fields of a ``DomainSyncNode`` for a reason code."""
    c, text, p = sync_message(code, **params)
    return {"reason": text, "reason_code": c, "reason_params": p}
