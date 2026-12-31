"""MCP tools for Authority Resolution.

``ResolveAuthorityTool`` is the differentiated agentic gate: an agent passes an
explicit Authority Relation id (or slug) plus the decision parameters and gets a
deterministic ``approved`` / ``denied`` / ``indeterminate`` / ``no_authority`` verdict with a
machine-readable reason — evaluated against the AR's ODRL rule and its checks. It
never (re)computes the DNA-Coefficient; the DNAco gates *activation*, not the
per-decision verdict.

``ComputeDnaCoefficientTool`` is the explicit, write-scoped escape hatch an app
can call when it has reason to believe the cached DNA-Coefficient is stale (new
evidence landed, the authored criteria changed, or a drift signal fired) — the
same code path the ``POST /api/authority/relations/{id}/compute-dnaco`` endpoint
and the scheduled ``authority_dna_recompute`` job run through.
"""
from typing import Any, Optional

from starlette.concurrency import run_in_threadpool

from src.common.features import FeatureAccessLevel
from src.common import authority_resolution_dna as authority_dna
from src.tools.base import BaseTool, ToolContext, ToolResult, tool_failure
from src.controller.authority_resolution_manager import (
    DECISION_SOURCE_MCP,
    AuthorityResolutionManager,
    caller_identity,
    canonical_identity_fields,
    may_see_fact_gaps,
    resolve_actor,
)

_manager = AuthorityResolutionManager()

FEATURE_ID = "authority-resolution"


# Token scopes that grant Use (record decisions, resolve for others, see fact details).
_USE_TOKEN_SCOPES = ("*", "authority:*", "authority:use", "authority:write")


def _use_granted(ctx: Any) -> bool:
    """Whether this call may act with Use: resolve for others, record, see fact details (#1294).

    Needs the Use level on the feature (Read-write includes it) and a token that grants Use:
    a token scoped ``authority:use`` / ``authority:write`` / ``authority:*`` / ``*``, or no token
    restriction at all (Ask Ontos, the UI). A read-scoped token never gets Use, even for a
    user with Use or Read-write. Fails closed when there is no caller.
    """
    return _caller_may_use(getattr(ctx, "caller", None))


def _caller_may_use(caller: Any) -> bool:
    """``_use_granted`` for a caller (the tools/list check has no tool context)."""
    if caller is None or not caller.has_level(FEATURE_ID, FeatureAccessLevel.USE):
        return False
    if caller.token_scopes is None:
        return True
    return any(s in _USE_TOKEN_SCOPES for s in caller.token_scopes)


def _has_actor(caller: Any) -> bool:
    """Whether a resolve can act for someone: Use names anyone, else the caller's own identity.

    A keyless MCP API key has neither (Read-only, no identity), so every resolve it starts is
    refused (``resolve_actor``).
    """
    return _caller_may_use(caller) or (caller is not None and caller_identity(caller) is not None)


def _may_record(ctx: Any) -> bool:
    """Whether this caller's resolve may write a decision row (S14, Use): the same as Use (#1294)."""
    return _use_granted(ctx)


def _caller_username(ctx: Any) -> Optional[str]:
    caller = getattr(ctx, "caller", None)
    return caller.username if caller is not None else None


def _app_sp_workspace_client():
    # Not ``ctx.workspace_client``: with a forwarded user token that is the
    # caller's (OBO) client, and ``resolver_auth=app_sp`` must run as the app.
    from src.common.workspace_client import get_workspace_client
    return get_workspace_client()


