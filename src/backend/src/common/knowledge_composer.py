"""Pure publication planning. Callers own source authorization and remote execution.

Only explicitly selected snapshots participate; no discovery, writes, lifecycle
inference, recursive publication, or reverse mapping is performed here.
"""

import copy
import hashlib
import json
from typing import Any

from src.models.knowledge_publications import (
    CompositionIssue,
    CompositionPlan,
    FieldRule,
    PublicationConfig,
    PublicationLink,
    RelationEdge,
    RelationRule,
    SourceRef,
    SourceSnapshot,
)

_MISSING = object()


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    ).hexdigest()


def _defaults(config: PublicationConfig, sources: list[SourceSnapshot]) -> dict[str, FieldRule]:
    if config.preset == "custom":
        return {}
    products = [s for s in sources if s.ref.entity_type == "data_product"]
    concepts = [s for s in sources if s.ref.entity_type == "ontology_concept"]
    primary = concepts if config.preset == "concept" else products
    if not primary:
        return {}
    # Multiple primary entities require a reviewed field rule instead of first-wins.
    result = {}
    for field, attribute in [
        ("display_name", "name"),
        ("description", "description"),
        ("owner_ids", "owner_ids"),
        ("domain", "domain"),
    ]:
        if len(primary) == 1:
            if field == "domain" and not primary[0].attributes.get(attribute):
                result[field] = FieldRule(value=config.destination.domain)
            else:
                result[field] = FieldRule(source=f"{primary[0].ref.key}.{attribute}")
    if config.preset in ("concept", "combined") and len(concepts) == 1:
        result["synonyms"] = FieldRule(source=f"{concepts[0].ref.key}.synonyms")
        if config.preset == "concept":
            result["description"] = FieldRule(
                source=f"{concepts[0].ref.key}.definition",
                fallback=[f"{concepts[0].ref.key}.description"],
            )
        elif len(products) == 1:
            result["description"] = FieldRule(
                source=f"{products[0].ref.key}.description",
                fallback=[f"{concepts[0].ref.key}.definition"],
            )
    return result


