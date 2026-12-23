"""Clarification: the structured "this term is ambiguous, which one do you mean?" answer.

Returned by the search tools (MCP and Ask Ontos) and carried by the chat
message. The English ``message`` is a fallback for clients that don't render
the options; UIs translate ``code`` with ``params``.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

# The code of a term with several plausible meanings (the UI's i18n key).
AMBIGUOUS_TERM_CODE = "ambiguous_term"


class ClarificationOption(BaseModel):
    """One reading of the ambiguous term."""

    id: str = Field(..., description="Identifier to send back as the reply (IRI or index id)")
    label: str = Field(..., description="Name of the concept or item")
    context: Dict[str, str] = Field(
        default_factory=dict,
        description="Where it lives: collection, domain and/or type",
    )
    definition: Optional[str] = Field(None, description="One-line definition")
    source: Optional[str] = Field(None, description="Where the definition comes from")
    reworded_query: str = Field(
        ..., description="The question reworded so that it resolves to this option"
    )
    follow_up: Optional[Dict[str, Any]] = Field(
        None, description="MCP: the tool call that continues with this option"
    )


class Clarification(BaseModel):
    """A clarification request with 2 to 5 options."""

    code: str = Field(AMBIGUOUS_TERM_CODE, description="Stable code the UI translates")
    params: Dict[str, Any] = Field(default_factory=dict, description="Parameters of the code")
    message: str = Field(..., description="English fallback text")
    options: List[ClarificationOption] = Field(..., min_length=2, max_length=5)
    reply_field: str = Field(
        "clarification_choice", description="Request field that carries the chosen option id"
    )


class ClarificationReply(BaseModel):
    """The chosen option, sent back with the next chat message."""

    option_id: str = Field(..., min_length=1, max_length=1000)
