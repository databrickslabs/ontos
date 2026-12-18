"""Compile administrator recipes; browser requests may select IDs, never policy.

Persist the declared config, preserving unset fields (``exclude_unset=True``).
Compose the returned expansion, never persist it as the publication override.
``compose_configuration`` additionally binds layer/alias diagnostics to the plan.
This module performs no writes and never loads templates from request payloads.
"""

import json
from dataclasses import dataclass

from pydantic import Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from src.common.knowledge_composer import canonical_hash, compose
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.models.knowledge_publications import (
    BodySection,
    FieldRule,
    NativeField,
    PublicationConfig,
    PublicationModel,
    SourceSnapshot,
)


class PublicationTemplateError(ValueError):
    """Sanitized configuration error suitable for a caller's validation response."""


class _Recipe(PublicationModel):
    fields: dict[NativeField, FieldRule] = Field(default_factory=dict)
    body_sections: list[BodySection] | None = None


class _Policy(PublicationModel):
    knowledge_default_fields: dict[NativeField, FieldRule] = Field(default_factory=dict)
    knowledge_templates: dict[str, _Recipe] = Field(default_factory=dict)


_ROLES = {
    "asset": "asset",
    "data_product": "data_product",
    "data_contract": "data_contract",
    "data_domain": "data_domain",
    "ontology_concept": "ontology_concept",
    "primary_concept": "ontology_concept",
}


@dataclass
class _Compilation:
    config: PublicationConfig
    layers: dict
    aliases: dict
    issues: list


def _load_policy(db) -> _Policy:
    try:
        row = (
            db.query(WorkflowConfigurationDb)
            .filter_by(workflow_id="knowledge_page_sync")
            .one_or_none()
        )
        raw = json.loads(row.configuration) if row is not None else {}
        if not isinstance(raw, dict):
            raise PublicationTemplateError("Publication template settings require an object")
        # Other job settings belong to their own validators; only these two keys
        # are compiler policy. Unknown recipe/field/rule properties are forbidden.
        policy = {}
        for key in _Policy.model_fields:
            if key not in raw:
                continue
            value = json.loads(raw[key]) if isinstance(raw[key], str) else raw[key]
            if not isinstance(value, dict):
                raise PublicationTemplateError("Publication template settings require JSON objects")
            policy[key] = value
        return _Policy.model_validate(policy)
    except (ValueError, TypeError, SQLAlchemyError) as exc:
        raise PublicationTemplateError("Publication template settings are invalid or unavailable") from exc


def _compile(db, config: PublicationConfig) -> _Compilation:
    policy = _load_policy(db)
    if config.template_id is not None and config.template_id not in policy.knowledge_templates:
        raise PublicationTemplateError("Unknown publication template; select an available template")
    recipe = policy.knowledge_templates.get(config.template_id)
    fields = {}
    layers = {}
    for layer, rules in (
        ("workspace_default", policy.knowledge_default_fields),
        ("template", recipe.fields if recipe else {}),
        ("publication", config.fields),
    ):
        for field, rule in rules.items():
            fields[field] = rule.model_copy(deep=True)
            layers[field] = layer

    sections = config.body_sections
    section_layer = "publication"
    if "body_sections" not in config.model_fields_set and recipe and recipe.body_sections is not None:
        sections = recipe.body_sections
        section_layer = "template"
    # A publication's chosen body placement supersedes inherited placement too.
    # Conflicting placements declared at the same layer remain composer issues.
    if "body" in config.fields and section_layer == "template":
        sections = []
    if "body_sections" in config.model_fields_set and "body" not in config.fields:
        fields.pop("body", None)
        layers.pop("body", None)
    sections = [s.model_copy(deep=True) for s in sections]
    aliases = {}
    issues = []

    def resolve_path(path: str, field: str) -> str:
        # Exact SourceRef.key paths take priority, including IDs containing dots.
        if any(path.startswith(ref.key + ".") for ref in config.sources):
            return path
        role, dot, attribute = path.partition(".")
        if not dot or role not in _ROLES:
            return path
        matches = [ref for ref in config.sources if ref.entity_type == _ROLES[role]]
        if len(matches) == 1:
            resolved = f"{matches[0].key}.{attribute}"
            aliases.setdefault(field, {})[path] = resolved
            return resolved
        aliases.setdefault(field, {})[path] = None
        issues.append({
            "code": "unresolved_source_alias",
            "field": field,
            "message": (
                f"Select exactly one {role} source or replace the role alias with an explicit source identity."
            ),
            "blocking": True,
        })
        return path

    def resolve_rule(rule: FieldRule, field: str) -> None:
        if rule.mode != "resolve":
            return
        if rule.source is not None:
            rule.source = resolve_path(rule.source, field)
        rule.fallback = [resolve_path(path, field) for path in rule.fallback]

    for field, rule in fields.items():
        resolve_rule(rule, field)
    for i, section in enumerate(sections):
        field = f"body_sections.{i}"
        layers[field] = section_layer
        resolve_rule(section.rule, field)
    # Copy first: validation, alias expansion, and downstream plan mutation must
    # never mutate declared publication rules or a previously confirmed revision.
    expanded = config.model_copy(deep=True, update={"fields": fields, "body_sections": sections})
    try:
        expanded = PublicationConfig.model_validate(expanded.model_dump(mode="json"))
    except ValidationError as exc:
        raise PublicationTemplateError("Expanded publication configuration is invalid") from exc
    return _Compilation(expanded, layers, aliases, issues)


def compile_configuration(db, config: PublicationConfig) -> PublicationConfig:
    """Merge workspace defaults → named recipe → explicit publication rules.

    Rules replace whole rules, so preserve/omit/clear cannot inherit a stale
    source/value. An explicitly empty body_sections list overrides the recipe.
    Unresolvable aliases remain visible as unresolved paths, never first-wins.
    Use compose_configuration for blocking alias diagnostics and layer evidence.
    """
    return _compile(db, config).config


def available_templates(db) -> list[dict[str, str]]:
    """Expose only validated administrator recipe IDs, never recipe contents."""
    return [{"id": template_id} for template_id in sorted(_load_policy(db).knowledge_templates)]


def compose_configuration(db, config: PublicationConfig, sources: list[SourceSnapshot], **kwargs) -> dict:
    """Compose authorized snapshots with live administrator policy and evidence.

    Callers still own source authorization. Confirmation/execution must compare
    the new plan hash to the immutable reviewed revision, never rewrite it.
    """
    compiled = _compile(db, config)
    plan = compose(compiled.config, sources, **kwargs)
    for field, layer in compiled.layers.items():
        evidence = plan["provenance"].setdefault(field, {})
        evidence["configuration_layer"] = layer
        if layer == "template":
            evidence["template_id"] = config.template_id
        if field in compiled.aliases:
            evidence["source_aliases"] = compiled.aliases[field]
    plan["issues"].extend(compiled.issues)
    plan["plan_hash"] = canonical_hash({k: v for k, v in plan.items() if k != "plan_hash"})
    return plan
