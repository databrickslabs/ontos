"""Ask for clarification instead of guessing when a search term is ambiguous (#2188).

The decision is deterministic and never left to the LLM: the search tools hand
their ranked matches to ``evaluate``, which finds the matches that carry the
same name, score close to the best one, and differ in collection, domain, type
or definition. The caller then gets one of:

- ``ask``: 2 to 5 options to choose from (``needs_clarification`` in the tool
  result; Ask Ontos stops the turn and shows the options);
- ``narrow``: the caller already chose and the choice is among the matches; every
  other match with its name and type is dropped;
- ``alternatives``: a clarification was already used for this question, so the
  best guess stays and the other readings are listed.

With the flag off (``ClarificationPolicy.allowed`` False) nothing changes.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from src.models.clarification import (
    AMBIGUOUS_TERM_CODE,
    Clarification,
    ClarificationOption,
)

# A match is "close" to the best one at this fraction of its score or more.
CLOSE_SCORE_RATIO = 0.85
MIN_OPTIONS = 2
MAX_OPTIONS = 5
MAX_DEFINITION_CHARS = 160

# The tool arguments of the opt-in (MCP) and of the reply. Ask Ontos sets them from
# the chat request instead, and hides them from the model.
ALLOW_PARAM = "allow_clarification"
CHOICE_PARAM = "clarification_choice"
CLARIFICATION_PARAMS = {
    ALLOW_PARAM: {
        "type": "boolean",
        "description": (
            "Set true to get a 'clarification' (2-5 options, each with a reworded query) "
            "instead of a silent best guess when the term is ambiguous: it matches several "
            "equally good items with the same name in different collections, domains or "
            "definitions. The ranked results are still returned. Default false."
        ),
    },
    CHOICE_PARAM: {
        "type": "string",
        "description": (
            "The 'id' of the option the user or agent chose from an earlier clarification. "
            "The other readings of the term are left out and no new clarification is made."
        ),
    },
}

ALTERNATIVES_NOTE = (
    "The term is ambiguous: the results list its best match first and 'alternatives' holds "
    "the other readings. Answer with the best match and mention the alternatives."
)


@dataclass(frozen=True)
class ClarificationPolicy:
    """What a search may do about an ambiguous term, for one request."""

    allowed: bool = False
    # A clarification was already asked (or answered) for this question: never ask again.
    used: bool = False
    # The id of the option the caller chose.
    choice: Optional[str] = None


@dataclass(frozen=True)
class Candidate:
    """A ranked match, reduced to what the ambiguity check compares."""

    id: str
    label: str
    score: float
    definition: Optional[str] = None
    context: Dict[str, str] = field(default_factory=dict)


@dataclass
class Outcome:
    kind: str  # "none" | "ask" | "narrow" | "alternatives"
    clarification: Optional[Clarification] = None
    # "narrow": ids of the other readings, to drop from the results.
    drop_ids: List[str] = field(default_factory=list)
    choice: Optional[str] = None


def _opted_in(value: Any) -> bool:
    """True only for a real opt-in: ``True``, or ``"true"`` from an MCP client sending strings."""
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return value is True


def resolve_policy(
    ctx: Any, allow_clarification: Optional[bool], clarification_choice: Optional[str]
) -> ClarificationPolicy:
    """The policy of a tool call.

    Ask Ontos sets ``ctx.clarification`` from the chat request, so a value the
    model passes as an argument is ignored. For MCP the arguments decide: off
    unless the client opts in, and a choice is an opt-in by itself.
    """
    fixed = getattr(ctx, "clarification", None)
    if isinstance(fixed, ClarificationPolicy):
        return fixed
    choice = (clarification_choice or "").strip() or None
    return ClarificationPolicy(
        allowed=_opted_in(allow_clarification) or choice is not None,
        used=choice is not None,
        choice=choice,
    )


def without_clarification_params(definitions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """OpenAI tool definitions without the clarification arguments (the model doesn't set them)."""
    cleaned = []
    for definition in definitions:
        function = definition.get("function", {})
        properties = function.get("parameters", {}).get("properties", {})
        if not any(name in properties for name in CLARIFICATION_PARAMS):
            cleaned.append(definition)
            continue
        parameters = {
            **function["parameters"],
            "properties": {k: v for k, v in properties.items() if k not in CLARIFICATION_PARAMS},
        }
        cleaned.append({**definition, "function": {**function, "parameters": parameters}})
    return cleaned


def _norm(text: Optional[str]) -> str:
    return " ".join((text or "").casefold().split())


def _same_reading(a: Candidate, b: Candidate) -> bool:
    """Two matches that don't differ in context or definition are one reading, not two.

    A missing definition doesn't tell the readings apart.
    """
    if a.id == b.id:
        return True
    if {k: _norm(v) for k, v in a.context.items()} != {k: _norm(v) for k, v in b.context.items()}:
        return False
    da, db = _norm(a.definition), _norm(b.definition)
    return not da or not db or da == db


def find_ambiguous_group(candidates: Sequence[Candidate]) -> List[Candidate]:
    """The distinct readings of an ambiguous term, best first; empty when it is not ambiguous.

    Ambiguous = the best match shares its name with at least one other match whose
    score is close (``CLOSE_SCORE_RATIO``) and which differs in context or
    definition. Matches with another name are different things, not readings.
    """
    ranked = sorted(candidates, key=lambda c: c.score, reverse=True)
    if len(ranked) < MIN_OPTIONS or ranked[0].score <= 0:
        return []
    top = ranked[0]
    name = _norm(top.label)
    if not name:
        return []
    group: List[Candidate] = []
    for cand in ranked:
        if cand.score < top.score * CLOSE_SCORE_RATIO:
            break
        if _norm(cand.label) != name or any(_same_reading(cand, kept) for kept in group):
            continue
        group.append(cand)
    return group[:MAX_OPTIONS] if len(group) >= MIN_OPTIONS else []


def _context_text(context: Dict[str, str]) -> str:
    return ", ".join(v for v in context.values() if v)


def _short(text: Optional[str]) -> Optional[str]:
    text = " ".join((text or "").split())
    if not text:
        return None
    return text if len(text) <= MAX_DEFINITION_CHARS else text[: MAX_DEFINITION_CHARS - 1] + "…"


def _distinguishing_contexts(group: Sequence[Candidate]) -> List[Dict[str, str]]:
    """Each reading's context without the entries all readings share (they don't help to choose)."""
    keys = {k for cand in group for k in cand.context}
    differing = {k for k in keys if len({c.context.get(k) or "" for c in group}) > 1}
    if not differing:
        return [{k: v for k, v in c.context.items() if v} for c in group]
    return [{k: v for k, v in c.context.items() if k in differing and v} for c in group]


def build_clarification(
    term: str,
    tool: str,
    query_arg: str,
    group: Sequence[Candidate],
    base_arguments: Optional[Dict[str, Any]] = None,
) -> Clarification:
    """The structured clarification for the readings in ``group``.

    ``base_arguments`` are the other arguments of the original call (filters, limit,
    ...): each option's ``follow_up`` repeats them, so a client that replays it as
    documented runs the same search plus the choice, not a wider one.
    """
    kept = {k: v for k, v in (base_arguments or {}).items() if v is not None}
    options = []
    contexts = _distinguishing_contexts(group)
    for cand, context in zip(group, contexts):
        where = _context_text(context)
        options.append(ClarificationOption(
            id=cand.id,
            label=cand.label,
            context=context,
            definition=_short(cand.definition),
            source=cand.context.get("collection") or cand.context.get("domain"),
            reworded_query=f"{term} ({cand.label}, {where})" if where else f"{term} ({cand.label})",
            follow_up={
                "tool": tool,
                "arguments": {**kept, query_arg: term, CHOICE_PARAM: cand.id},
            },
        ))
    return Clarification(
        code=AMBIGUOUS_TERM_CODE,
        params={"term": term},
        message=f'"{term}" can mean more than one thing. Which one do you mean?',
        options=options,
    )


def evaluate(
    policy: ClarificationPolicy,
    term: str,
    tool: str,
    query_arg: str,
    candidates: Sequence[Candidate],
    base_arguments: Optional[Dict[str, Any]] = None,
) -> Outcome:
    """What to do with the ranked ``candidates`` of ``term`` under ``policy``.

    ``base_arguments``: the other arguments of the call, repeated in each option's follow-up.
    """
    if not policy.allowed:
        return Outcome("none")
    chosen = next((c for c in candidates if c.id == policy.choice), None) if policy.choice else None
    if chosen is not None:
        # The chosen reading is among the matches, whatever the group looks like
        # this time (the term may be reworded, scores may move): drop every other
        # match with its name and type, not only the members of the capped group.
        name, kind = _norm(chosen.label), _norm(chosen.context.get("type"))
        return Outcome(
            "narrow",
            drop_ids=[
                c.id for c in candidates
                if c.id != chosen.id and _norm(c.label) == name
                and _norm(c.context.get("type")) == kind
            ],
            choice=chosen.id,
        )
    group = find_ambiguous_group(candidates)
    if not group:
        return Outcome("none")
    clarification = build_clarification(term, tool, query_arg, group, base_arguments)
    if policy.used or policy.choice:
        return Outcome("alternatives", clarification=clarification)
    return Outcome("ask", clarification=clarification)


def annotate(data: Dict[str, Any], outcome: Outcome) -> None:
    """Add the outcome to a tool result's data (additive: the results stay)."""
    if outcome.kind == "ask" and outcome.clarification:
        data["needs_clarification"] = True
        data["clarification"] = outcome.clarification.model_dump()
    elif outcome.kind == "alternatives" and outcome.clarification:
        data["alternatives"] = [o.model_dump() for o in outcome.clarification.options]
        data["alternatives_note"] = ALTERNATIVES_NOTE
    elif outcome.kind == "narrow":
        data["clarification_applied"] = {"choice": outcome.choice}


def render_text(clarification: Clarification) -> str:
    """English text of a clarification, for clients that don't render the options."""
    lines = [clarification.message]
    for i, option in enumerate(clarification.options, start=1):
        where = _context_text(option.context)
        line = f"{i}. {option.label}" + (f" ({where})" if where else "")
        if option.definition:
            line += f": {option.definition}"
        lines.append(line)
    return "\n".join(lines)


def reword_for_question(clarification: Clarification, question: str) -> Clarification:
    """The clarification with each option's reworded query built on the user's question."""
    question = " ".join((question or "").split())[:3000]
    options = []
    for option in clarification.options:
        where = _context_text(option.context)
        detail = f"{option.label}, {where}" if where else option.label
        options.append(option.model_copy(update={"reworded_query": f"{question} ({detail})"}))
    return clarification.model_copy(
        update={"options": options, "reply_field": "clarification_reply"}
    )
