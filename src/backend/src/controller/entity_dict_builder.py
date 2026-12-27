"""Build enriched entity dictionaries for compliance DSL evaluation.

Produces a flat dict with raw entity fields + computed relationship/governance
counts so that maturity gate rules can use simple assertions like
``obj.business_term_count > 0`` or ``obj.certification_level >= 2``.

The same dict is what a workflow rule sees (``workflow_executor._rule_object``)
and what a compliance run sees for data products and data contracts
(``AppEntityLoader``). The ``build_*_dicts`` functions build many entities with
one query per kind of data, so a run over many entities doesn't query per entity.
"""
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session, selectinload
from sqlalchemy import func, and_, or_

from src.common.api_errors import CodedValueError
from src.common.ontology_type_names import canonical_type_name
from src.common.logging import get_logger
from src.common.uc_table_columns import table_column_fields
from src.models.assets import METRIC_VIEW_ASSET_TYPE

logger = get_logger(__name__)

# Asset types that maturity levels with entity type ``Asset`` apply to.
MATURITY_ASSET_TYPES = ("Table", "View", METRIC_VIEW_ASSET_TYPE)

# Fields that come from the Unity Catalog table an asset points to. Absent from
# the dict when the asset isn't UC-backed or its table can't be read.
UC_TABLE_FIELDS = frozenset(table_column_fields(None))

# ``uc_table_status`` values (``None`` = the asset doesn't point to a UC table).
UC_TABLE_READ = "read"
UC_TABLE_CLIENT_UNAVAILABLE = "client_unavailable"
# Not found, or not readable by the app: one status, so the stored result doesn't tell
# anyone whether the table exists
UC_TABLE_UNREADABLE = "unreadable"
UC_TABLE_READ_FAILED = "read_failed"
# The reader's token was refused (expired or revoked): reported like ``unreadable``, but
# a bulk evaluation stops on it instead of reading the remaining tables
UC_TABLE_UNAUTHENTICATED = "unauthenticated"
# Key of each gate result of a stored asset snapshot: the UC table it was evaluated
# against (null for none)
SNAPSHOT_UC_TABLE_KEY = "uc_table_name"
# ``snapshot_uc_table`` result for gate results that can't be parsed
SNAPSHOT_UC_TABLE_UNKNOWN = object()

_UC_PLATFORMS = {"databricks", "unity catalog", "unity_catalog"}
_UC_NAME_PART = re.compile(r"^[^./:\s][^./:]*$")


class UnsupportedMaturityAssetTypeError(CodedValueError):
    """Maturity is evaluated only for table and view assets."""

    code = "maturity_asset_type_unsupported"




# Loader entity types (the MATCH types of compliance rules) and the entity_type their
# semantic links are stored under. The review type has no links (a review covers many
# assets), so it has no entry and its run dict has no concept fields.
CONCEPT_LINK_TYPES = {
    'data_product': 'data_product',
    'data_contract': 'data_contract',
    'domain': 'data_domain',
}


def build_data_product_dict(db: Session, product_id: str) -> Optional[Dict[str, Any]]:
    """Build an enriched dict for a DataProduct."""
    return build_data_product_dicts(db, [product_id]).get(str(product_id))