def compose(
    config: PublicationConfig,
    sources: list[SourceSnapshot],
    *,
    remote_exists: bool = False,
    relation_edges: list[RelationEdge] | None = None,
    relation_pages: dict[str, PublicationLink] | None = None,
    relation_external_links: dict[str, PublicationLink] | None = None,
) -> dict:
    """Resolve reviewed mappings into a deterministic preview and explicit patch mask.

    ``clear`` writes null (or [] for list fields); preserve and omit never enter
    the mask. Required fields can be preserved only when the caller has verified
    an existing remote Page (remote_exists=True); create plans must resolve them.
    Missing optional mappings also never clear remote values. Source
    keys use ``entity_type:entity_id.attribute``; nested attributes are traversed
    through dictionaries only. Formats accept literal text and ``{value}`` only.
    """
    config = PublicationConfig.model_validate(config.model_dump(mode="json"))
    issues: list[CompositionIssue] = []
    page: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    ignored: dict[str, list[Any]] = {}
    selected = {ref.key for ref in config.sources}
    index: dict[str, SourceSnapshot] = {}

    def issue(code: str, field: str, message: str, blocking: bool = True) -> None:
        issues.append(CompositionIssue(code=code, field=field, message=message, blocking=blocking))

    duplicates = set()
    for snapshot in sorted(
        sources, key=lambda s: (s.ref.key, s.version, canonical_hash(s.model_dump(mode="json")))
    ):
        if snapshot.ref.key not in selected:
            continue
        if snapshot.ref.key in index:
            duplicates.add(snapshot.ref.key)
        else:
            index[snapshot.ref.key] = snapshot.model_copy(deep=True)
    for key in sorted(duplicates):
        index.pop(key, None)
        issue("duplicate_source", "sources", f"Provide exactly one snapshot for {key}.")
    for key in sorted(selected - index.keys() - duplicates):
        issue("missing_source", "sources", f"Reload or exclude missing source {key}.")
    ordered = [index[r.key] for r in config.sources if r.key in index]

    def candidate(key: str) -> dict:
        # Find the longest matching identity, so IDs may contain dots.
        matches = [identity for identity in index if key.startswith(identity + ".")]
        identity = max(matches, key=len) if matches else None
        if identity is None:
            return {"source": key, "value": None, "available": False}
        snapshot = index[identity]
        path = key[len(identity) + 1 :]
        value: Any = snapshot.name if path == "name" else snapshot.attributes
        if path != "name":
            for part in path.split("."):
                if not isinstance(value, dict) or part not in value:
                    value = None
                    break
                value = value[part]
        return {
            "source": key,
            "value": copy.deepcopy(value),
            "available": value not in (None, "", []),
            "entity": snapshot.ref.model_dump(),
            "version": snapshot.version,
        }

    def resolve(field: str, rule: FieldRule) -> tuple[bool, Any]:
        provenance[field] = {"mode": rule.mode, "selected": []}
        ignored[field] = []
        if rule.mode in ("preserve", "omit"):
            return False, None
        if rule.mode == "clear":
            return True, [] if field in ("synonyms", "owner_ids") else None
        if "value" in rule.model_fields_set:
            value = copy.deepcopy(rule.value)
            provenance[field]["origin"] = "override"
        else:
            candidates = [
                candidate(key) for key in ([rule.source] if rule.source else []) + rule.fallback
            ]
            available = [c for c in candidates if c["available"]]
            chosen = available[:1] if rule.aggregation == "first" else available
            ignored[field] = [c for c in candidates if c not in chosen]
            provenance[field]["selected"] = chosen
            if not chosen:
                issue(
                    "unresolved_mapping",
                    field,
                    "Choose an available source attribute or a custom value.",
                    field in ("display_name", "domain"),
                )
                return False, None
            values = [c["value"] for c in chosen]
            if rule.aggregation == "join":
                if not all(isinstance(v, str) for v in values):
                    issue("invalid_aggregation", field, "Join requires text values.")
                    return False, None
                value = rule.separator.join(values)
            elif rule.aggregation == "unique":
                value = []
                for item in values:
                    for entry in item if isinstance(item, list) else [item]:
                        if entry not in value:
                            value.append(entry)
            else:
                value = values[0]
            if any(c["available"] and c["value"] != value for c in ignored[field]):
                issue(
                    "ignored_candidate",
                    field,
                    "The reviewed mapping takes precedence over other candidates.",
                    False,
                )
        if rule.format is not None:
            if not isinstance(value, (str, int, float, bool)):
                issue("invalid_format_value", field, "Formatting requires a scalar value.")
                return False, None
            value = rule.format.replace("{value}", str(value))
        return True, value

    adopting = config.operation == "adopt"
    fields = (
        {config.adoption_target.remote_field: config.fields[config.adoption_target.remote_field]}
        if adopting
        else _defaults(config, ordered)
    )
    if not adopting:
        fields.update(config.fields)
    if not adopting and config.preset != "custom":
        primary_type = "ontology_concept" if config.preset == "concept" else "data_product"
        primaries = [s for s in ordered if s.ref.entity_type == primary_type]
        if len(primaries) > 1:
            for field in ("display_name", "description", "owner_ids", "domain"):
                if field not in config.fields:
                    issue(
                        "ambiguous_mapping",
                        field,
                        "Multiple primary entities require an explicit field mapping.",
                    )
    # Placement is explicit. Destination domain supplies the default placement.
    if not adopting and "domain" not in fields:
        fields["domain"] = FieldRule(value=config.destination.domain)
    for field in sorted(fields):
        included, value = resolve(field, fields[field])
        if included:
            page[field] = value
    if config.body_sections and not adopting:
        body_rule = config.fields.get("body")
        if body_rule is not None:
            issue("ambiguous_body", "body", "Choose a body field rule or body sections, not both.")
        else:
            sections = []
            for i, section in enumerate(config.body_sections):
                included, value = resolve(f"body_sections.{i}", section.rule)
                if included and value is not None:
                    if not isinstance(value, str):
                        issue(
                            "invalid_section", f"body_sections.{i}", "Body sections require text."
                        )
                    else:
                        sections.append(f"## {section.title}\n\n{value}")
            if sections:
                page["body"] = "\n\n".join(sections)
                provenance["body"] = {
                    "mode": "resolve",
                    "sections": list(range(len(config.body_sections))),
                }

    if config.operation == "unpublish":
        page["state"] = "DRAFT"
        provenance["state"] = {"mode": "resolve", "origin": "operation:unpublish"}
    elif config.operation in ("unlink", "delete"):
        issue(
            "explicit_operation_review",
            "operation",
            "Review the remote identity and operation-specific authorization before execution.",
        )
    relation_links = []
    for i, rule in enumerate([] if adopting else config.relation_rules):
        if relation_edges is None:
            issue(
                "relation_resolution_required",
                f"relation_rules.{i}",
                "Resolve relation rules against an authorized graph before execution.",
            )
            continue
        resolved = traverse_relations(
            config.sources, relation_edges, rule, relation_pages, relation_external_links
        )
        relation_links.extend(PublicationLink.model_validate(link) for link in resolved["links"])
        issues.extend(CompositionIssue.model_validate(item) for item in resolved["issues"])
        provenance[f"relation_rules.{i}"] = {"visited": resolved["visited"]}
        ignored[f"relation_rules.{i}"] = resolved["candidates"]
    for field, value in page.items():
        if value is None:
            if field != "synonyms":
                issue(
                    "unverified_clear",
                    field,
                    "Null clearing is not a validated API operation; preserve or review an explicit supported replacement.",
                )
            continue
        if field in ("synonyms", "owner_ids"):
            valid = isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)
        else:
            valid = isinstance(value, str)
        if not valid:
            issue(
                "invalid_field_type",
                field,
                "Choose text or a list of nonempty strings appropriate to this field.",
            )
        if field == "state" and value not in ("DRAFT", "PUBLISHED"):
            issue("invalid_state", field, "State requires an explicit DRAFT or PUBLISHED mapping.")
    if isinstance(page.get("display_name"), str) and len(page["display_name"]) > 200:
        issue("title_limit", "display_name", "Display names must contain at most 200 characters.")
    if isinstance(page.get("synonyms"), list) and (
        len(page["synonyms"]) > 50
        or any(isinstance(v, str) and len(v) > 200 for v in page["synonyms"])
    ):
        issue("synonym_limit", "synonyms", "Use at most 50 synonyms, each at most 200 characters.")
    if isinstance(page.get("owner_ids"), list) and (
        len(page["owner_ids"]) != 1
        or any(
            not isinstance(v, str) or not v.isascii() or not v.isdecimal()
            for v in page["owner_ids"]
        )
    ):
        issue(
            "invalid_owner",
            "owner_ids",
            "Selected owner updates require exactly one decimal principal ID.",
        )
    for field in () if adopting else ("display_name", "domain"):
        rule = fields.get(field)
        if rule and rule.mode == "preserve":
            if remote_exists is True:
                continue
            issue(
                "required_field",
                field,
                "A new Page has no remote value to preserve. Resolve a nonempty value or select an existing Page.",
            )
            continue
        if not isinstance(page.get(field), str) or not page[field].strip():
            issue("required_field", field, "Resolve a nonempty value before publication.")
    domain = page.get("domain")
    if isinstance(domain, str) and (
        not domain.startswith("domains/")
        or not domain[8:]
        or "/" in domain[8:]
        or any(c.isspace() for c in domain)
    ):
        issue("invalid_domain", "domain", "Use the full domains/{domain_id} resource name.")
    if not adopting and page.get("domain") and page["domain"] != config.destination.domain:
        issue(
            "destination_mismatch",
            "domain",
            "Review placement: mapped domain differs from the destination domain.",
        )
    links = sorted(
        {
            canonical_hash(link.model_dump()): link
            for link in ([] if adopting else [*config.links, *relation_links])
        }.values(),
        key=lambda link: (link.category, link.target_type, link.target),
    )
    for i, link in enumerate(links):
        if link.asset_scope_id is None:
            issue(
                "missing_link_scope",
                f"links.{i}",
                "Select the target metastore, workspace, or account scope before execution.",
            )
    if sum(link.category == "SOURCE" for link in links) > 1:
        issue("ambiguous_source_link", "links", "Select one authoritative SOURCE link.")
    plan = CompositionPlan(
        page=page,
        update_mask=[] if adopting else sorted(page),
        links=links,
        provenance=provenance,
        ignored_candidates=ignored,
        issues=issues,
        source_versions={key: snapshot.version for key, snapshot in sorted(index.items())},
        config_hash=canonical_hash(config.model_dump(mode="json")),
        plan_hash="",
    ).model_dump(mode="json")
    plan["plan_hash"] = canonical_hash({k: v for k, v in plan.items() if k != "plan_hash"})
    return plan