class ResolveAuthorityTool(BaseTool):
    name = "resolve_authority"
    description = (
        "Resolve whether a decision is authorized against a specific Authority "
        "Relation (ARF). Provide the Authority Relation id (or slug) and the "
        "decision parameters (who is signing off, the action, the value, whether "
        "a co-sign is present, whether it was escalated) and the decision context "
        "(e.g. {\"market\": \"DE\"}) the AR's scope is checked against. Returns a "
        "deterministic verdict: 'approved', 'conditional' (permitted once the "
        "listed pending_duties, e.g. a co-approval, are fulfilled), 'denied' (with "
        "a reason), 'indeterminate' (not approved, not refused: a request field the "
        "rule reads is missing; the response's missing_fields names them, so supply "
        "them and ask again, or escalate), or 'no_authority' when no active Authority Relation matches or "
        "the context is outside its scope (a missing context key included) — in "
        "which case defer to a human. A denial that comes from a fact the AR's rule "
        "reads (e.g. the entitlement) names the reason in fact_gaps: no_schema, "
        "no_identity, identity_unverified, no_entitlement, no_role or read_failed. "
        "The codes about the person, and the reason of a check that read their facts, "
        "are shown only to a caller with Use or when actor_identity is the "
        "caller; others see no_schema and read_failed only. "
        "'conflict' when the AR itself is misconfigured (a parameter it needs is "
        "missing, a rule is malformed, or its prerequisites cycle or conflict): escalate "
        "to the AR owner, do not retry with more context. The response lists the scope checks "
        "(scope_check), the prerequisite ARs walked (prerequisite_chain) and where "
        "each AR field value came from (resolved_refs). tri_functional is true when an "
        "affirmer of each function (business, technical, governance) has affirmed the current "
        "definition; activation requires it by default. The decision is recorded "
        "only for a caller with the Use level (token scope authority:use or "
        "authority:write). A Read-only caller resolves only as itself: actor_identity "
        "must be the caller (blank means the caller), and the verdict comes back without "
        "a record. Resolving for anyone else needs Use; otherwise the call is refused "
        "naming the required level Use."
    )
    parameters = {
        "ar_id": {"type": "string", "description": "Authority Relation id or slug to resolve against."},
        "actor_identity": {"type": "string", "description": "The principal signing off / making the decision. Read-only callers may only name themselves; blank means the caller."},
        "action": {"type": "string", "description": "The governed action (e.g. approve)."},
        "object_id": {"type": "string", "description": "Identifier of the object the decision acts on."},
        "value": {"type": "number", "description": "The decision's numeric value (e.g. discount fraction) for threshold checks."},
        "cosign_present": {"type": "boolean", "description": "Whether a required co-sign is present."},
        "escalated": {"type": "boolean", "description": "Whether an over-threshold value was escalated."},
        "context": {"type": "object", "description": "Decision context checked against the AR's scope, e.g. {\"market\": \"DE\", \"legal_entity\": \"NBG-CH\"}."},
    }
    required_params = ["ar_id"]
    required_scope = "authority:read"
    # A Use-scoped token resolves too, without also carrying authority:read.
    alternative_scopes = ("authority:use",)
    required_permission = (FEATURE_ID, FeatureAccessLevel.READ_ONLY)
    category = "authority"

    def listed_for(self, caller: Any) -> bool:
        # No one to resolve as: a keyless key isn't offered a tool that only refuses it.
        return _has_actor(caller)

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        ar_id = kwargs.get("ar_id")
        if not ar_id:
            return ToolResult(success=False, error="ar_id is required")
        caller = getattr(ctx, "caller", None)
        try:
            # Without Use the actor is the caller (a blank one becomes the caller's identity).
            actor = resolve_actor(caller, kwargs.get("actor_identity"), may_use=_use_granted(ctx))
        except Exception as e:
            return ToolResult(success=False, **tool_failure("resolve_authority", e))
        req = {
            "actor_identity": actor,
            "action": kwargs.get("action"),
            "object_id": kwargs.get("object_id"),
            "value": kwargs.get("value"),
            "cosign_present": kwargs.get("cosign_present"),
            "escalated": kwargs.get("escalated"),
        }
        context = kwargs.get("context")
        if isinstance(context, dict):
            # Context adds keys; it never overrides a typed field the caller set.
            for k, v in context.items():
                if req.get(k) is None:
                    req[k] = v
        canonical_identity_fields(req, caller)
        # Resolves may make blocking MCP/HTTP calls; keep them off the event loop.
        try:
            # A chain that resolves as the app SP runs only for an Admin (#859 review).
            is_admin = bool(caller is not None and caller.has_level(FEATURE_ID, FeatureAccessLevel.ADMIN))
            _manager.require_admin_for_app_sp(ctx.db, ar_id, caller_is_admin=is_admin)
            # The fact gap codes only for a caller with Use or the person resolved (#1659 review).
            result = await run_in_threadpool(
                _manager.resolve,
                ctx.db, ar_id, req,
                disclose_fact_gaps=may_see_fact_gaps(req.get("actor_identity"), caller, _use_granted(ctx)),
                record=_may_record(ctx),
                source=DECISION_SOURCE_MCP,
                semantic_models_manager=ctx.semantic_models_manager,
                obo_ws_factory=ctx.obo_workspace_client_factory,
                app_ws_factory=_app_sp_workspace_client,
            )
        except Exception as e:
            return ToolResult(success=False, **tool_failure("resolve_authority", e))
        return ToolResult(success=True, data=result)


