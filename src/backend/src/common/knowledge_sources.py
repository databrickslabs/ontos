"""Authorized, allow-listed publication metadata. Never serialize arbitrary entity payloads."""

import json
from collections import deque
from uuid import UUID

from fastapi import HTTPException

from src.common.asset_access import ensure_asset_readable, user_has_feature
from src.common.features import FeatureAccessLevel
from src.common.knowledge_composer import canonical_hash
from src.common.knowledge_templates import compose_configuration
from src.db_models.assets import AssetDb
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_domains import DataDomain
from src.db_models.data_products import DataProductDb
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.models.knowledge_publications import (
    PublicationLink,
    RelationEdge,
    SourceRef,
    SourceSnapshot,
)

SOURCE_FEATURES = {
    "asset": "assets",
    "data_product": "data-products",
    "data_contract": "data-contracts",
    "ontology_concept": "semantic-models",
    "data_domain": "data-domains",
}
MODELS = {
    "asset": AssetDb,
    "data_product": DataProductDb,
    "data_contract": DataContractDb,
    "data_domain": DataDomain,
}
MAX_SCAN = 1000


def _get(row, key, default=None):
    return row.get(key, default) if isinstance(row, dict) else getattr(row, key, default)


def _project(row, keys):
    return {
        key: value for key in keys if isinstance((value := _get(row, key)), (str, int, bool, float))
    }


def _issue(code, field, blocking=False):
    return {"code": code, "field": field, "message": code.replace("_", " "), "blocking": blocking}


def _eligible(value, depth=0):
    """Apply only an explicitly designated publication-content restriction.

    Default: absent publication classification adds no local eligibility gate;
    caller-owned destination/audience authorization still applies. Dataset PII,
    ordinary security classifications and prose describe the source, not the
    publication content. Accepted declarations are publication_content_classification
    (camelCase also), publication_content.classification, and exact namespaced
    tags publication-content-classification:<value>. Only declared public passes;
    other nonempty declarations require a scoped policy decision, so fail closed.
    No recursive inspection of arbitrary lists, synonyms, examples or free text.
    """
    if not isinstance(value, dict):
        return
    declarations = []
    for key in ("publication_content_classification", "publicationContentClassification"):
        if value.get(key) is not None:
            declarations.append(value[key])
    block = value.get("publication_content")
    if isinstance(block, dict) and block.get("classification") is not None:
        declarations.append(block["classification"])
    tags = value.get("tags", [])
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except json.JSONDecodeError:
            tags = [tags]
    if isinstance(tags, list):
        prefix = "publication-content-classification:"
        for tag in tags:
            if isinstance(tag, str) and tag.casefold().startswith(prefix):
                declarations.append(tag[len(prefix) :])
    for classification in declarations:
        if not isinstance(classification, str) or classification.strip().casefold() != "public":
            raise HTTPException(422, {"code": "publication_content_ineligible"})


