"""The manifest (bill of materials) of a data product version, with its digests.

What the product is made of, as ``ManifestBuilder`` defines it: the product's ODPS
document, the ODCS contract of each output port, its owners, tags, domains and
business terms (the definition), and the catalogued tables that implement its
contracts (the evidence). Each section has a digest and the whole a content hash,
so two reads of an unchanged product give the same hashes and a change shows
where it is. Read only: nothing is signed or stored yet.
"""
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from src.common.manifest_builder import ManifestBuilder, ManifestDefinition, ManifestEvidence

ALGORITHM = "sha2-256"


def _without_floats(node: Any) -> Any:
    """A copy in which floats are decimal strings: canonical JSON (I-JSON subset) refuses floats."""
    if isinstance(node, float):
        return repr(node)
    if isinstance(node, dict):
        return {k: _without_floats(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_without_floats(v) for v in node]
    return node


def _owners(db: Session, product_id: str) -> Dict[str, Any]:
    from src.db_models.business_owners import BusinessOwnerDb
    from src.db_models.business_roles import BusinessRoleDb

    rows = (db.query(BusinessOwnerDb, BusinessRoleDb.name)
            .join(BusinessRoleDb, BusinessRoleDb.id == BusinessOwnerDb.role_id)
            .filter(BusinessOwnerDb.object_type == "data_product", BusinessOwnerDb.object_id == product_id,
                    BusinessOwnerDb.is_active.is_(True)).all())
    return {"members": [{"username": o.user_email, "role": role} for o, role in rows]}


def _asset(db: Session, asset_id: Any):
    from src.db_models.assets import AssetDb

    try:
        return db.get(AssetDb, uuid.UUID(str(asset_id)))
    except ValueError:
        return None


def _assets(db: Session, ports: List[Any]) -> List[Dict[str, Any]]:
    """The tables and views that implement each output port's contract: those linked to it
    directly (implementsContract) and those of the datasets it governs (governedBy, hasTable)."""
    from src.db_models.entity_relationships import EntityRelationshipDb as Rel

    out, seen = [], set()

    def add(port, contract_id, rel_type, asset_id, dataset=None):
        asset = _asset(db, asset_id)
        if asset is None or (port.name, asset.id) in seen:
            return
        seen.add((port.name, asset.id))
        entry = {"port": port.name, "asset_identifier": asset.location or asset.name,
                 "asset_type": rel_type, "contract_id": contract_id}
        if dataset is not None:
            entry["dataset"] = dataset.name
        out.append(entry)

    for port in ports:
        if not port.contract_id:
            continue
        for rel in db.query(Rel).filter(Rel.target_type == "DataContract", Rel.target_id == port.contract_id,
                                        Rel.relationship_type == "implementsContract").all():
            add(port, port.contract_id, rel.source_type, rel.source_id)
        for gov in db.query(Rel).filter(Rel.source_type == "Dataset", Rel.target_type == "DataContract",
                                        Rel.target_id == port.contract_id, Rel.relationship_type == "governedBy").all():
            dataset = _asset(db, gov.source_id)
            for has in db.query(Rel).filter(Rel.source_type == "Dataset", Rel.source_id == gov.source_id,
                                            Rel.relationship_type == "hasTable").all():
                add(port, port.contract_id, has.target_type, has.target_id, dataset)
    return out


def product_manifest(db: Session, products_manager, contracts_manager, product_id: str) -> Optional[Dict[str, Any]]:
    """The manifest content, its section digests and content hash; None when the product doesn't exist."""
    from src.db_models.data_products import DataProductDb
    from src.db_models.semantic_links import EntitySemanticLinkDb
    from src.repositories.data_contracts_repository import data_contract_repo
    from src.repositories.entity_domain_association_repository import entity_domain_repo

    product = db.get(DataProductDb, product_id)
    if product is None:
        return None
    ports = list(product.output_ports or [])
    odcs = {}
    for contract_id in sorted({p.contract_id for p in ports if p.contract_id}):
        row = data_contract_repo.get_with_all(db, id=contract_id)
        if row is not None:
            odcs[contract_id] = contracts_manager.build_odcs_from_db(row, db, for_export=True)
    odps = products_manager.build_odps_export(product_id, db=db)
    links = db.query(EntitySemanticLinkDb).filter(
        EntitySemanticLinkDb.entity_type == "data_product", EntitySemanticLinkDb.entity_id == product_id).all()
    domains = entity_domain_repo.get_domains_for_entity(db, entity_type="data_product", entity_id=product_id)
    definition = ManifestDefinition(
        product_id=product.id, version_family_id=product.version_family_id, version=product.version,
        parent_product_id=product.parent_product_id, name=product.name or "",
        odps=_without_floats(odps), odcs=_without_floats(odcs),
        semantic_links=[{"iri": link.iri, "label": link.label} for link in links],
        owners=_owners(db, product_id),
        tags=sorted({t for t in (odps.get("tags") or []) if isinstance(t, str)}),
        domains=[{"id": str(d.domain_id), "primary": bool(d.is_primary)} for d in domains],
    )
    evidence = ManifestEvidence(assets=_assets(db, ports), quality={})
    content, digests = ManifestBuilder.build_manifest_content(definition, evidence, ALGORITHM)
    return {
        "algorithm": ALGORITHM,
        "content_hash": ManifestBuilder.compute_content_hash(content, ALGORITHM),
        "digests": digests.to_dict(),
        "content": content,
    }