class FindAuthorityForConceptTool(BaseTool):
    name = "find_authority_for_concept"
    description = (
        "Find which Authority Relation (ARF) governs a decision about a Business "
        "Concept, without knowing the AR id. Provide the concept IRI and the "
        "decision context (e.g. brand, market, channel) and optionally the data "
        "domain. Returns ranked candidates with match scores, domain overlap and "
        "unmet prerequisites. 'resolved' is the AR slug to pass to "
        "resolve_authority — set only when exactly one AR applies; otherwise "
        "'reason' is 'ambiguous', 'prerequisites_unmet' or 'no_authority' and "
        "you should pick from the candidates or defer to a human. When "
        "'prerequisites_checked' is false (a caller with no identity, such as a "
        "keyless API key) the prerequisites were not dry-run: a single candidate "
        "comes back as 'prerequisites_unchecked', not resolved."
    )
    parameters = {
        "concept_iri": {"type": "string", "description": "IRI of the Business Concept the decision is about."},
        "context": {"type": "object", "description": "Decision context, e.g. {\"brand\": \"Alpha Cola\", \"market\": \"DE\"}."},
        "domains": {"type": "array", "items": {"type": "string"}, "description": "Data domain ids or names the decision belongs to."},
        "request": {"type": "object", "description": "Decision parameters used to dry-run each candidate's prerequisite chain."},
    }
    required_params = ["concept_iri"]
    required_scope = "authority:read"
    required_permission = (FEATURE_ID, FeatureAccessLevel.READ_ONLY)
    category = "authority"

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        concept_iri = kwargs.get("concept_iri")
        if not concept_iri:
            return ToolResult(success=False, error="concept_iri is required")
        try:
            caller = getattr(ctx, "caller", None)
            is_admin = bool(caller is not None and caller.has_level(FEATURE_ID, FeatureAccessLevel.ADMIN))
            # The dry run of each candidate resolves as the actor it names: only as the caller
            # without Use (#1294 round 2).
            request = dict(kwargs.get("request") or {})
            named = request.get("actor_identity")
            # With no one to resolve as (a keyless key) and no actor named, the lookup still
            # ranks the candidates, without the prerequisite dry run. Naming an actor is
            # still refused (resolve_actor).
            blank = named is None or (isinstance(named, str) and not named.strip())
            dry_run = _has_actor(caller) or not blank
            if dry_run:
                request["actor_identity"] = resolve_actor(caller, named, may_use=_use_granted(ctx))
                canonical_identity_fields(request, caller)
            result = await run_in_threadpool(
                _manager.find_authority_for_concept,
                ctx.db, concept_iri,
                context=kwargs.get("context") or {},
                domains=kwargs.get("domains") or [],
                request=request,
                semantic_models_manager=ctx.semantic_models_manager,
                obo_ws_factory=ctx.obo_workspace_client_factory,
                caller_is_admin=is_admin,
                app_ws_factory=_app_sp_workspace_client,
                dry_run=dry_run,
            )
        except Exception as e:
            return ToolResult(success=False, **tool_failure("find_authority_for_concept", e))
        return ToolResult(success=True, data=result)


class GetAuthorityRelationTool(BaseTool):
    name = "get_authority_relation"
    description = (
        "Fetch a single Authority Relation (ARF) by id or slug, including its "
        "current DNA-Coefficient (decision-log only), status, maturity level, and affirmations."
    )
    parameters = {
        "ar_id": {"type": "string", "description": "Authority Relation id or slug."},
    }
    required_params = ["ar_id"]
    required_scope = "authority:read"
    required_permission = (FEATURE_ID, FeatureAccessLevel.READ_ONLY)
    category = "authority"

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        ar_id = kwargs.get("ar_id")
        # By slug this returns the family's active version (the stable @id);
        # by UUID it returns that exact version.
        relation = _manager.resolve_relation_ref(ctx.db, ar_id)
        if not relation:
            return ToolResult(success=False, error=f"Authority Relation not found: {ar_id}")
        return ToolResult(success=True, data=_manager.to_read_dict(ctx.db, relation))