async def load_source(request, db, user, ref: SourceRef, *, expand_related=True) -> SourceSnapshot:
    # Asset readers may be product-scoped without the general assets feature.
    if ref.entity_type != "asset" and not user_has_feature(
        request, user, SOURCE_FEATURES[ref.entity_type], FeatureAccessLevel.READ_ONLY
    ):
        raise HTTPException(404, "Source not found")
    issues = []
    relations = []
    if ref.entity_type == "ontology_concept":
        manager = getattr(request.app.state, "semantic_models_manager", None)
        if manager is None:
            raise HTTPException(503, "Concept service unavailable")
        row = manager.get_concept(ref.entity_id)
        if not row:
            raise HTTPException(404, "Source not found")
        _eligible(row)
        description = manager.get_resource_description(ref.entity_id, expand_blank_depth=0)
        if not isinstance(description, dict) or not isinstance(description.get("triples"), list):
            issues.append(_issue("rdf_metadata_unavailable", "relations"))
        else:
            for triple in description["triples"][:MAX_SCAN]:
                predicate = str(triple.get("predicate", ""))
                local = predicate.rsplit("#", 1)[-1].rsplit("/", 1)[-1]
                if triple.get("objectType") == "literal":
                    _eligible({local: triple.get("object")})
            if len(description["triples"]) > MAX_SCAN:
                raise HTTPException(422, {"code": "rdf_metadata_limit"})
        name = row.get("label") or ref.entity_id
        # get_concept exposes its definition as comment, not definition.
        attributes = _project(row, ("status", "version", "concept_type", "source_context"))
        attributes.update(
            preferred_label=name, definition=row.get("comment"), description=row.get("comment")
        )
        attributes["synonyms"] = [v for v in row.get("synonyms", []) if isinstance(v, str)]
        attributes["owners"] = [_project(v, ("user_uri", "role")) for v in row.get("owners", [])]
        for key, predicate in [
            ("parent_concepts", "skos:broader"),
            ("child_concepts", "skos:narrower"),
            ("related_concepts", "skos:related"),
        ]:
            for target in row.get(key, []) or []:
                if isinstance(target, str):
                    relations.append(
                        {
                            "predicate": predicate,
                            "target": {"entity_type": "ontology_concept", "entity_id": target},
                        }
                    )
                else:
                    issues.append(_issue("unsupported_relation_shape", key))
        version = row.get("version") or row.get("updated_at")
    else:
        try:
            # Products, contracts and domains use String primary keys; assets use UUID.
            source_id = UUID(ref.entity_id) if ref.entity_type == "asset" else ref.entity_id
        except ValueError:
            raise HTTPException(404, "Source not found") from None
        row = db.get(MODELS[ref.entity_type], source_id)
        if row is None:
            raise HTTPException(404, "Source not found")
        if ref.entity_type == "asset":
            manager = getattr(request.app.state, "assets_manager", None)
            if manager is None:
                raise HTTPException(503, "Asset service unavailable")
            ensure_asset_readable(request, db, user, manager, source_id)
        elif ref.entity_type == "data_product":
            from src.routes.data_product_routes import _caller_can_read_product

            manager = getattr(request.app.state, "data_products_manager", None)
            if not manager or not _caller_can_read_product(request, db, user, manager, row):
                raise HTTPException(404, "Source not found")
        elif ref.entity_type == "data_contract":
            from src.routes.data_contracts_routes import contract_read_scope

            manager = getattr(request.app.state, "data_contracts_manager", None)
            scope = await contract_read_scope(request, db, user)
            if not manager or not manager.can_read_contract(db, row, **scope):
                raise HTTPException(404, "Source not found")
        _eligible(_get(row, "properties"))
        _eligible(
            {
                "properties": _get(row, "properties"),
                "tags": [
                    v if isinstance(v, str) else _get(v, "name", "")
                    for v in (_get(row, "tags") or [])
                ],
            }
        )
        for prop in _get(row, "custom_properties") or []:
            key = _get(prop, "property")
            if key:
                _eligible({key: _get(prop, "value")})
        name = row.name or ref.entity_id
        attributes = _project(
            row,
            (
                "status",
                "version",
                "owner_team_id",
                "publication_scope",
                "certification_level",
                "deprecation_reason",
            ),
        )
        if ref.entity_type == "data_product":
            description = row.description
            attributes["description"] = _get(description, "purpose")
            attributes["purpose"] = _get(description, "purpose")
            attributes["usage"] = _get(description, "usage")
            attributes["limitations"] = _get(description, "limitations")
            team = _get(row, "team")
            attributes["owners"] = [
                _project(v, ("username", "role", "name")) for v in (_get(team, "members") or [])
            ]
            for direction in ("input_ports", "output_ports"):
                attributes[direction] = []
                for port in _get(row, direction) or []:
                    _eligible({"contains_pii": _get(port, "contains_pii")})
                    item = _project(port, ("name", "version", "description", "status", "port_type"))
                    contract_id = _get(port, "contract_id")
                    if contract_id:
                        relations.append(
                            {
                                "predicate": "ontos:hasContract",
                                "target": {
                                    "entity_type": "data_contract",
                                    "entity_id": contract_id,
                                },
                            }
                        )
                    # Asset identifiers and connection/server configuration require independent asset access.
                    if _get(port, "asset_identifier"):
                        issues.append(
                            _issue("asset_reference_requires_authorized_resolution", direction)
                        )
                    attributes[direction].append(item)
        elif ref.entity_type == "data_contract":
            attributes["description"] = _get(row, "description_purpose")
            attributes.update(
                _project(
                    row, ("description_purpose", "description_usage", "description_limitations")
                )
            )
            attributes["owners"] = [
                _project(v, ("username", "role", "name")) for v in (_get(row, "team") or [])
            ]
            attributes["schema"] = []
            for obj in _get(row, "schema_objects") or []:
                item = _project(obj, ("name", "description", "business_name"))
                item["properties"] = []
                for prop in _get(obj, "properties") or []:
                    _eligible(
                        {"classification": _get(prop, "classification"), "tags": _get(prop, "tags")}
                    )
                    item["properties"].append(
                        _project(
                            prop,
                            (
                                "name",
                                "description",
                                "logical_type",
                                "physical_type",
                                "required",
                                "unique",
                                "primary_key",
                            ),
                        )
                    )
                item["quality"] = [
                    _project(q, ("name", "description", "dimension", "type"))
                    for q in (_get(obj, "quality_checks") or [])
                ]
                attributes["schema"].append(item)
        else:
            attributes["description"] = _get(row, "description")
            if ref.entity_type == "asset":
                attributes.update(_project(row, ("platform", "location")))
                properties = _get(row, "properties") or {}
                if isinstance(properties, dict) and isinstance(
                    properties.get("asset_scope_id"), str
                ):
                    attributes["asset_scope_id"] = properties["asset_scope_id"]
                attributes["asset_type"] = _get(_get(row, "asset_type"), "name")
                issues.append(_issue("asset_target_scope_requires_resolution", "location"))
            else:
                parent = _get(row, "parent_id")
                if parent:
                    relations.append(
                        {
                            "predicate": "skos:broader",
                            "target": {"entity_type": "data_domain", "entity_id": parent},
                        }
                    )
        assignments = (
            db.query(EntityDomainAssociationDb)
            .filter_by(entity_type=ref.entity_type, entity_id=ref.entity_id)
            .all()
        )
        attributes["domains"] = [
            {"entity_id": str(a.domain_id), "is_primary": a.is_primary} for a in assignments
        ]
        if assignments:
            issues.append(_issue("destination_domain_requires_explicit_mapping", "domains"))
        version = str(_get(row, "updated_at") or _get(row, "version") or "")
    if ref.entity_type != "ontology_concept":
        from src.repositories.entity_relationships_repository import entity_relationship_repo

        source_type = {
            "asset": "Asset",
            "data_product": "DataProduct",
            "data_contract": "DataContract",
            "data_domain": "DataDomain",
        }[ref.entity_type]
        type_map = {
            "Asset": "asset",
            "DataProduct": "data_product",
            "DataContract": "data_contract",
            "DataDomain": "data_domain",
            "Concept": "ontology_concept",
        }
        for rel in entity_relationship_repo.get_by_source(
            db, source_type=source_type, source_id=ref.entity_id
        ):
            kind = type_map.get(rel.target_type)
            if kind:
                relations.append(
                    {
                        "predicate": rel.relationship_type,
                        "target": {"entity_type": kind, "entity_id": str(rel.target_id)},
                    }
                )
            else:
                issues.append(_issue("unsupported_relation_target_type", "relations"))
    # Reading source metadata does not establish account-level publication eligibility.
    if attributes.get("owners") or attributes.get("owner_team_id"):
        issues.append(_issue("owner_principal_resolution_required", "owners"))
    authorized_relations = []
    if expand_related:
        for relation in relations[:100]:
            target = SourceRef.model_validate(relation["target"])
            try:
                await load_source(request, db, user, target, expand_related=False)
            except HTTPException as exc:
                if exc.status_code not in (403, 404, 422):
                    raise
                issues.append(_issue("related_source_unavailable_or_ineligible", "relations"))
                continue
            authorized_relations.append(relation)
        if len(relations) > 100:
            issues.append(_issue("relation_source_limit", "relations"))
    attributes["relations"] = authorized_relations
    attributes["_issues"] = issues
    version = canonical_hash(
        {"version": str(version or ""), "attributes": attributes, "name": name}
    )
    return SourceSnapshot(ref=ref, name=str(name), version=version, attributes=attributes)


