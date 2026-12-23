"""The MCP write policy: opt-in write tools and two-call destructive tools (#2190).

``MCPHandler`` calls three functions, and nothing else changes in how a tool runs:

* ``list_definitions``: ``tools/list`` leaves out the write and destructive tools the
  allowlist doesn't name, and tells an agent that a destructive tool takes a
  ``confirmation_token``.
* ``refuse_if_not_enabled``: ``tools/call`` refuses such a tool even when it is called
  by name.
* ``confirm``: the preview and the apply of a destructive tool.

Ask Ontos doesn't go through this (its destructive tools stay refused in the chat; see
the handbook); the registry and the tools are untouched.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from src.common.logging import get_logger
from src.tools.base import BaseTool, ToolContext, ToolResult, tool_failure
from src.tools.classification import (
    WRITE_TOOL_NOT_ENABLED_CODE,
    confirmation_enabled,
    confirmation_ttl_seconds,
    is_destructive,
    write_tool_enabled,
)
from src.tools.confirmation import (
    CONFIRMATION_REQUIRED_STATUS,
    INVALID_ARGUMENTS_CODE,
    ConfirmationError,
    arguments_digest,
    caller_binding,
    confirmation_store,
)
from src.tools.previews import build_preview, has_preview

logger = get_logger(__name__)

CONFIRMATION_TOKEN_PARAM = "confirmation_token"
# Audit actions: a preview is its own entry, the apply is the usual TOOL_CALL.
PREVIEW_AUDIT_ACTION = "TOOL_PREVIEW"
NOT_ENABLED_AUDIT_ACTION = "TOOL_NOT_ENABLED"
CALL_AUDIT_ACTION = "TOOL_CALL"

_TOKEN_PARAM_SCHEMA = {
    "type": "string",
    "description": (
        "Confirmation token from this tool's preview. Omit it on the first call, which "
        "changes nothing and returns a preview with a token. To apply, call again with "
        "the same arguments and the token (single use, short lived, bound to you)."
    ),
}
_DESCRIPTION_NOTE = (
    " Two calls: the first returns a preview and a confirmation_token and changes "
    "nothing; call again with the same arguments plus the token to apply."
)


@dataclass
class Gate:
    """How the handler goes on with a destructive call.

    ``result`` set: the call is answered here (a preview, or a refusal) and the tool
    doesn't run. ``result`` None: run the tool with ``arguments`` (the token removed).
    ``audit_action`` / ``audit`` go into the call's audit entry.
    """
    arguments: Dict[str, Any]
    result: Optional[ToolResult] = None
    audit_action: str = CALL_AUDIT_ACTION
    audit: Dict[str, Any] = field(default_factory=dict)


def list_definitions(defs: List[Dict[str, Any]], settings: Any) -> List[Dict[str, Any]]:
    """``tools/list`` definitions after the write policy."""
    confirm = confirmation_enabled(settings)
    out: List[Dict[str, Any]] = []
    for tool_def in defs:
        name = tool_def["name"]
        if not write_tool_enabled(settings, name):
            continue
        if confirm and is_destructive(name):
            schema = tool_def.get("inputSchema") or {}
            tool_def = {
                **tool_def,
                "description": f"{tool_def.get('description', '')}{_DESCRIPTION_NOTE}",
                "inputSchema": {
                    **schema,
                    "properties": {
                        **(schema.get("properties") or {}),
                        CONFIRMATION_TOKEN_PARAM: _TOKEN_PARAM_SCHEMA,
                    },
                },
            }
        out.append(tool_def)
    return out


def refuse_if_not_enabled(settings: Any, tool_name: str) -> Optional[ToolResult]:
    """The coded refusal of a write tool the allowlist doesn't name; None = allowed."""
    if write_tool_enabled(settings, tool_name):
        return None
    return ToolResult(
        success=False,
        error=(
            f"The tool '{tool_name}' changes data and is not enabled on this server "
            f"(MCP_ALLOWED_WRITE_TOOLS)."
        ),
        error_code=WRITE_TOOL_NOT_ENABLED_CODE,
        data={"tool_name": tool_name},
    )


