"""
Base classes for LLM tools.

Provides the foundation for reusable tools that can be invoked by both
the LLM Search feature and MCP server endpoints.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError, log_failure
from src.common.config import Settings
from src.common.features import ACCESS_LEVEL_ORDER, FeatureAccessLevel
from src.common.logging import get_logger

logger = get_logger(__name__)


# Client-facing failure for an unexpected exception in a tool. The exception's
# class and text (SQL, parameters, paths, hosts) go to the server log only: a
# tool result reaches the MCP client and the chat LLM, which may quote it. The
# message carries an error id, in the same shape as the API's server errors
# (``src.common.api_errors``), so a user can quote it and the log entry is found.
TOOL_FAILED_CODE = "tool_failed"
TOOL_FAILED_MESSAGE = "The tool failed with an unexpected error (error id {error_id})."


def tool_failed_message(error_id: str) -> str:
    return TOOL_FAILED_MESSAGE.format(error_id=error_id)


def tool_failure(tag: str, exc: BaseException) -> Dict[str, str]:
    """Log an unexpected tool failure with an error id and return the client-facing part.

    Spread into ``ToolResult(success=False, **tool_failure("get_domain", e), ...)``.
    """
    if isinstance(exc, CodedValueError):
        # An expected refusal (invalid transition, blocked by a workflow...):
        # its message is written for the user, so the client gets it with the code.
        logger.info("[%s] refused: %s: %s", tag, type(exc).__name__, exc)
        return {"error": f"{type(exc).__name__}: {exc}", "error_code": exc.code or TOOL_FAILED_CODE}
    error_id = log_failure(tag, exc)
    return {"error": tool_failed_message(error_id), "error_code": TOOL_FAILED_CODE}


INVALID_TRANSITION_CODE = "invalid_status_transition"


def invalid_transition(
    current: str, new: str, allowed: List[str], hint: str = ""
) -> Dict[str, str]:
    """The client-facing part of a status change the lifecycle doesn't allow.

    Checked by the contract update tool before the manager, whose plain
    ValueError would only reach the client as the generic failure (the product
    manager raises a coded ``InvalidStatusTransitionError`` itself). ``hint``
    names the move that starts a legal path (``next_step_hint``). Spread
    like ``tool_failure``.
    """
    message = (
        f"Invalid status transition from '{current}' to '{new}'. "
        f"Allowed transitions: {', '.join(allowed) if allowed else 'none'}"
    )
    return {
        "error": f"{message}. {hint}" if hint else message,
        "error_code": INVALID_TRANSITION_CODE,
    }


@dataclass
class ToolContext:
    """
    Dependency container for tool execution.
    
    Provides access to database session, settings, and various managers
    needed by tools without coupling them to specific implementations.
    ``caller`` is the identity the tools act for; without one, tools that
    declare a ``required_permission`` are refused.
    """
    db: Session
    settings: Settings
    # Replaced below by ``_WorkspaceClientAttr``: a value passed here is used as is;
    # otherwise the client is built by ``workspace_client_factory`` on first read.
    workspace_client: Optional[Any] = field(default=None, repr=False, compare=False)
    caller: Optional["ToolCaller"] = None
    # Per-request memo for the read rules (src.tools.read_access).
    cache: Dict[str, Any] = field(default_factory=dict)
    # The search and list tools' default ``visibility`` (src.tools.visibility):
    # "published" for MCP, "readable" for Ask Ontos.
    default_visibility: str = "published"
    data_products_manager: Optional[Any] = None
    data_contracts_manager: Optional[Any] = None
    semantic_models_manager: Optional[Any] = None
    costs_manager: Optional[Any] = None
    search_manager: Optional[Any] = None
    # Lazily builds a WorkspaceClient scoped to the calling user (OBO); None when
    # the request carried no forwarded user token.
    obo_workspace_client_factory: Optional[Callable[[], Any]] = None
    # Builds the workspace client the first time a tool reads ``workspace_client``
    # (once per context). An error it raises reaches the tool's caller.
    workspace_client_factory: Optional[Callable[[], Any]] = field(
        default=None, repr=False, compare=False
    )


class _WorkspaceClientAttr:
    """``ToolContext.workspace_client``: an explicit value, else built lazily.

    ``dataclasses.replace`` and copies read every field, so they build the client.
    Assigning ``None`` clears the cached client (a later read calls the factory
    again); nothing does that today.
    """

    def __get__(self, obj, objtype=None):
        if obj is None:
            return None
        state = obj.__dict__
        if "_workspace_client_set" not in state:
            factory = state.get("workspace_client_factory")
            if factory is None:
                return None
            # A factory that raises leaves the client unset; it owns what a retry does.
            state["_workspace_client"] = factory()
            state["_workspace_client_set"] = True
        return state["_workspace_client"]

    def __set__(self, obj, value):
        # ``None`` means "not given": the factory (set later in ``__init__``) may build it.
        obj.__dict__["_workspace_client"] = value
        if value is None:
            obj.__dict__.pop("_workspace_client_set", None)
        else:
            obj.__dict__["_workspace_client_set"] = True


ToolContext.workspace_client = _WorkspaceClientAttr()


@dataclass
class ToolResult:
    """
    Standardized result from tool execution.
    
    Attributes:
        success: Whether the tool executed successfully
        data: The result data (dict, list, etc.)
        error: Error message if success is False
        error_code: Optional stable machine-readable code for the failure
            (e.g. ``tool_failed``). Additive: clients that only read ``error``
            keep working.
    """
    success: bool
    data: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    error_code: Optional[str] = None
    # Why the caller got less than the tool would return to an admin (e.g.
    # ``not_readable``). For audit entries only: never sent to the client,
    # where an unreadable item looks like a missing one.
    denied_reason: Optional[str] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        if self.success:
            return self.data
        else:
            out: Dict[str, Any] = {"error": self.error, **self.data}
            if self.error_code:
                out["error_code"] = self.error_code
            return out


# A tool the caller may not run: its feature level is below the level the
# matching REST route requires (or the caller is unknown).
TOOL_NOT_PERMITTED_CODE = "tool_not_permitted"

# A tool that needs a signed-in user (``requires_user_identity``), run by a caller
# with none (an MCP API key without a forwarded user token).
USER_IDENTITY_REQUIRED_CODE = "user_identity_required"

# Declared by a tool that needs no feature level: any caller may run it, with or
# without an identity (the MCP API-key caller has none). It is an explicit
# choice, never a default: a tool that declares nothing is refused.
ANY_CALLER: tuple[str, FeatureAccessLevel] = ("*", FeatureAccessLevel.NONE)


@dataclass
class ToolCaller:
    """Who runs a tool, resolved once per request.

    ``permissions`` are the caller's effective feature levels, resolved the
    same way as ``PermissionChecker`` (role override, team role, groups).
    ``auth_path`` says where the identity came from (``ask_ontos``,
    ``mcp_forwarded_token``, ...) for logs and audit entries.
    ``products_admin`` / ``contracts_admin`` / ``team_ids`` are the inputs of
    the product and contract read rules (``src.tools.read_access``).
    ``full_access`` skips the feature checks and the read rules; no caller
    sets it today (see ``src.tools.caller.mcp_api_key_caller``).
    """
    email: Optional[str]
    auth_path: str
    groups: List[str] = field(default_factory=list)
    permissions: Dict[str, FeatureAccessLevel] = field(default_factory=dict)
    full_access: bool = False
    products_admin: bool = False
    contracts_admin: bool = False
    team_ids: set[str] = field(default_factory=set)
    # Projects the caller is a member of; None = every project (admin groups).
    project_ids: Optional[set[str]] = field(default_factory=set)
    # The scopes of the MCP token the call came with. None = no token (Ask Ontos):
    # no scope restriction applies. A token's scopes cap what its caller may write.
    token_scopes: Optional[Tuple[str, ...]] = None
    # Acting as a non-admin applied role (role switcher): not an admin for others' drafts, even for a
    # workspace admin, as the REST routes' ``_is_admin`` resolves it.
    acts_as_lower_role: bool = False
    # Matched with ``email`` against a contract's ``created_by`` (its read rule), and the identity
    # an Authority Resolution decision names the caller by when there is no email (#1294 round 2).
    username: Optional[str] = None

    def has_level(self, feature_id: str, required_level: FeatureAccessLevel) -> bool:
        if self.full_access:
            return True
        level = self.permissions.get(feature_id, FeatureAccessLevel.NONE)
        return ACCESS_LEVEL_ORDER[level] >= ACCESS_LEVEL_ORDER[required_level]


def permission_refusal(
    ctx: ToolContext,
    feature_id: str,
    required_level: FeatureAccessLevel,
    tool_name: str,
) -> Optional[ToolResult]:
    """Return a coded refusal when the caller lacks ``required_level`` on ``feature_id``.

    ``None`` means the tool may run. The non-``Depends`` counterpart of
    ``PermissionChecker`` for tools; the levels are resolved in ``ctx.caller``.
    """
    caller = ctx.caller
    if caller is not None and caller.has_level(feature_id, required_level):
        return None
    logger.warning(
        "[%s] refused: needs %s on %s; caller=%s auth_path=%s",
        tool_name,
        required_level.value,
        feature_id,
        caller.email if caller else None,
        caller.auth_path if caller else None,
    )
    return ToolResult(
        success=False,
        error=(
            f"Not allowed: this tool needs the '{required_level.value}' level "
            f"on '{feature_id}'."
        ),
        error_code=TOOL_NOT_PERMITTED_CODE,
        data={"feature_id": feature_id, "required_level": required_level.value},
    )


def caller_may_run(tool: "BaseTool", caller: Optional[ToolCaller]) -> bool:
    """Whether a tool's declared permission and identity needs let ``caller`` run it.

    The one rule behind ``check_tool_permission`` (a call) and ``BaseTool.listed_for``
    (MCP ``tools/list``). It logs nothing: leaving a tool out of a list is not a refusal.
    """
    required = getattr(tool, "required_permission", None)
    if not required:
        return False
    if getattr(tool, "requires_user_identity", False) and not (caller and caller.email):
        return False
    if required == ANY_CALLER:
        return True
    return caller is not None and caller.has_level(*required)


def check_tool_permission(tool: "BaseTool", ctx: ToolContext) -> Optional[ToolResult]:
    """Apply a tool's declared ``required_permission``; ``None`` means it may run.

    Called by every runner (``ToolRegistry.execute`` and the MCP handler)
    before ``execute``. Fails closed: a tool that declares nothing is refused
    (``ANY_CALLER`` is the explicit "no feature level needed"). The decision is
    ``caller_may_run``; the rest words and logs the refusal.
    """
    if caller_may_run(tool, getattr(ctx, "caller", None)):
        return None
    required = getattr(tool, "required_permission", None)
    if (
        required
        and getattr(tool, "requires_user_identity", False)
        and not (ctx.caller and ctx.caller.email)
    ):
        logger.warning(
            "[%s] refused: the tool needs a user identity; caller=%s auth_path=%s",
            getattr(tool, "name", type(tool).__name__),
            ctx.caller.email if ctx.caller else None,
            ctx.caller.auth_path if ctx.caller else None,
        )
        return ToolResult(
            success=False,
            error="Not allowed: this tool needs a signed-in user.",
            error_code=USER_IDENTITY_REQUIRED_CODE,
        )
    if not required:
        logger.error(
            "[%s] refused: the tool declares no required_permission (use ANY_CALLER "
            "for a tool that needs no feature level); caller=%s auth_path=%s",
            getattr(tool, "name", type(tool).__name__),
            ctx.caller.email if ctx.caller else None,
            ctx.caller.auth_path if ctx.caller else None,
        )
        return ToolResult(
            success=False,
            error="Not allowed: this tool declares no required permission.",
            error_code=TOOL_NOT_PERMITTED_CODE,
        )
    feature_id, required_level = required
    return permission_refusal(ctx, feature_id, required_level, tool.name)


class BaseTool(ABC):
    """
    Abstract base class for all LLM tools.
    
    Each tool is a class with:
    - name: Unique identifier for the tool
    - description: Human-readable description
    - parameters: JSON Schema for input parameters
    - required_params: List of required parameter names
    - required_scope: MCP scope required to use this tool (e.g., 'data-products:read')
    - category: Tool category for query-based filtering
    - execute(): Async method that performs the tool's action
    
    Tools can be converted to OpenAI or MCP format for use with
    different LLM orchestration systems.
    """
    
    # Class attributes to be defined by subclasses
    name: str = ""
    description: str = ""
    parameters: Dict[str, Any] = {}
    required_params: List[str] = []
    required_scope: str = "*"  # Default: admin-only, subclasses should override
    # Other MCP scopes that also allow this tool. The search_* tools of the searchable
    # features accept search:read (#1871); their read levels come from the same scope.
    alternative_scopes: tuple = ()
    category: str = "general"  # Tool category for query-based filtering
    # (feature_id, level) the caller needs, the same as the matching REST
    # route's PermissionChecker, or ``ANY_CALLER``. Every tool declares one:
    # a tool without it is refused (``check_tool_permission``).
    required_permission: Optional[tuple[str, FeatureAccessLevel]] = None
    # True: the tool runs Unity Catalog or SQL as the user (on-behalf-of), so a
    # caller with no user identity (an MCP API key alone) is refused.
    requires_user_identity: bool = False

    def listed_for(self, caller: Optional["ToolCaller"]) -> bool:
        """Whether MCP ``tools/list`` offers this tool to ``caller`` (after the scope check).

        By default the rule ``tools/call`` applies (``caller_may_run``), so an agent isn't
        offered a tool that refuses it on every call. A tool that refuses more callers than
        its declaration says narrows this further. ``tools/call`` still checks on its own.
        """
        return caller_may_run(self, caller)
    
    @abstractmethod
    async def execute(self, ctx: ToolContext, **kwargs) -> ToolResult:
        """
        Execute the tool with the given context and arguments.
        
        Args:
            ctx: ToolContext with database session and managers
            **kwargs: Tool-specific arguments matching the parameters schema
            
        Returns:
            ToolResult with success/failure status and data
        """
        pass
    
    def to_openai_format(self) -> Dict[str, Any]:
        """
        Convert tool definition to OpenAI function calling format.
        
        Returns:
            Dict in OpenAI tool format with type="function"
        """
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.parameters,
                    "required": self.required_params
                }
            }
        }
    
    def to_mcp_format(self) -> Dict[str, Any]:
        """
        Convert tool definition to MCP (Model Context Protocol) format.
        
        Returns:
            Dict in MCP tool format with inputSchema
        """
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": {
                "type": "object",
                "properties": self.parameters,
                "required": self.required_params
            }
        }
    
    def __repr__(self) -> str:
        return f"<{self.__class__.__name__}(name={self.name})>"