def group_sources(
    config: PublicationConfig, sources: list[SourceSnapshot]
) -> list[PublicationConfig]:
    """Return explicit per-source or combined groups, without title-based merging.

    Callers review merges/splits by submitting new explicit source selections.
    Missing snapshots stay selected so composition reports them rather than
    silently excluding an item from a batch.
    """
    if config.grouping == "combined":
        return [config.model_copy(deep=True)]
    return [
        config.model_copy(deep=True, update={"sources": [ref.model_copy(deep=True)]})
        for ref in config.sources
    ]


def three_way_diff(baseline: dict, local: dict, remote: dict | None) -> list[dict]:
    """Compare managed fields only; absent local fields preserve unmanaged data.

    remote=None means unknown/unavailable, never deletion. Missing remote fields
    remain distinguishable from explicit null via the presence metadata. This
    proposes review; it never performs adoption or reverse-composes source text.
    """
    result = []
    for field in sorted(set(baseline) | set(local)):
        before = baseline.get(field, _MISSING)
        desired = local.get(field, _MISSING)
        observed = remote.get(field, _MISSING) if remote is not None else _MISSING
        if remote is None:
            status = "unknown"
        elif desired is _MISSING:
            status = "unchanged" if observed == before else "inbound"
        elif desired == observed:
            status = "unchanged"
        elif observed == before:
            status = "outbound"
        elif desired == before:
            status = "inbound"
        else:
            status = "conflict"
        result.append(
            {
                "field": field,
                "baseline": None if before is _MISSING else copy.deepcopy(before),
                "local": None if desired is _MISSING else copy.deepcopy(desired),
                "remote": None if observed is _MISSING else copy.deepcopy(observed),
                "status": status,
                "presence": {
                    "baseline": before is not _MISSING,
                    "local": desired is not _MISSING,
                    "remote": remote is not None and observed is not _MISSING,
                },
            }
        )
    return result


