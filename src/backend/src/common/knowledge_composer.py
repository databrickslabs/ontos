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


def compose(config: PublicationConfig, sources: list[SourceSnapshot]) -> dict:
    """Resolve reviewed mappings into a deterministic preview and explicit patch mask.

    ``clear`` writes null (or [] for list fields); preserve and omit never enter
    the mask. Missing optional mappings also never clear remote values. Source
    keys use ``entity_type:entity_id.attribute``; nested attributes are traversed
    through dictionaries only. Formats accept literal text and ``{value}`` only.
    """
    config = config.model_copy(deep=True)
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

    fields = _defaults(config, ordered)
    fields.update(config.fields)
    if config.preset != "custom":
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
    if "domain" not in fields:
        fields["domain"] = FieldRule(value=config.destination.domain)
    for field in sorted(fields):
        included, value = resolve(field, fields[field])
        if included:
            page[field] = value
    if config.body_sections:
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

    for field, value in page.items():
        if value is None:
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
    for field in ("display_name", "domain"):
        rule = fields.get(field)
        if rule and rule.mode == "preserve":
            continue
        if not isinstance(page.get(field), str) or not page[field].strip():
            issue("required_field", field, "Resolve a nonempty value before publication.")
    if page.get("domain") and page["domain"] != config.destination.domain:
        issue(
            "destination_mismatch",
            "domain",
            "Review placement: mapped domain differs from the destination domain.",
        )
    links = sorted(
        {canonical_hash(link.model_dump()): link for link in config.links}.values(),
        key=lambda link: (link.category, link.target_type, link.target),
    )
    if sum(link.category == "SOURCE" for link in links) > 1:
        issue("ambiguous_source_link", "links", "Select one authoritative SOURCE link.")
    plan = CompositionPlan(
        page=page,
        update_mask=sorted(page),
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
