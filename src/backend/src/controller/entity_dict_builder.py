"""Build enriched entity dictionaries for compliance DSL evaluation.

Produces a flat dict with raw entity fields + computed relationship/governance
counts so that maturity gate rules can use simple assertions like
``obj.business_term_count > 0`` or ``obj.certification_level >= 2``.
"""
from typing import Dict, Any, Optional

from sqlalchemy.orm import Session
from sqlalchemy import func, and_, or_

from src.common.ontology_type_names import canonical_type_name
from src.common.logging import get_logger

logger = get_logger(__name__)


def build_data_product_dict(db: Session, product_id: str) -> Optional[Dict[str, Any]]:
    """Build an enriched dict for a DataProduct."""
    from src.db_models.data_products import DataProductDb
    product = db.get(DataProductDb, product_id)
    if not product:
        return None

    base = _extract_base_fields(product)
    base["entity_type"] = "DataProduct"

    # Description fields
    desc = product.description
    base["has_description"] = bool(desc and (desc.purpose or desc.usage))
    base["has_purpose"] = bool(desc and desc.purpose)
    base["has_usage"] = bool(desc and desc.usage)

    # Owner
    base["owner_team_id"] = product.owner_team_id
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

    # Relationship counts
    _add_relationship_counts(db, base, "DataProduct", product_id)
    _add_tags(db, base, product_id, _ASSOCIATION_ENTITY_TYPES["DataProduct"])
    _add_quality_check_count(db, base, _ASSOCIATION_ENTITY_TYPES["DataProduct"], product_id)

    return base


def build_data_contract_dict(db: Session, contract_id: str) -> Optional[Dict[str, Any]]:
    """Build an enriched dict for a DataContract."""
    from src.db_models.data_contracts import DataContractDb
    contract = db.get(DataContractDb, contract_id)
    if not contract:
        return None

    base = _extract_base_fields(contract)
    base["entity_type"] = "DataContract"

    # Description
    base["has_description"] = bool(contract.description_purpose or contract.description_usage)
    base["has_purpose"] = bool(contract.description_purpose)

    # Owner
    base["owner_team_id"] = contract.owner_team_id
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

    # Relationship counts
    _add_relationship_counts(db, base, "DataContract", contract_id)
    _add_tags(db, base, contract_id, _ASSOCIATION_ENTITY_TYPES["DataContract"])
    _add_quality_check_count(db, base, _ASSOCIATION_ENTITY_TYPES["DataContract"], contract_id)

    return base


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

def _extract_base_fields(db_obj) -> Dict[str, Any]:
    """Extract common scalar fields from a SQLAlchemy model."""
    d: Dict[str, Any] = {}
    for col in db_obj.__table__.columns:
        val = getattr(db_obj, col.name, None)
        d[col.name] = val
    return d


def _add_relationship_counts(db: Session, d: Dict[str, Any],
                              entity_type: str, entity_id: str) -> None:
    """Count relationships by type and add to dict."""
    from src.db_models.entity_relationships import EntityRelationshipDb

    rels = (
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

    # Count by relationship type
    outgoing = [r for r in rels if r.source_id == entity_id]
    incoming = [r for r in rels if r.target_id == entity_id]

    d["relationship_count"] = len(rels)

    # Specific relationship counts
    d["dataset_count"] = sum(1 for r in outgoing if r.relationship_type == "hasDataset")
    d["business_term_count"] = (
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

    # Logical attribute mappings (via datasets)
    logical_attr_count = 0
    for dr in [r for r in outgoing if r.relationship_type == "hasDataset"]:
        ds_rels = (
            db.query(EntityRelationshipDb)
            .filter(
                or_(
                    and_(EntityRelationshipDb.source_type == "Dataset",
                         EntityRelationshipDb.source_id == dr.target_id),
                    and_(EntityRelationshipDb.target_type == "Dataset",
                         EntityRelationshipDb.target_id == dr.target_id),
                )
            )
            .all()
        )
        for dsr in ds_rels:
            if dsr.relationship_type == "implementedBy" and dsr.source_type == "LogicalAttribute":
                logical_attr_count += 1
    d["logical_attribute_mapping_count"] = logical_attr_count
    d["has_logical_attribute_mappings"] = logical_attr_count > 0


# The entity type tag assignments and quality items are stored under (the tags API,
# ``QualityManager``), by the entity type relationships use
_ASSOCIATION_ENTITY_TYPES = {
    "DataProduct": "data_product",
    "DataContract": "data_contract",
}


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