def traverse_relations(
    roots: list[SourceRef],
    edges: list[RelationEdge],
    rule: RelationRule,
    pages: dict[str, PublicationLink] | None = None,
    external_links: dict[str, PublicationLink] | None = None,
) -> dict:
    """Bounded, deterministic BFS over a caller-authorized graph; never discovers or writes.

    Link maps are keyed by SourceRef.key. Only existing Page links or explicitly
    supplied safe external links can be emitted. Missing targets remain omissions
    or blocking review candidates, never implicit recursive Page creation.
    Depth counts edges from roots; max_items bounds non-root visited identities.
    """
    from collections import deque

    pages = pages or {}
    external_links = external_links or {}
    adjacency: dict[str, list[RelationEdge]] = {}
    for edge in edges:
        if edge.predicate in rule.predicates:
            adjacency.setdefault(edge.source.key, []).append(edge)
    for outgoing in adjacency.values():
        outgoing.sort(key=lambda e: (e.target.key, e.predicate))
    seen = {ref.key for ref in roots}
    queue = deque((key, 0) for key in sorted(seen))
    visited: list[str] = []
    candidates: list[dict] = []
    links: dict[str, dict] = {}
    issues: list[dict] = []

    def diagnostic(code: str, identity: str, message: str, blocking: bool) -> None:
        issues.append(
            CompositionIssue(
                code=code, field=identity, message=message, blocking=blocking
            ).model_dump()
        )

    exhausted = False
    while queue and not exhausted:
        source, depth = queue.popleft()
        for edge in adjacency.get(source, []):
            target = edge.target.key
            if target in seen:
                diagnostic(
                    "relation_revisit", target, "Cycle or shared target visited once.", False
                )
                continue
            if depth >= rule.depth:
                diagnostic(
                    "relation_depth_limit",
                    target,
                    "Increase reviewed depth or accept this exclusion.",
                    True,
                )
                continue
            if len(visited) >= rule.max_items:
                diagnostic(
                    "relation_item_limit",
                    target,
                    "Reduce the selected graph or increase the reviewed item bound.",
                    True,
                )
                exhausted = True
                break
            seen.add(target)
            visited.append(target)
            queue.append((target, depth + 1))
            link = pages.get(target)
            if link is not None and link.target_type != "page":
                diagnostic(
                    "invalid_related_page",
                    target,
                    "Existing Page mappings must target a Page.",
                    True,
                )
                continue
            if link is None and rule.missing == "external_url":
                link = external_links.get(target)
                if link is None or link.target_type != "external_url":
                    diagnostic(
                        "missing_external_link",
                        target,
                        "Supply a reviewed HTTPS fallback for the missing Page.",
                        True,
                    )
                    continue
            if link is None:
                if rule.missing == "review_candidate":
                    candidates.append(
                        {
                            "ref": edge.target.model_dump(),
                            "predicate": edge.predicate,
                            "source": edge.source.model_dump(),
                            "requires_review": True,
                        }
                    )
                diagnostic(
                    "missing_related_page",
                    target,
                    "Review the missing Page candidate."
                    if rule.missing == "review_candidate"
                    else "Missing Page explicitly omitted by the relation rule.",
                    rule.missing == "review_candidate",
                )
                continue
            if link.category != "RELATED_ASSETS":
                diagnostic(
                    "invalid_relation_category",
                    target,
                    "Relation links require RELATED_ASSETS.",
                    True,
                )
                continue
            if link.asset_scope_id is None:
                diagnostic(
                    "missing_link_scope",
                    target,
                    "Related links require an explicit target scope.",
                    True,
                )
                continue
            payload = link.model_dump(mode="json")
            links[canonical_hash(payload)] = payload
    return {
        "links": sorted(
            links.values(), key=lambda x: (x["target_type"], x["target"], x["asset_scope_id"])
        ),
        "candidates": candidates,
        "visited": visited,
        "issues": issues,
    }