async def search_sources(request, db, user, query: str, limit: int = 50, offset: int = 0):
    """Bounded global page, including concepts. Preserve existing list response shape.

    Offset is over authorized matches, not database rows. A bounded scan may
    yield fewer matches; use search_sources_page for explicit truncation status.
    """
    return (await search_sources_page(request, db, user, query, limit, offset))["items"]


async def search_sources_page(request, db, user, query: str, limit=50, offset=0):
    if not 1 <= limit <= 100 or not 0 <= offset < MAX_SCAN or len(query) > 200:
        raise HTTPException(422, "Invalid source search bounds")
    refs = []
    # Concepts first prevents non-concept kinds starving neutral concept discovery.
    if user_has_feature(request, user, "semantic-models", FeatureAccessLevel.READ_ONLY):
        manager = getattr(request.app.state, "semantic_models_manager", None)
        if manager is None:
            raise HTTPException(503, "Concept service unavailable")
        for row in manager.search_concepts(text_filter=query, limit=MAX_SCAN):
            refs.append(SourceRef(entity_type="ontology_concept", entity_id=row["value"]))
    for kind, model in MODELS.items():
        if kind != "asset" and not user_has_feature(
            request, user, SOURCE_FEATURES[kind], FeatureAccessLevel.READ_ONLY
        ):
            continue
        # autoescape prevents SQL wildcard searches from broadening literal input.
        rows = (
            db.query(model)
            .filter(model.name.icontains(query, autoescape=True))
            .order_by(model.id)
            .limit(MAX_SCAN)
            .all()
        )
        refs.extend(SourceRef(entity_type=kind, entity_id=str(row.id)) for row in rows)
    items = []
    scanned = 0
    ineligible = False
    eligible = 0
    for ref in refs:
        scanned += 1
        if scanned > MAX_SCAN:
            break
        try:
            snapshot = await load_source(request, db, user, ref)
        except HTTPException as exc:
            if exc.status_code in (403, 404, 422):
                ineligible = ineligible or exc.status_code == 422
                continue
            raise
        if eligible >= offset:
            items.append(snapshot.model_dump(mode="json"))
        eligible += 1
        if len(items) > limit:
            break
    more = len(items) > limit
    search_issues = [_issue("ineligible_sources_excluded", "sources", False)] if ineligible else []
    return {
        "items": items[:limit],
        "next_offset": offset + limit if more else None,
        "issues": search_issues + [_issue("source_search_scan_limit", "sources")]
        if len(refs) >= MAX_SCAN and not more
        else search_issues,
    }