class GetAgentContractTool(BaseTool):
    name = "get_agent_contract"
    description = (
        "Get the integration contract of one Authority Relation (ARF): the resolve_authority "
        "(and find_authority_for_concept) stanzas with their exact arguments and an example call, "
        "the request fields the AR's rules read, the duties a conditional verdict can carry, the "
        "cited policy's effect on the verdict, and a prompt fragment that says how to act on each "
        "verdict. Read-only; records nothing."
    )
    parameters = {
        "ar_id": {"type": "string", "description": "Authority Relation id or slug."},
    }
    required_params = ["ar_id"]
    required_scope = "authority:read"
    required_permission = (FEATURE_ID, FeatureAccessLevel.READ_ONLY)
    category = "authority"

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        ar_id = kwargs.get("ar_id")
        if not ar_id:
            return ToolResult(success=False, error="ar_id is required")
        relation = _manager.resolve_relation_ref(ctx.db, ar_id)
        if not relation:
            return ToolResult(success=False, error=f"Authority Relation not found: {ar_id}")
        caller = getattr(ctx, "caller", None)
        is_admin = bool(caller is not None and caller.has_level(FEATURE_ID, FeatureAccessLevel.ADMIN))
        reads_links = bool(
            caller is not None and caller.has_level("semantic-models", FeatureAccessLevel.READ_ONLY))
        try:
            contract = await run_in_threadpool(
                _manager.agent_contract, ctx.db, relation,
                caller_is_admin=is_admin, caller_reads_semantic_links=reads_links,
                # A keyless key is not offered resolve_authority (listed_for): no stanza for it.
                caller_can_resolve=_has_actor(caller))
        except Exception as e:
            return ToolResult(success=False, **tool_failure("get_agent_contract", e))
        return ToolResult(success=True, data=contract)


class ComputeDnaCoefficientTool(BaseTool):
    name = "compute_dna_coefficient"
    description = (
        "Recompute the DNA-Coefficient (decision-log only) for an Authority Relation (ARF) by re-"
        "evaluating its authored criteria against the observed decisions in its "
        "evidence slice, read from the shared ADM schema. The magnitude is the "
        "share of sampled decisions that diverge (0.0 = documented authority "
        "matches lived practice, higher = worse) and gates the AR's activation; "
        "the signed position says which way they diverge. Use when new evidence "
        "has landed or the criteria have changed and the cached value is suspected "
        "stale. The AR row's dna_magnitude / dna_position / dna_direction / "
        "dna_dimensions / dna_measured_at are updated in place and a new "
        "AuthorityDnaRun record is persisted."
    )
    parameters = {
        "ar_id": {"type": "string", "description": "Authority Relation id or slug to recompute. By slug the family's active version is used; by UUID that exact version is recomputed."},
    }
    required_params = ["ar_id"]
    required_scope = "authority:write"
    required_permission = (FEATURE_ID, FeatureAccessLevel.READ_WRITE)
    category = "authority"

    async def execute(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        ar_id = kwargs.get("ar_id")
        if not ar_id:
            return ToolResult(success=False, error="ar_id is required")
        relation = _manager.resolve_relation_ref(ctx.db, ar_id)
        if not relation:
            return ToolResult(success=False, error=f"Authority Relation not found: {ar_id}")
        try:
            # The requester is recorded on the run, as the REST route records it.
            run = _manager.compute_dnaco(ctx.db, relation.id, requested_by=_caller_username(ctx))
        except Exception as e:
            return ToolResult(success=False, **tool_failure("compute_dna_coefficient", e))
        if not run:
            return ToolResult(success=False, error=f"Authority Relation not found: {ar_id}")
        return ToolResult(success=True, data={
            "run_id": run.id,
            "relation_id": relation.id,
            "status": run.status,
            "sampled_count": run.sampled_count,
            "divergent_count": run.divergent_count,
            "magnitude": run.magnitude,
            "direction": run.direction,
            "per_dimension_scores": run.per_dimension_scores,
            "error_message": run.error_message,
            "instruments": list(authority_dna.DNA_INSTRUMENTS),
        })
