"""MCP tool profiles: named sets of tools, each with a mandatory floor (#2191).

The profiles live in ``data/mcp_tool_profiles.yaml``; the ``MCP_TOOL_PROFILE`` setting
picks one. A profile only narrows what MCP offers: ``tools/list`` and ``tools/call``
apply it first, and the token scopes and the caller's role gate what is left.
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, Optional

import yaml

from .api_errors import CodedValueError

# The profile in effect when MCP_TOOL_PROFILE is unset: every tool, as before profiles.
DEFAULT_MCP_TOOL_PROFILE = "full"

# ``tools: all`` in a profile: every registered tool, whatever it is.
ALL_TOOLS = "all"

DEFAULT_PROFILES_PATH = Path(__file__).parent.parent / "data" / "mcp_tool_profiles.yaml"


class McpToolProfileUnknownError(CodedValueError):
    """The configured MCP tool profile is not defined (the server refuses to start)."""

    code = "mcp_tool_profile_unknown"


class McpToolProfileConfigError(CodedValueError):
    """The profile definitions are malformed."""

    code = "mcp_tool_profiles_invalid"


@dataclass(frozen=True)
class McpToolProfiles:
    """The mandatory floor and the profiles; each profile already includes the floor.

    ``full_only`` are the tools classified as offered by no profile but ``full``.
    A profile defined with ``tools: all`` maps to ``None``: every registered tool.
    """

    floor: FrozenSet[str]
    full_only: FrozenSet[str]
    profiles: Dict[str, Optional[FrozenSet[str]]]


def _names(value: Any, where: str) -> FrozenSet[str]:
    if not isinstance(value, list) or not all(isinstance(n, str) and n for n in value):
        raise McpToolProfileConfigError(f"{where} must be a list of tool names", where=where)
    return frozenset(value)


def load_mcp_tool_profiles(path: Optional[Path] = None) -> McpToolProfiles:
    """Read and validate the profile definitions (cached for the default file).

    Raises:
        McpToolProfileConfigError: If the file is not a mapping with a non-empty ``floor``
            and ``profiles`` (each a mapping with a ``tools`` list), or lacks the
            default profile
    """
    if path is None:
        return _load_default()
    return _parse(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def _load_default() -> McpToolProfiles:
    return _parse(yaml.safe_load(DEFAULT_PROFILES_PATH.read_text(encoding="utf-8")))


def _parse(doc: Any) -> McpToolProfiles:
    if not isinstance(doc, dict):
        raise McpToolProfileConfigError("MCP tool profiles must be a mapping", where="root")
    floor = _names(doc.get("floor"), "floor")
    if not floor:
        raise McpToolProfileConfigError("The mandatory floor is empty", where="floor")
    raw = doc.get("profiles")
    if not isinstance(raw, dict) or not raw:
        raise McpToolProfileConfigError("No profile is defined", where="profiles")
    profiles: Dict[str, Optional[FrozenSet[str]]] = {}
    for name, body in raw.items():
        if not isinstance(name, str) or not name:
            # YAML 1.1 reads unquoted yes/on/no/off as booleans: such a profile
            # could never be selected, so refuse it instead of storing 'True'.
            raise McpToolProfileConfigError(
                f"Profile name {name!r} must be a string; quote it in the file",
                where="profiles",
            )
        if not isinstance(body, dict):
            raise McpToolProfileConfigError(f"Profile '{name}' must be a mapping", where=name)
        if body.get("tools") == ALL_TOOLS:
            profiles[name] = None
            continue
        profiles[name] = _names(body.get("tools"), f"profiles.{name}.tools") | floor
    if DEFAULT_MCP_TOOL_PROFILE not in profiles:
        raise McpToolProfileConfigError(
            f"The default profile '{DEFAULT_MCP_TOOL_PROFILE}' is not defined",
            where=DEFAULT_MCP_TOOL_PROFILE,
        )
    full_only = _names(doc.get("full_only") or [], "full_only")
    return McpToolProfiles(floor=floor, full_only=full_only, profiles=profiles)


def normalize_mcp_tool_profile(name: Optional[str]) -> str:
    """The profile name as configured: trimmed, the default when blank."""
    return (name or "").strip() or DEFAULT_MCP_TOOL_PROFILE


def _known_profile(name: Optional[str]) -> Optional[FrozenSet[str]]:
    key = normalize_mcp_tool_profile(name)
    profiles = load_mcp_tool_profiles().profiles
    if key not in profiles:
        available = sorted(profiles)
        raise McpToolProfileUnknownError(
            f"Unknown MCP tool profile '{key}'. Available profiles: {', '.join(available)}",
            profile=key, available=available,
        )
    return profiles[key]


def check_mcp_tool_profile(name: Optional[str]) -> None:
    """Raise when no profile has that name (the startup check).

    Raises:
        McpToolProfileUnknownError: If no profile has that name
    """
    _known_profile(name)


def resolve_mcp_tool_profile(
    name: Optional[str], registered: Optional[Iterable[str]] = None
) -> FrozenSet[str]:
    """The tool names of a profile (floor included).

    Args:
        name: The profile name
        registered: The registered tool names; a profile defined with ``tools: all``
            is exactly these (required for such a profile)

    Raises:
        McpToolProfileUnknownError: If no profile has that name
        ValueError: If the profile is ``tools: all`` and ``registered`` is not given
    """
    tools = _known_profile(name)
    if tools is not None:
        return tools
    if registered is None:
        raise ValueError("The registered tool names are needed to resolve a 'tools: all' profile")
    return frozenset(registered)