async def compose_authorized_sources(
    request,
    db,
    user,
    config,
    *,
    pages=None,
    external_links=None,
    source_snapshots=None,
    remote_exists=False,
):
    """Load graph nodes through the same read/eligibility gate before pure planning."""
    if config.relation_rules and pages is None:
        from src.db_models.knowledge_publications import KnowledgePublicationDb
        from src.repositories.knowledge_publications_repository import knowledge_publications_repo

        # A title never identifies a canonical Page. Only a unique, persisted,
        # published single-source binding supplies a relation link automatically.
        candidates = {}
        records = (
            db.query(KnowledgePublicationDb)
            .filter_by(
                account_id=config.destination.account_id,
                created_by=user.email,
            )
            .filter(KnowledgePublicationDb.remote_name.isnot(None))
            .limit(MAX_SCAN)
            .all()
        )
        for record in records:
            if (record.baseline or {}).get("state") != "PUBLISHED":
                continue
            revision = knowledge_publications_repo.revision(db, record)
            refs = revision.config.get("sources", [])
            if len(refs) != 1:
                continue
            ref = SourceRef.model_validate(refs[0])
            candidates.setdefault(ref.key, []).append(
                PublicationLink(
                    category="RELATED_ASSETS",
                    target_type="page",
                    target=record.remote_name.removeprefix("pages/"),
                    asset_scope_id=config.destination.account_id,
                )
            )
        pages = {key: links[0] for key, links in candidates.items() if len(links) == 1}
    snapshots = (
        source_snapshots
        if source_snapshots is not None
        else [await load_source(request, db, user, ref) for ref in config.sources]
    )
    graph = []
    versions = {s.ref.key: s.version for s in snapshots}
    issues = [i for s in snapshots for i in s.attributes.get("_issues", [])]
    seen = {s.ref.key for s in snapshots}
    queue = deque((s, 0) for s in snapshots)
    max_depth = max((r.depth for r in config.relation_rules), default=0)
    max_items = min(sum(r.max_items for r in config.relation_rules), MAX_SCAN)
    predicates = {p for r in config.relation_rules for p in r.predicates}
    while queue:
        snapshot, depth = queue.popleft()
        if snapshot.ref.entity_type == "ontology_concept" and predicates:
            manager = request.app.state.semantic_models_manager
            resource = manager.get_resource_description(
                snapshot.ref.entity_id, expand_blank_depth=0
            )
            if isinstance(resource, dict) and isinstance(resource.get("triples"), list):
                prefixes = {
                    "skos:": "http://www.w3.org/2004/02/skos/core#",
                    "owl:": "http://www.w3.org/2002/07/owl#",
                }
                allowed = {}
                for predicate in predicates:
                    expanded = predicate
                    for prefix, namespace in prefixes.items():
                        if predicate.startswith(prefix):
                            expanded = namespace + predicate[len(prefix) :]
                    allowed[expanded] = predicate
                for triple in resource["triples"][:MAX_SCAN]:
                    predicate = allowed.get(triple.get("predicate"))
                    if predicate and triple.get("objectType") == "uri":
                        target = SourceRef(
                            entity_type="ontology_concept", entity_id=triple["object"]
                        )
                        try:
                            await load_source(request, db, user, target, expand_related=False)
                        except HTTPException as exc:
                            if exc.status_code not in (403, 404, 422):
                                raise
                            issues.append(
                                _issue(
                                    "related_source_unavailable_or_ineligible", "relations", True
                                )
                            )
                            continue
                        relation = {"predicate": predicate, "target": target.model_dump()}
                        if relation not in snapshot.attributes["relations"]:
                            snapshot.attributes["relations"].append(relation)
        for relation in snapshot.attributes.get("relations", []):
            if relation["predicate"] not in predicates:
                continue
            target = SourceRef.model_validate(relation["target"])
            graph.append(
                RelationEdge(source=snapshot.ref, target=target, predicate=relation["predicate"])
            )
            if target.key in seen or depth >= max_depth:
                continue
            if len(seen) - len(config.sources) >= max_items:
                issues.append(_issue("relation_source_limit", "relations", True))
                continue
            related = await load_source(request, db, user, target)
            seen.add(target.key)
            versions[target.key] = related.version
            issues.extend(related.attributes.get("_issues", []))
            queue.append((related, depth + 1))
    plan = compose_configuration(
        db,
        config,
        snapshots,
        remote_exists=remote_exists,
        relation_edges=graph,
        relation_pages=pages,
        relation_external_links=external_links,
    )
    plan["issues"].extend(issues)
    plan["source_versions"].update(versions)
    plan["plan_hash"] = canonical_hash({k: v for k, v in plan.items() if k != "plan_hash"})
    return plan