def build_data_product_dicts(db: Session, product_ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    """Enriched dicts for many DataProducts, keyed by id. Ids that don't exist are left out."""
    from src.db_models.data_products import DataProductDb
    products = _rows_by_id(db, DataProductDb, product_ids)
    if not products:
        return {}
    common = _common_fields(
        db, 'DataProduct', [(pid, p.owner_team_id) for pid, p in products.items()],
    )

    result: Dict[str, Dict[str, Any]] = {}
    for product_id, product in products.items():
        base = _extract_base_fields(product)
        base.update(common[product_id])
        base["entity_type"] = "DataProduct"
        base["type"] = "data_product"
        base["owner"] = product.owner_team_id

        # Description fields. ``description`` is the purpose text, as compliance rules read it.
        desc = product.description
        base["description"] = desc.purpose if desc else None
        base["has_description"] = bool(desc and (desc.purpose or desc.usage))
        base["has_purpose"] = bool(desc and desc.purpose)
        base["has_usage"] = bool(desc and desc.usage)

        # Owner
        base["has_owner"] = bool(product.owner_team_id)

        # Output ports / contracts
        output_ports = product.output_ports or []
        base["output_port_count"] = len(output_ports)
        contract_count = sum(
            len(getattr(op, "input_contracts", None) or [])
            for op in output_ports
        )
        base["contract_count"] = contract_count
        # Output ports linked to a data contract (OutputPortDb.contract_id): the output contracts.
        # ``contract_count`` above counts the input contracts the ports are built from.
        base["output_port_contract_count"] = sum(1 for op in output_ports if op.contract_id)
        base["has_contract"] = base["output_port_contract_count"] > 0

        # Certification
        base["certification_level"] = product.certification_level or 0
        base["inherited_certification_level"] = product.inherited_certification_level or 0
        base["is_certified"] = bool(product.certification_level)
        base["effective_certification"] = max(
            product.certification_level or 0,
            product.inherited_certification_level or 0,
        )

        # Publication
        pub_scope = getattr(product, "publication_scope", "none") or "none"
        base["publication_scope"] = pub_scope
        base["is_published"] = pub_scope != "none"

        result[product_id] = base

    _add_relationship_fields(db, result, "DataProduct")
    return result


def build_data_contract_dict(db: Session, contract_id: str) -> Optional[Dict[str, Any]]:
    """Build an enriched dict for a DataContract."""
    return build_data_contract_dicts(db, [contract_id]).get(str(contract_id))


def build_data_contract_dicts(db: Session, contract_ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    """Enriched dicts for many DataContracts, keyed by id. Ids that don't exist are left out."""
    from src.db_models.data_contracts import DataContractDb
    contracts = _rows_by_id(
        db, DataContractDb, contract_ids, options=[selectinload(DataContractDb.schema_objects)],
    )
    if not contracts:
        return {}
    common = _common_fields(
        db, 'DataContract', [(cid, c.owner_team_id) for cid, c in contracts.items()],
    )

    result: Dict[str, Dict[str, Any]] = {}
    for contract_id, contract in contracts.items():
        base = _extract_base_fields(contract)
        base.update(common[contract_id])
        base["entity_type"] = "DataContract"
        base["type"] = "data_contract"
        base["owner"] = contract.owner_team_id
        base["description"] = contract.description_purpose

        # Description
        base["has_description"] = bool(contract.description_purpose or contract.description_usage)
        base["has_purpose"] = bool(contract.description_purpose)

        # Owner
        base["has_owner"] = bool(contract.owner_team_id)

        # Certification
        base["certification_level"] = contract.certification_level or 0
        base["inherited_certification_level"] = contract.inherited_certification_level or 0
        base["is_certified"] = bool(contract.certification_level)
        base["effective_certification"] = max(
            contract.certification_level or 0,
            contract.inherited_certification_level or 0,
        )

        # Publication
        pub_scope = getattr(contract, "publication_scope", "none") or "none"
        base["publication_scope"] = pub_scope
        base["is_published"] = pub_scope != "none"

        # Schema objects count
        schema_objs = getattr(contract, "schema_objects", None) or []
        base["schema_object_count"] = len(schema_objs) if hasattr(schema_objs, '__len__') else 0

        result[contract_id] = base

    _add_relationship_fields(db, result, "DataContract")
    return result


def build_authority_relation_dict(db: Session, relation_id: str) -> Optional[Dict[str, Any]]:
    """Build an enriched dict for an Authority Relation (ARF).

    Exposes the fields the ARF maturity gates assert on: object resolution,
    evidence binding, DNA-Coefficient measurement + ceiling, and N-functional
    affirmation completeness.
    """
    from src.db_models.authority_resolution import AuthorityRelationDb, AuthorityAffirmationDb
    relation = db.get(AuthorityRelationDb, relation_id)
    if not relation:
        return None

    base = _extract_base_fields(relation)
    base["entity_type"] = "AuthorityRelation"

    # Object resolution
    base["has_object"] = bool(relation.object_id)

    # Evidence (ARF 1.2.0 slice 4): the AR declares a slice of the shared ADM schema.
    slice_codes = (relation.evidence_slice or {}).get("action_codes") or []
    base["evidence_source_count"] = 1 if slice_codes else 0
    base["has_evidence"] = bool(slice_codes)

    # DNA-Coefficient (divergence; 0.0 = best). Measured = a run has landed.
    base["dna_measured"] = relation.dna_magnitude is not None
    ceiling = relation.dna_max_threshold if relation.dna_max_threshold is not None else 0.3
    base["dna_within_ceiling"] = relation.dna_magnitude is not None and relation.dna_magnitude <= ceiling

    # N-functional affirmation: every required approver has affirmed.
    affs = (
        db.query(AuthorityAffirmationDb)
        .filter(AuthorityAffirmationDb.relation_id == relation_id)
        .all()
    )
    required_approvers = [a for a in affs if a.required and getattr(a, "is_approver", True)]
    base["affirmer_count"] = sum(1 for a in affs if getattr(a, "is_approver", True))
    base["reviewer_count"] = sum(1 for a in affs if getattr(a, "is_reviewer", False))
    # The manager's check: an affirmation of an earlier definition does not count (review #5).
    from src.controller.authority_resolution_manager import AuthorityResolutionManager
    from src.common.authority_resolution_dna import AFFIRMATION_FUNCTIONS
    manager = AuthorityResolutionManager()
    current_hash = manager.definition_hash(db, relation)
    fully, functions = manager.approval_state(db, relation_id, current_hash=current_hash)
    base["fully_affirmed"] = fully
    # Level four's own input: an affirmer of each function. Kept apart from fully_affirmed, which
    # is the approval gate (the L2 policy reads it).
    base["affirmation_functions"] = functions
    base["functions_covered"] = set(AFFIRMATION_FUNCTIONS) <= set(functions)
    base["is_active"] = relation.status == "active"

    # ARF 1.2.0: the cited policy reference's validity, for Compliance and Maturity
    # checks (policy_ref.cited / valid_from / valid_to / expired), computed now.
    from src.controller.authority_policy_manager import AuthorityPolicyManager
    base["policy_ref"] = AuthorityPolicyManager().policy_ref(db, relation)

    return base


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# The entity type tag assignments, quality items, semantic links and domain
# assignments are stored under (the tags API, ``QualityManager``), by the entity
# type relationships use
_ASSOCIATION_ENTITY_TYPES = {
    "DataProduct": "data_product",
    "DataContract": "data_contract",
    "Asset": "asset",
}


def _rows_by_id(db: Session, model, ids: Iterable[Any], options=()) -> Dict[str, Any]:
    """The rows of ``model`` with these ids, keyed by id (one query; none for no ids)."""
    keys = list(dict.fromkeys(str(i) for i in ids))
    if not keys:
        return {}
    query = db.query(model)
    for option in options:
        query = query.options(option)
    return {str(row.id): row for row in query.filter(model.id.in_(keys)).all()}


def _extract_base_fields(db_obj) -> Dict[str, Any]:
    """Extract common scalar fields from a SQLAlchemy model."""
    d: Dict[str, Any] = {}
    for col in db_obj.__table__.columns:
        val = getattr(db_obj, col.name, None)
        d[col.name] = val
    return d


def _common_fields(db: Session, kind: str, owners: List[tuple]) -> Dict[str, Dict[str, Any]]:
    """The fields products and contracts share, per id: tags, quality, links, domain, owner team.

    ``owners`` is ``[(id, owner_team_id)]``. Each lookup is one query for all ids.
    """
    from src.repositories.tags_repository import entity_tag_repo
    from src.repositories.entity_domain_association_repository import entity_domain_repo
    from src.common.compliance_entities import tag_values, tags_load_error

    entity_type = _ASSOCIATION_ENTITY_TYPES[kind]
    ids = [entity_id for entity_id, _ in owners]
    out: Dict[str, Dict[str, Any]] = {entity_id: {} for entity_id in ids}

    # Tags (the values as compliance rules read them). A failed lookup is the
    # coded error of a compliance run, as AppEntityLoader raises it.
    try:
        with db.begin_nested():
            assigned_tags = entity_tag_repo.get_assigned_tags_for_entities(
                db, entity_ids=ids, entity_type=entity_type,
            )
    except Exception as e:
        raise tags_load_error(entity_type) from e
    for entity_id in ids:
        assigned = assigned_tags.get(entity_id, [])
        out[entity_id]["tags"] = tag_values(assigned)
        out[entity_id]["tag_count"] = len(assigned)
        out[entity_id]["has_tags"] = bool(assigned)

    # Quality items
    out_quality = _quality_counts(db, entity_type, ids)
    for entity_id in ids:
        count = out_quality.get(entity_id, 0)
        out[entity_id]["quality_check_count"] = count
        out[entity_id]["has_quality_checks"] = count > 0

    # Relationship counts are added after the dicts exist (_add_relationship_fields)

    # Semantic links
    concepts = concept_fields_by_entity(db, entity_type, ids)
    for entity_id in ids:
        out[entity_id].update(concepts[entity_id])

    # Domain: the primary domain, by name and by id
    domains = entity_domain_repo.get_domains_for_entities(
        db, entity_type=entity_type, entity_ids=ids,
    )
    for entity_id in ids:
        primary = next((a for a in domains.get(entity_id, []) if a.is_primary), None)
        out[entity_id]["domain"] = primary.domain_name if primary else None
        out[entity_id]["domain_name"] = primary.domain_name if primary else None
        out[entity_id]["domain_id"] = primary.domain_id if primary else None

    # Owner team: name and the emails of its user members
    owner_ids = {owner for _, owner in owners if owner}
    team_names, team_emails = _team_owner_fields(db, owner_ids)
    for entity_id, owner_team_id in owners:
        out[entity_id]["owner_team_name"] = team_names.get(owner_team_id)
        out[entity_id]["owner_emails"] = team_emails.get(owner_team_id, [])
    return out


def _quality_counts(db: Session, entity_type: str, ids: List[str]) -> Dict[str, int]:
    """Quality item counts per entity id (empty when the count can't be read)."""
    if not ids:
        return {}
    try:
        from src.db_models.quality import QualityItemDb
        # In a savepoint: a failed query must not abort the transaction the
        # lookups after it run in
        with db.begin_nested():
            rows = (
                db.query(QualityItemDb.entity_id, func.count(QualityItemDb.id))
                .filter(
                    and_(
                        QualityItemDb.entity_type == entity_type,
                        QualityItemDb.entity_id.in_(ids),
                    )
                )
                .group_by(QualityItemDb.entity_id)
                .all()
            )
        return {entity_id: count for entity_id, count in rows}
    except Exception:
        return {}


def _team_owner_fields(db: Session, team_ids: set):
    """(team name by id, sorted user emails by team id) for the owner teams."""
    if not team_ids:
        return {}, {}
    from src.db_models.teams import TeamDb, TeamMemberDb
    names = {
        team_id: name
        for team_id, name in db.query(TeamDb.id, TeamDb.name).filter(TeamDb.id.in_(team_ids)).all()
    }
    emails: Dict[str, set] = {}
    members = (
        db.query(TeamMemberDb.team_id, TeamMemberDb.member_identifier)
        .filter(TeamMemberDb.team_id.in_(team_ids), TeamMemberDb.member_type == "user")
        .all()
    )
    for team_id, email in members:
        emails.setdefault(team_id, set()).add(email)
    return names, {team_id: sorted(addresses) for team_id, addresses in emails.items()}


def concept_fields(links: List[Any]) -> Dict[str, Any]:
    """The concept fields of one entity, from its semantic link rows."""
    concepts = [{'iri': link.iri, 'label': link.label} for link in links]
    return {
        'concepts': concepts,
        'concept_iris': [c['iri'] for c in concepts],
        'concept_labels': [c['label'] for c in concepts if c['label']],
        'concept_count': len(concepts),
        'has_concepts': bool(concepts),
    }


def concept_fields_by_entity(db: Session, loader_type: str, entity_ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    """Concept fields for many entities of one loader type, in one query.

    ``loader_type`` is a key of CONCEPT_LINK_TYPES (``data_product``, ``data_contract``,
    ``domain``). Every id gets an entry, with no concepts when it has no links.
    """
    from src.repositories.semantic_links_repository import entity_semantic_links_repo

    ids = list(dict.fromkeys(str(i) for i in entity_ids))
    link_type = CONCEPT_LINK_TYPES[loader_type]
    links_by_id: Dict[str, List[Any]] = {i: [] for i in ids}
    for link in entity_semantic_links_repo.list_for_entities(db, ids, link_type):
        links_by_id.setdefault(link.entity_id, []).append(link)
    return {
        entity_id: concept_fields(sorted(links, key=lambda l: ((l.label or l.iri), l.iri)))
        for entity_id, links in links_by_id.items()
    }


def _related_rows(db: Session, type_name: str, ids: Iterable[str]) -> Dict[str, List[Any]]:
    """Relationship rows touching each id of one type, in one query.

    A row counts for an id when its source or its target is that id, as a row of
    that type (a row linking the id to itself counts once).
    """
    from src.db_models.entity_relationships import EntityRelationshipDb

    wanted = set(ids)
    rows_by_id: Dict[str, List[Any]] = {i: [] for i in wanted}
    if not wanted:
        return rows_by_id
    rels = (
        db.query(EntityRelationshipDb)
        .filter(
            or_(
                and_(EntityRelationshipDb.source_type == type_name,
                     EntityRelationshipDb.source_id.in_(wanted)),
                and_(EntityRelationshipDb.target_type == type_name,
                     EntityRelationshipDb.target_id.in_(wanted)),
            )
        )
        .all()
    )
    for r in rels:
        matched = set()
        if r.source_type == type_name and r.source_id in wanted:
            matched.add(r.source_id)
        if r.target_type == type_name and r.target_id in wanted:
            matched.add(r.target_id)
        for entity_id in matched:
            rows_by_id[entity_id].append(r)
    return rows_by_id


def concept_iris_for(db: Session, entity_type: str, entity_id: str, rels) -> set:
    """Concept IRIs an entity is linked to, from both stores, each concept once (#970).

    ``rels`` are the entity's relationship rows; only its outgoing hasSemanticConcept
    rows count. A concept linked in both stores appears once.
    """
    from src.db_models.semantic_links import EntitySemanticLinkDb

    iris = {r.target_id for r in rels
            if r.relationship_type == "hasSemanticConcept" and r.source_id == entity_id}
    semantic_type = _ASSOCIATION_ENTITY_TYPES.get(entity_type)
    if semantic_type:
        iris |= {link.iri for link in db.query(EntitySemanticLinkDb).filter(
            EntitySemanticLinkDb.entity_id == entity_id,
            EntitySemanticLinkDb.entity_type == semantic_type,
        ).all()}
    return iris


def _add_relationship_fields(db: Session, result: Dict[str, Dict[str, Any]], entity_type: str) -> None:
    """Count relationships by type and add to each dict of ``result`` (keyed by id)."""
    canonical = canonical_type_name(entity_type)
    rels_by_id = _related_rows(db, canonical, result.keys())

    # Logical attribute mappings (via datasets): the datasets each entity has
    dataset_ids = {
        r.target_id
        for entity_id in result
        for r in rels_by_id[entity_id]
        if r.source_id == entity_id and r.relationship_type == "hasDataset"
    }
    datasets_rels = _related_rows(db, "Dataset", dataset_ids)

    for entity_id, d in result.items():
        rels = rels_by_id[entity_id]
        outgoing = [r for r in rels if r.source_id == entity_id]
        incoming = [r for r in rels if r.target_id == entity_id]

        d["relationship_count"] = len(rels)

        # Specific relationship counts
        d["dataset_count"] = sum(1 for r in outgoing if r.relationship_type == "hasDataset")
        # Concept links (#970): semantic links are the store, hasSemanticConcept rows still count
        # until they are migrated. The key keeps its old name because stored gate rules use it.
        # Legacy hasTerm / relatesTo rows (BusinessTerm left the ontology) keep their score.
        # ``concept_iris`` is the batch read of the semantic links (_common_fields), so no query here.
        concepts = set(d.get("concept_iris") or ()) | {
            r.target_id for r in outgoing if r.relationship_type == "hasSemanticConcept"
        }
        d["business_term_count"] = (
            len(concepts) +
            sum(1 for r in outgoing if r.relationship_type == "hasTerm") +
            sum(1 for r in incoming if r.relationship_type in ("relatesTo", "hasTerm"))
        )
        d["upstream_system_count"] = sum(
            1 for r in outgoing if r.relationship_type == "deployedOnSystem"
        )
        d["upstream_product_count"] = sum(
            1 for r in outgoing if r.relationship_type == "dependsOn"
        )
        d["delivery_channel_count"] = sum(
            1 for r in outgoing if r.relationship_type == "exposes"
        )
        d["has_business_terms"] = d["business_term_count"] > 0
        d["has_upstream_lineage"] = (d["upstream_system_count"] + d["upstream_product_count"]) > 0
        d["has_delivery_channels"] = d["delivery_channel_count"] > 0

        logical_attr_count = 0
        for dr in [r for r in outgoing if r.relationship_type == "hasDataset"]:
            for dsr in datasets_rels.get(dr.target_id, []):
                if dsr.relationship_type == "implementedBy" and dsr.source_type == "LogicalAttribute":
                    logical_attr_count += 1
        d["logical_attribute_mapping_count"] = logical_attr_count
        d["has_logical_attribute_mappings"] = logical_attr_count > 0


def build_asset_dict(
    db: Session,
    asset_id: str,
    *,
    get_workspace_client: Optional[Callable[[], Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Build an enriched dict for a table or view asset.

    Ontos fields: owners (``business_owners``), domains, status, certification
    and its dates, custom properties (``properties`` plus one ``prop_<key>``
    per top-level key, because rules read one level: ``obj.prop_tier``),
    linked business terms (``hasTerm`` relationships) and concept links,
    tags and quality items. Missing text fields (description, owner, domain,
    ``certified_by``, ...) are ``''``, not null, so ``!= ''`` gates fail on them;
    dates stay null and are tested with ``has_certified_at`` /
    ``has_certification_expires_at``.

    When the asset points to a Unity Catalog table (platform Databricks and a
    ``catalog.schema.table`` location) the table is read with one
    ``tables.get`` and ``table_column_fields`` is merged in. If it can't be
    read, those fields stay absent and ``uc_table_status`` says why (a code,
    never the exception text).

    Raises ``UnsupportedMaturityAssetTypeError`` for asset types other than
    tables and views.
    """
    from src.db_models.assets import AssetDb

    try:
        asset_uuid = uuid.UUID(str(asset_id))
    except ValueError:
        return None
    asset = db.get(AssetDb, asset_uuid)
    if not asset:
        return None

    asset_type = asset.asset_type.name if asset.asset_type else None
    if asset_type not in MATURITY_ASSET_TYPES:
        raise UnsupportedMaturityAssetTypeError(
            f"Maturity levels apply to table and view assets, not to {asset_type!r} assets.",
            assetType=asset_type,
        )

    entity_id = str(asset.id)
    base = _extract_base_fields(asset)
    base["id"] = entity_id
    base["asset_type_id"] = str(asset.asset_type_id) if asset.asset_type_id else None
    base["entity_type"] = "Asset"
    base["asset_type"] = asset_type
    base["has_description"] = bool(asset.description and asset.description.strip())
    # Missing strings are '' not null: in the DSL ``None != ''`` is true, so a gate
    # like ``obj.owner != ''`` would pass for an asset without an owner.
    for key in _nullable_string_columns(AssetDb):
        base[key] = base.get(key) or ""
    # Dates stay null (or a datetime); gates test their presence with ``has_<date>``
    base["has_certified_at"] = asset.certified_at is not None
    base["has_certification_expires_at"] = asset.certification_expires_at is not None

    _add_asset_owners(db, base, entity_id)
    _add_asset_domains(db, base, entity_id)
    _add_asset_certification(base, asset)
    _add_asset_properties(base, asset.properties)

    # Relationships are stored with the asset type name (``Table``/``View``)
    rels = _relationships_of(db, asset_type, entity_id)
    base["relationship_count"] = len(rels)
    # Concept links (#970) count like the DataProduct/DataContract gate: each concept once
    # across both stores, plus the legacy hasTerm/relatesTo rows of archived terms.
    base["business_term_count"] = (
        len(concept_iris_for(db, "Asset", entity_id, rels)) + _business_term_count(rels, entity_id)
    )
    base["has_business_terms"] = base["business_term_count"] > 0
    _add_semantic_link_count(db, base, "asset", entity_id)

    _add_tags(db, base, entity_id, "asset")
    # Quick tags (the asset's own list) are tags without a value; an assigned tag
    # of the same name wins, and only the ones added here are counted on top.
    quick_tags = asset.tags if isinstance(asset.tags, list) else []
    for name in quick_tags:
        if isinstance(name, str) and name not in base["tags"]:
            base["tags"][name] = True
            base["tag_count"] += 1
    base["has_tags"] = base["tag_count"] > 0
    _add_quality_check_count(db, base, "asset", entity_id)

    _add_uc_table_fields(base, asset, get_workspace_client)
    return base


def uc_table_name(platform: Optional[str], location: Optional[str]) -> Optional[str]:
    """The ``catalog.schema.table`` name an asset points to, or None."""
    if (platform or "").strip().lower() not in _UC_PLATFORMS or not location:
        return None
    parts = location.strip().split(".")
    if len(parts) != 3 or not all(_UC_NAME_PART.match(p) for p in parts):
        return None
    return ".".join(parts)


def _uc_read_status(error: Exception) -> str:
    from databricks.sdk.errors import NotFound, PermissionDenied, Unauthenticated

    if isinstance(error, Unauthenticated):
        return UC_TABLE_UNAUTHENTICATED
    if isinstance(error, (NotFound, PermissionDenied)):
        return UC_TABLE_UNREADABLE
    return UC_TABLE_READ_FAILED


def _add_uc_table_fields(
    d: Dict[str, Any], asset, get_workspace_client: Optional[Callable[[], Any]],
) -> None:
    """Merge the UC table's column fields, or record why they are absent."""
    _add_uc_table_fields_of(d, uc_table_name(asset.platform, asset.location),
                            get_workspace_client)


def _add_uc_table_fields_of(
    d: Dict[str, Any], full_name: Optional[str],
    get_workspace_client: Optional[Callable[[], Any]],
) -> None:
    """Merge the column fields of the UC table ``full_name`` (None: no table)."""
    d["uc_table_name"] = full_name
    d["uc_table_status"] = None
    d["uc_fields_available"] = False
    if not full_name:
        return

    ws = None
    if get_workspace_client is not None:
        try:
            ws = get_workspace_client()
        except Exception:
            logger.warning("Workspace client unavailable for asset %s", d.get("id"),
                           exc_info=True)
    if ws is None:
        d["uc_table_status"] = UC_TABLE_CLIENT_UNAVAILABLE
        return

    try:
        table = ws.tables.get(full_name=full_name)
    except Exception as e:
        d["uc_table_status"] = _uc_read_status(e)
        logger.warning("Could not read UC table %s for asset %s: %s",
                       full_name, d.get("id"), type(e).__name__)
        return

    d.update(table_column_fields(table))
    d["uc_table_status"] = UC_TABLE_READ
    d["uc_fields_available"] = True


def uc_table_readable(asset, get_workspace_client: Optional[Callable[[], Any]]) -> bool:
    """Whether this client reads the UC table the asset points to (True without one).

    The read a maturity evaluation makes, so a stored result is shown to exactly
    the readers an evaluation would show it to. Fails closed: no client, a refused
    read or any other read error is False.
    """
    return uc_table_name_readable(
        uc_table_name(asset.platform, asset.location), get_workspace_client,
        asset_id=str(asset.id),
    )


def uc_table_name_readable(
    full_name: Optional[str], get_workspace_client: Optional[Callable[[], Any]],
    *, asset_id: Optional[str] = None,
) -> bool:
    """Whether this client reads the UC table ``full_name`` (True for None).

    Same read and same fail-closed rule as ``uc_table_readable``, for a table
    that a stored snapshot was evaluated against.
    """
    d: Dict[str, Any] = {"id": asset_id}
    _add_uc_table_fields_of(d, full_name, get_workspace_client)
    return d["uc_table_name"] is None or d["uc_table_status"] == UC_TABLE_READ


def snapshot_uc_table(gate_results_json: Optional[str], current: Optional[str]) -> Any:
    """The UC table a stored asset snapshot was evaluated against.

    Read from its gate results; a snapshot whose gate results don't record it
    (no gates) falls back to ``current``, the table the asset points to now.
    Gate results that can't be parsed give ``SNAPSHOT_UC_TABLE_UNKNOWN``.
    """
    try:
        gates = json.loads(gate_results_json) if gate_results_json else []
    except (TypeError, ValueError):
        return SNAPSHOT_UC_TABLE_UNKNOWN
    if not isinstance(gates, list):
        return SNAPSHOT_UC_TABLE_UNKNOWN
    for gate in gates:
        if isinstance(gate, dict) and SNAPSHOT_UC_TABLE_KEY in gate:
            table = gate[SNAPSHOT_UC_TABLE_KEY]
            return table if table is None or isinstance(table, str) else SNAPSHOT_UC_TABLE_UNKNOWN
    return current


def _add_asset_owners(db: Session, d: Dict[str, Any], asset_id: str) -> None:
    from src.db_models.business_owners import BusinessOwnerDb

    rows = (
        db.query(BusinessOwnerDb.user_email)
        .filter(
            BusinessOwnerDb.object_type == "asset",
            BusinessOwnerDb.object_id == asset_id,
            BusinessOwnerDb.is_active.is_(True),
        )
        .order_by(BusinessOwnerDb.assigned_at)
        .all()
    )
    owners: List[str] = list(dict.fromkeys(r.user_email for r in rows if r.user_email))
    d["owners"] = owners
    d["owner"] = owners[0] if owners else ""
    d["owner_count"] = len(owners)
    d["has_owner"] = bool(owners)


def _add_asset_domains(db: Session, d: Dict[str, Any], asset_id: str) -> None:
    from src.repositories.entity_domain_association_repository import entity_domain_repo

    assigned = entity_domain_repo.get_domains_for_entity(
        db, entity_type="asset", entity_id=asset_id
    )
    primary = next((a for a in assigned if a.is_primary), assigned[0] if assigned else None)
    d["domain_ids"] = [a.domain_id for a in assigned]
    d["domain_id"] = primary.domain_id if primary else ""
    d["domain_name"] = primary.domain_name if primary else ""
    d["domain_count"] = len(assigned)
    d["has_domain"] = bool(assigned)


def _add_asset_certification(d: Dict[str, Any], asset) -> None:
    level = asset.certification_level or 0
    inherited = asset.inherited_certification_level or 0
    d["certification_level"] = level
    d["inherited_certification_level"] = inherited
    d["is_certified"] = bool(level)
    d["effective_certification"] = max(level, inherited)
    expires = asset.certification_expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    d["is_certification_expired"] = bool(expires and expires <= datetime.now(timezone.utc))


def _add_asset_properties(d: Dict[str, Any], properties: Any) -> None:
    props = properties if isinstance(properties, dict) else {}
    d["properties"] = props
    d["property_count"] = sum(1 for v in props.values() if v not in (None, "", [], {}))
    for key, value in props.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key)):
            continue
        name = f"prop_{key}"
        present = value not in (None, "", [], {})
        # ``prop_<key>`` of a property that isn't set is null; test ``has_prop_<key>``
        if name not in d:
            d[name] = value
        if f"has_prop_{key}" not in d:
            d[f"has_prop_{key}"] = present


def _relationships_of(db: Session, entity_type: str, entity_id: str) -> list:
    from src.db_models.entity_relationships import EntityRelationshipDb

    return (
        db.query(EntityRelationshipDb)
        .filter(
            or_(
                and_(EntityRelationshipDb.source_type == canonical_type_name(entity_type),
                     EntityRelationshipDb.source_id == entity_id),
                and_(EntityRelationshipDb.target_type == canonical_type_name(entity_type),
                     EntityRelationshipDb.target_id == entity_id),
            )
        )
        .all()
    )


def _business_term_count(rels: list, entity_id: str) -> int:
    return (
        sum(1 for r in rels if r.source_id == entity_id and r.relationship_type == "hasTerm")
        + sum(1 for r in rels if r.target_id == entity_id
              and r.relationship_type in ("relatesTo", "hasTerm"))
    )


def _add_semantic_link_count(db: Session, d: Dict[str, Any],
                             entity_type: str, entity_id: str) -> None:
    from src.db_models.semantic_links import EntitySemanticLinkDb

    count = (
        db.query(func.count(EntitySemanticLinkDb.id))
        .filter(
            EntitySemanticLinkDb.entity_type == entity_type,
            EntitySemanticLinkDb.entity_id == entity_id,
        )
        .scalar()
    ) or 0
    d["semantic_link_count"] = count
    d["has_semantic_links"] = count > 0


def _nullable_string_columns(model) -> List[str]:
    """The nullable text columns of a model (``String``, ``Text``)."""
    from sqlalchemy import String

    return [
        col.name for col in model.__table__.columns
        if col.nullable and isinstance(col.type, String)
    ]


def _add_tags(db: Session, d: Dict[str, Any], entity_id: str, entity_type: str) -> None:
    """The assigned tags: a ``tags`` dict for ``HAS_TAG`` / ``TAG`` in rules, and their count.

    Keyed as compliance rules read app entity tags (``tag_values``); ``tag_count`` is the
    number of assignments, from the same query, so the two can't disagree.
    """
    from src.common.compliance_entities import tag_values
    from src.repositories.tags_repository import entity_tag_repo

    assigned = entity_tag_repo.get_assigned_tags_for_entities(
        db, entity_ids=[entity_id], entity_type=entity_type,
    ).get(entity_id, [])
    d["tags"] = tag_values(assigned)
    d["tag_count"] = len(assigned)
    d["has_tags"] = bool(assigned)


def dq_clock() -> datetime:
    """Now, for ``days_since_last_dq_run`` (#2125); the tests move it."""
    return datetime.now(timezone.utc)


def _add_quality_check_count(db: Session, d: Dict[str, Any],
                              entity_type: str, entity_id: str) -> None:
    """Count quality items for entity."""
    try:
        from src.db_models.quality import QualityItemDb
        count = (
            db.query(func.count(QualityItemDb.id))
            .filter(
                and_(
                    QualityItemDb.entity_type == entity_type,
                    QualityItemDb.entity_id == entity_id,
                )
            )
            .scalar()
        ) or 0
    except Exception:
        count = 0
    d["quality_check_count"] = count
    d["has_quality_checks"] = count > 0
    _add_dq_run_fields(db, d, entity_type, entity_id)


def _add_dq_run_fields(db: Session, d: Dict[str, Any], entity_type: str, entity_id: str) -> None:
    """When data quality last ran on the entity (#2125), from its quality items:

    - ``last_dq_run_at``: the latest ``measured_at`` of any source (an aware UTC
      datetime), or None;
    - ``days_since_last_dq_run``: whole days from then to the evaluation (0 for a run
      in the future), or None;
    - ``dq_run_source``: the source of that measurement, or None;
    - ``has_dq_run``: whether there is one.

    ``measured_at`` is the run's time (not when it was posted), so an item posted
    late with an older time doesn't move the last run back.
    """
    last_at = source = None
    try:
        from src.db_models.quality import QualityItemDb
        # In a savepoint: a failed query must not abort the evaluation's transaction
        with db.begin_nested():
            row = (
                db.query(QualityItemDb.measured_at, QualityItemDb.source)
                .filter(QualityItemDb.entity_type == entity_type, QualityItemDb.entity_id == entity_id)
                .order_by(QualityItemDb.measured_at.desc(), QualityItemDb.updated_at.desc())
                .first()
            )
        if row is not None:
            last_at, source = row
    except Exception:
        logger.warning("Could not read the last data quality run of %s %s", entity_type, entity_id,
                       exc_info=True)
    days = None
    if last_at is not None:
        # Aware UTC on every database (SQLite returns it naive)
        last_at = (last_at.replace(tzinfo=timezone.utc) if last_at.tzinfo is None
                   else last_at.astimezone(timezone.utc))
        days = max(0, (dq_clock() - last_at).days)
    d["last_dq_run_at"] = last_at
    d["days_since_last_dq_run"] = days
    d["dq_run_source"] = source
    d["has_dq_run"] = last_at is not None