def _refusal(error: ConfirmationError, digest: str) -> Gate:
    return Gate(
        arguments={},
        result=ToolResult(success=False, error=error.message, error_code=error.code),
        audit={"confirmation": "refused", "arguments_sha256": digest},
    )


def _invalid_arguments(tool: BaseTool, arguments: Dict[str, Any]) -> Optional[ToolResult]:
    missing = [p for p in tool.required_params if p not in arguments]
    unexpected = [a for a in arguments if a not in tool.parameters]
    if not missing and not unexpected:
        return None
    return ToolResult(
        success=False,
        error=(
            f"Invalid arguments for '{tool.name}': "
            f"missing {missing or 'none'}, unexpected {unexpected or 'none'}."
        ),
        error_code=INVALID_ARGUMENTS_CODE,
        data={"missing": missing, "unexpected": unexpected},
    )


def confirm(
    tool: BaseTool, ctx: ToolContext, settings: Any, token_info: Any,
    arguments: Optional[Dict[str, Any]],
) -> Optional[Gate]:
    """The two-call flow of a destructive tool; None = not a destructive tool, or
    confirmation is off (the tool runs as it always did).

    Call after the scope and permission checks: a preview is answered only to a caller
    who could apply it. The token is bound to the caller (verified identity and MCP
    token), the tool and the exact arguments.
    """
    if not confirmation_enabled(settings) or not is_destructive(tool.name):
        return None
    args = dict(arguments or {})
    token = args.pop(CONFIRMATION_TOKEN_PARAM, None)
    digest = arguments_digest(args)
    binding = caller_binding(ctx.caller, token_info)

    if token is not None:
        try:
            fingerprint = confirmation_store.redeem(token, binding, tool.name, args)
        except ConfirmationError as e:
            logger.info("[%s] confirmation refused: %s", tool.name, e.code)
            return _refusal(e, digest)
        return Gate(args, audit={
            "confirmation": "applied", "confirmation_id": fingerprint, "arguments_sha256": digest,
        })

    invalid = _invalid_arguments(tool, args)
    if invalid:
        return Gate(args, result=invalid, audit_action=PREVIEW_AUDIT_ACTION, audit={
            "confirmation": "preview_refused", "arguments_sha256": digest,
        })
    try:
        preview = (
            build_preview(ctx, tool.name, args) if has_preview(tool.name)
            else ToolResult(success=True, data={"tool": tool.name, "arguments": args})
        )
    except Exception as e:
        preview = ToolResult(success=False, **tool_failure(tool.name, e))
    if not preview.success:
        return Gate(args, result=preview, audit_action=PREVIEW_AUDIT_ACTION, audit={
            "confirmation": "preview_refused", "arguments_sha256": digest,
        })
    issued = confirmation_store.issue(binding, tool.name, args, confirmation_ttl_seconds(settings))
    result = ToolResult(success=True, data={
        "status": CONFIRMATION_REQUIRED_STATUS,
        "tool": tool.name,
        "changed": False,
        "preview": preview.data,
        CONFIRMATION_TOKEN_PARAM: issued.token,
        "expires_in_seconds": issued.expires_in_seconds,
        "message": (
            f"Nothing was changed. To apply, call '{tool.name}' again with the same "
            f"arguments and '{CONFIRMATION_TOKEN_PARAM}'."
        ),
    })
    return Gate(args, result=result, audit_action=PREVIEW_AUDIT_ACTION, audit={
        "confirmation": "preview",
        "confirmation_id": issued.fingerprint,
        "arguments_sha256": digest,
        "expires_in_seconds": issued.expires_in_seconds,
        "target": {k: preview.data.get(k) for k in ("entity_type", "id", "name")},
    })
