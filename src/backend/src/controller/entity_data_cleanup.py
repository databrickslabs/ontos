"""Remove (or move) what an entity stores in the polymorphic tables when it is deleted.

This is the one cleanup path the deletes share (#1384, #1431, #1483). Rows keyed
by ``(entity_type, entity_id)`` have no foreign key to the entity, so each delete
calls ``remove_entity_data`` (or ``remove_entities_data`` for many ids), inside
the delete's transaction: product and contract (and the personal-draft discard of
either), domain (and its cascade-deleted children), asset, compliance policy,
concept and collection. Not yet: teams, projects and review requests (a follow-up).
A new entity kind needs one call in its delete path.

What each table gets on delete:

- removed: notes, links, documents (their files after the commit), attachments,
  cost items, tag assignments (#1431); comments, ratings and the timeline (rating
  and timeline entries are comment rows), entity subscriptions, quality items,
  maturity snapshots and semantic links (#1483); compliance template values
  (#731), under the compliance entity type too where it names the kind
  differently (``_ALSO_KEYED_AS``). A contract's schema and property
  links (``data_contract_schema`` / ``data_contract_property``, keyed
  ``{contractId}#...``) go with it. Semantic links also leave the knowledge
  graph: their ``rdf_triples`` rows in the transaction, the in-memory graph once
  it commits.
  Agreement wizard sessions, term mapping suggestions (a contract's schemas and
  properties too) and entity relationships with the entity at either end (a
  product's output ports too) are removed as well (#1483).
- ended, never deleted (#1483): access grants are revoked and pending access
  requests cancelled (their approval workflows closed); after the commit the
  grantee is told as on a manual revoke (``end_entity_access``). The rows stay
  as the audit. Signed agreements (``agreements``) stay too.
- kept on purpose: the change log (the history). Domain assignments are removed
  by the managers with ``remove_all_for_entity``. MDM source links point at
  contracts by a foreign key, not by this key. Data product subscriptions cascade
  by their foreign key.

Shared library records are stored under the shared id, not the entity's, and
stay. A document imported from Markdown points at the user's source file, which
is never deleted: it leaves the search index once the delete commits, and the
file's stored text goes with the last document that uses it.

``ws`` is the client for the volume file deletes. The product deletes pass their
manager's client. The contract, domain, policy, concept and collection deletes
pass none: those managers don't hold a workspace client. ``MetadataManager``
then falls back to the app's service client from ``get_workspace_client()``,
the same one the product manager is built with at startup.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from databricks.sdk import WorkspaceClient
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from src.common.after_commit import run_after_commit
from src.common.logging import get_logger
from src.controller.metadata_manager import MetadataManager
from src.db_models.agreement_wizard_sessions import AgreementWizardSessionDb
from src.db_models.comments import CommentDb
from src.db_models.compliance_templates import ComplianceTemplateValueDb
from src.db_models.costs import CostItemDb
from src.db_models.entity_relationships import EntityRelationshipDb
from src.db_models.entity_subscriptions import EntitySubscriptionDb
from src.db_models.maturity import MaturitySnapshotDb
from src.db_models.metadata import (
    DocumentMetadataDb,
    LinkMetadataDb,
    MetadataAttachmentDb,
    RichTextMetadataDb,
)
from src.db_models.quality import QualityItemDb
from src.db_models.rdf_triples import RdfTripleDb
from src.db_models.semantic_links import EntitySemanticLinkDb
from src.utils.semantic_property_identity import nested_property_prefix, parse_nested_property_id
from src.db_models.tags import EntityTagAssociationDb
from src.db_models.term_mappings import MappingSuggestionDb

logger = get_logger(__name__)

# Count key -> table. Documents are read first for their volume paths.
_TABLES = (
    ("rich_texts", RichTextMetadataDb),
    ("links", LinkMetadataDb),
    ("documents", DocumentMetadataDb),
    ("attachments", MetadataAttachmentDb),
    ("cost_items", CostItemDb),
    ("tags", EntityTagAssociationDb),
    ("comments", CommentDb),
    ("subscriptions", EntitySubscriptionDb),
    ("quality_items", QualityItemDb),
    ("maturity_snapshots", MaturitySnapshotDb),
    # No foreign key to the entity: left behind, they would lock their field and template (409) for good.
    ("compliance_values", ComplianceTemplateValueDb),
)
# Tables unique per (entity, column): a move drops the source's row when the target has one.
_UNIQUE_PER_ENTITY = {"subscriptions": "subscriber_email", "tags": "tag_id", "compliance_values": "field_id"}
# Compliance templates are bound to a workflow entity type (``EntityType``), which names some kinds
# differently from their delete: a domain's values sit under ``domain``, a concept's under
# ``ontology_concept``, a table's or view's (an asset's, #1512) under its asset type.
_ALSO_KEYED_AS = {
    "compliance_values": {
        "data_domain": ("domain",),
        "concept": ("ontology_concept",),
        "collection": ("ontology_collection",),
        "asset": ("catalog", "schema", "table", "view", "metric_view"),
    },
}


def _type_filter(key: str, model, entity_type: str):
    """The rows of ``entity_type`` in table ``key``, under the other names it has there too."""
    types = (entity_type, *_ALSO_KEYED_AS.get(key, {}).get(entity_type, ()))
    return model.entity_type == entity_type if len(types) == 1 else model.entity_type.in_(types)
# Semantic links: also in the knowledge graph (see _remove_semantic_links).
SEMANTIC_LINKS = "semantic_links"
_LINK_CONTEXT = "urn:semantic-links"
_LINK_PREDICATE = "http://ontos.app/ontology#semanticAssignment"
# A contract's schemas and properties carry links of their own, keyed under the contract's id.
_CHILD_LINK_TYPES = {"data_contract": ("data_contract_schema", "data_contract_property")}
# Keeps each IN list well under the bind-parameter limits of Postgres and SQLite.
_CHUNK_SIZE = 500
# Agreement wizard sessions (in progress or not) of the entity: removed (#1483). A signed agreement stays.
WIZARD_SESSIONS = "wizard_sessions"
# Term mapping suggestions about the entity (a contract's schemas and properties too): removed (#1483).
TERM_MAPPINGS = "term_mappings"
# Entity relationships with the entity at either end: removed (#1483). They name dedicated kinds by their
# ontology type, assets by their asset type (any type other than the dedicated ones).
RELATIONSHIPS = "relationships"
_RELATIONSHIP_TYPES = {"data_product": ("DataProduct",), "data_domain": ("DataDomain",),
                       "data_contract": ("DataContract",)}
_DEDICATED_RELATIONSHIP_TYPES = ("DataProduct", "DataDomain", "DataContract", "Team", "Project", "OutputPort")
# Access to the entity is ended, never deleted (#1483): the rows are the audit.
ACCESS_GRANTS_ENDED = "access_grants_ended"
ACCESS_REQUESTS_CANCELLED = "access_requests_cancelled"


def _unique_ids(entity_ids: Iterable) -> List[str]:
    return list(dict.fromkeys(str(entity_id) for entity_id in entity_ids if entity_id))


def remove_entities_rows(
    db: Session,
    *,
    entity_type: str,
    entity_ids: Iterable,
    metadata_manager: Optional[MetadataManager] = None,
    user: Optional[str] = None,
) -> Tuple[Dict[str, int], List[str]]:
    """Delete the rows of these entities in ``db``'s transaction (no commit).

    Returns the rows removed per kind and the volume paths of the removed
    uploaded documents. Callers that delete inside a savepoint queue the paths
    with ``MetadataManager.delete_document_files_after_commit`` once the
    savepoint is released, so a rolled-back savepoint keeps the files.
    Imported Markdown documents are left out of the paths (their path is the
    user's source file); ``MetadataManager.release_imported_documents`` takes
    them out of search after the commit and frees their files' stored text.

    The entity's access grants and requests are ended, not deleted
    (``end_entity_access``); ``user`` is recorded as who ended them.
    """
    ids = _unique_ids(entity_ids)
    removed = {key: 0 for key, _ in _TABLES}
    removed[SEMANTIC_LINKS] = 0
    removed.update({WIZARD_SESSIONS: 0, TERM_MAPPINGS: 0, RELATIONSHIPS: 0})
    paths: List[str] = []
    links: List[Tuple[str, str, str]] = []
    imported: List[Tuple[str, str]] = []
    for start in range(0, len(ids), _CHUNK_SIZE):
        chunk = ids[start:start + _CHUNK_SIZE]
        for document_id, storage_path, source_path in db.query(
            DocumentMetadataDb.id, DocumentMetadataDb.storage_path,
            DocumentMetadataDb.source_path,
        ).filter(
            DocumentMetadataDb.entity_type == entity_type,
            DocumentMetadataDb.entity_id.in_(chunk),
        ).all():
            if source_path:
                imported.append((str(document_id), source_path))
            elif storage_path:
                paths.append(storage_path)
        for key, model in _TABLES:
            removed[key] += db.query(model).filter(
                _type_filter(key, model, entity_type), model.entity_id.in_(chunk),
            ).delete(synchronize_session=False)
            if entity_type == 'data_contract':
                child_pks = _child_ids(db, model, model.entity_type, model.entity_id,
                                       _CHILD_LINK_TYPES[entity_type], chunk)
                if model is DocumentMetadataDb and child_pks:
                    for document_id, storage_path, source_path in db.query(
                        DocumentMetadataDb.id, DocumentMetadataDb.storage_path, DocumentMetadataDb.source_path,
                    ).filter(DocumentMetadataDb.id.in_(child_pks)).all():
                        if source_path:
                            imported.append((str(document_id), source_path))
                        elif storage_path:
                            paths.append(storage_path)
                removed[key] += _delete_ids(db, model, child_pks)
        links += _remove_semantic_links(db, entity_type, chunk)
        removed[WIZARD_SESSIONS] += db.query(AgreementWizardSessionDb).filter(
            AgreementWizardSessionDb.entity_type == entity_type, AgreementWizardSessionDb.entity_id.in_(chunk),
        ).delete(synchronize_session=False)
        removed[TERM_MAPPINGS] += _remove_term_mappings(db, entity_type, chunk)
        removed[RELATIONSHIPS] += _remove_relationships(db, entity_type, chunk)
    removed[SEMANTIC_LINKS] = len(links)
    removed.update(end_entity_access(db, entity_type=entity_type, entity_ids=ids, user=user))
    (metadata_manager or MetadataManager()).release_imported_documents(db, imported)
    _forget_links_after_commit(db, links)
    return removed, paths


# Child-link LIKE conditions bind two parameters per id: keep each OR query small.
_CHILD_CHUNK = 100


def _child_link_owners(db: Session, ids: List[str]) -> Dict[str, List[str]]:
    """For each contract id, the longer contract ids that start with ``<id>#``: their schema links share the
    prefix (``A#x#orders`` is contract ``A#x``'s schema), so they're not the deleted contract's."""
    from src.db_models.data_contracts import DataContractDb

    out: Dict[str, List[str]] = {}
    for start in range(0, len(ids), _CHILD_CHUNK):
        chunk = ids[start:start + _CHILD_CHUNK]
        found = [cid for (cid,) in db.query(DataContractDb.id).filter(
            or_(*[DataContractDb.id.like(_like_prefix(i) + "%", escape="\\") for i in chunk])).all()]
        for entity_id in chunk:
            longer = [cid for cid in found if cid.startswith(entity_id + "#")]
            if longer:
                out[entity_id] = longer
    return out


def _like_prefix(entity_id: str) -> str:
    return entity_id.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "#"


def _remove_semantic_links(db: Session, entity_type: str, ids: List[str]) -> List[Tuple[str, str, str]]:
    """Delete the entities' semantic links (and a contract's schema / property links) and their triples in
    ``rdf_triples``, in ``db``'s transaction. Returns them as (entity_type, entity_id, iri)."""
    rows = db.query(EntitySemanticLinkDb.id, EntitySemanticLinkDb.entity_type, EntitySemanticLinkDb.entity_id,
                    EntitySemanticLinkDb.iri).filter(
        EntitySemanticLinkDb.entity_type == entity_type, EntitySemanticLinkDb.entity_id.in_(ids)).all()
    child_types = _CHILD_LINK_TYPES.get(entity_type, ())
    if child_types:
        owners = _child_link_owners(db, ids)
        for start in range(0, len(ids), _CHILD_CHUNK):
            chunk = ids[start:start + _CHILD_CHUNK]
            found = db.query(EntitySemanticLinkDb.id, EntitySemanticLinkDb.entity_type,
                             EntitySemanticLinkDb.entity_id, EntitySemanticLinkDb.iri).filter(
                EntitySemanticLinkDb.entity_type.in_(child_types),
                or_(*[EntitySemanticLinkDb.entity_id.like(_like_prefix(i) + "%", escape="\\") for i in chunk]),
            ).all()
            for row in found:
                # The longest deleted id it falls under (A and A#x deleted together: A#x#orders is A#x's).
                owner = max((i for i in chunk if row.entity_id.startswith(i + "#")), key=len, default=None)
                # None: LIKE matched without the case (SQLite); not a child of a deleted id.
                # Not the deleted contract's when a longer contract id owns it.
                if owner is not None and not any(row.entity_id.startswith(o + "#") for o in owners.get(owner, [])):
                    rows.append(row)
    if entity_type == 'data_contract':
        for start in range(0, len(ids), _CHILD_CHUNK):
            chunk = ids[start:start + _CHILD_CHUNK]
            found = db.query(EntitySemanticLinkDb.id, EntitySemanticLinkDb.entity_type,
                             EntitySemanticLinkDb.entity_id, EntitySemanticLinkDb.iri).filter(
                EntitySemanticLinkDb.entity_type == 'data_contract_property',
                or_(*[EntitySemanticLinkDb.entity_id.startswith(nested_property_prefix(i), autoescape=True)
                      for i in chunk]),
            ).all()
            rows.extend(row for row in found
                        if (parts := parse_nested_property_id(row.entity_id)) and parts[0] in chunk)
    link_ids = list({r.id for r in rows})
    for start in range(0, len(link_ids), _CHUNK_SIZE):
        db.query(EntitySemanticLinkDb).filter(
            EntitySemanticLinkDb.id.in_(link_ids[start:start + _CHUNK_SIZE])).delete(synchronize_session=False)
    links = list(dict.fromkeys((r.entity_type, r.entity_id, r.iri) for r in rows))
    # The entities' own subjects too: a link triple left without its link row goes as well.
    subjects = list({f"urn:ontos:{t}:{i}" for t, i, _ in links} | {f"urn:ontos:{entity_type}:{i}" for i in ids})
    for start in range(0, len(subjects), _CHUNK_SIZE):
        db.query(RdfTripleDb).filter(
            RdfTripleDb.subject_uri.in_(subjects[start:start + _CHUNK_SIZE]),
            RdfTripleDb.predicate_uri == _LINK_PREDICATE,
            RdfTripleDb.context_name == _LINK_CONTEXT,
        ).delete(synchronize_session=False)
    return links


def _child_ids(db: Session, model, type_column, id_column, child_types: Tuple[str, ...], ids: List[str]) -> List[Any]:
    """Primary keys of ``model`` rows of a contract's schemas / properties (``child_types``, keyed
    ``{contractId}#...``) for the contracts in ``ids``, leaving out those of a longer contract id."""
    if not child_types:
        return []
    owners = _child_link_owners(db, ids)
    out: List[Any] = []
    for start in range(0, len(ids), _CHILD_CHUNK):
        chunk = ids[start:start + _CHILD_CHUNK]
        for pk, child_id in db.query(model.id, id_column).filter(
            type_column.in_(child_types),
            or_(*[id_column.like(_like_prefix(i) + "%", escape="\\") for i in chunk]),
        ).all():
            owner = max((i for i in chunk if child_id.startswith(i + "#")), key=len, default=None)
            if owner is not None and not any(child_id.startswith(o + "#") for o in owners.get(owner, [])):
                out.append(pk)
    if 'data_contract_property' in child_types:
        for start in range(0, len(ids), _CHILD_CHUNK):
            chunk = ids[start:start + _CHILD_CHUNK]
            found = db.query(model.id, id_column).filter(
                type_column == 'data_contract_property',
                or_(*[id_column.startswith(nested_property_prefix(i), autoescape=True) for i in chunk]),
            ).all()
            out.extend(pk for pk, child_id in found
                       if (parts := parse_nested_property_id(child_id)) and parts[0] in chunk)
    return out


def _delete_ids(db: Session, model, pks: List[Any]) -> int:
    count = 0
    pks = list(dict.fromkeys(pks))
    for start in range(0, len(pks), _CHUNK_SIZE):
        count += db.query(model).filter(model.id.in_(pks[start:start + _CHUNK_SIZE])).delete(
            synchronize_session=False)
    return count


def _remove_term_mappings(db: Session, entity_type: str, ids: List[str]) -> int:
    """Delete the term mapping suggestions about these entities (and a contract's schemas and properties).
    An applied suggestion's semantic link is removed with the semantic links."""
    count = db.query(MappingSuggestionDb).filter(
        MappingSuggestionDb.source_entity_type == entity_type, MappingSuggestionDb.source_entity_id.in_(ids),
    ).delete(synchronize_session=False)
    return count + _delete_ids(db, MappingSuggestionDb, _child_ids(
        db, MappingSuggestionDb, MappingSuggestionDb.source_entity_type, MappingSuggestionDb.source_entity_id,
        _CHILD_LINK_TYPES.get(entity_type, ()), ids))


def _relationship_endpoints(db: Session, entity_type: str, ids: List[str]) -> List[Tuple[Optional[Tuple[str, ...]], List[str]]]:
    """(types, ids) pairs naming these entities as relationship endpoints; ``None`` types = an asset type.
    A product's output ports go with it, so their relationships do too."""
    if entity_type == "asset":
        return _asset_endpoints(db, ids)
    types = _RELATIONSHIP_TYPES.get(entity_type)
    if not types:
        return []
    out: List[Tuple[Optional[Tuple[str, ...]], List[str]]] = [(types, ids)]
    if entity_type == "data_product":
        from src.db_models.data_products import OutputPortDb
        ports = [str(pid) for (pid,) in db.query(OutputPortDb.id).filter(OutputPortDb.product_id.in_(ids)).all()]
        if ports:
            out.append((("OutputPort",), ports))
    return out


def _asset_endpoints(db: Session, ids: List[str]) -> List[Tuple[Optional[Tuple[str, ...]], List[str]]]:
    """An asset is a relationship endpoint under its asset type's name (as stored, without spaces). The
    cleanup runs before the asset row goes, so its type is known; one that isn't (no row) matches any
    type other than the dedicated kinds."""
    from uuid import UUID

    from src.common.ontology_type_names import canonical_type_name
    from src.db_models.assets import AssetDb, AssetTypeDb

    keys = []
    for i in ids:
        try:
            keys.append(UUID(i))
        except ValueError:
            pass
    typed: Dict[str, List[str]] = {}
    for asset_id, type_name in (db.query(AssetDb.id, AssetTypeDb.name).join(
            AssetTypeDb, AssetDb.asset_type_id == AssetTypeDb.id).filter(AssetDb.id.in_(keys)).all() if keys else []):
        typed.setdefault(canonical_type_name(type_name) or "", []).append(str(asset_id))
    # An asset whose type name is empty has no type to match: it falls back like a missing row.
    known = {i for t, group in typed.items() if t for i in group}
    out: List[Tuple[Optional[Tuple[str, ...]], List[str]]] = [((t,), group) for t, group in typed.items() if t]
    rest = [i for i in ids if i not in known]
    if rest:
        out.append((None, rest))
    return out


def _remove_relationships(db: Session, entity_type: str, ids: List[str]) -> int:
    """Delete the entity relationships with one of these entities as source or target."""
    count = 0
    for types, endpoint_ids in _relationship_endpoints(db, entity_type, ids):
        for start in range(0, len(endpoint_ids), _CHUNK_SIZE):
            chunk = endpoint_ids[start:start + _CHUNK_SIZE]

            def end(type_column, id_column):
                kind = (type_column.in_(types) if types is not None
                        else ~type_column.in_(_DEDICATED_RELATIONSHIP_TYPES))
                return and_(kind, id_column.in_(chunk))
            count += db.query(EntityRelationshipDb).filter(or_(
                end(EntityRelationshipDb.source_type, EntityRelationshipDb.source_id),
                end(EntityRelationshipDb.target_type, EntityRelationshipDb.target_id),
            )).delete(synchronize_session=False)
    return count


def end_entity_access(db: Session, *, entity_type: str, entity_ids: Iterable,
                      user: Optional[str] = None) -> Dict[str, int]:
    """End the access to deleted entities, in ``db``'s transaction (no commit). Nothing is deleted: the grants
    and requests are the audit (#1483).

    Active grants are revoked (``revoked_by`` = ``user`` or ``system``, the reason names the delete); once the
    transaction commits, the grantee is told as on a manual revoke (``_notify_grant_revoked``: the
    ``on_revoke`` workflows, or a notification). Anything else that ends with a grant (on the Access Policies
    stack: its ODRL Agreement, ``access_agreements.on_grant_ended`` + ``auto_deliver``) hooks in here. Pending requests are cancelled and their approval workflows closed; their
    admin notifications are marked handled after the commit."""
    from src.controller.access_grants_manager import AccessGrantsManager
    from src.db_models.access_grants import (
        AccessGrantDb, AccessGrantRequestDb, AccessGrantRequestStatus, AccessGrantStatus,
    )

    ids = _unique_ids(entity_ids)
    if not ids:
        return {ACCESS_GRANTS_ENDED: 0, ACCESS_REQUESTS_CANCELLED: 0}
    by = user or "system"
    label = entity_type.replace("_", " ")
    reason = f"The {label} was deleted"
    now = datetime.now(timezone.utc)
    grants: List[Any] = []
    requests: List[Any] = []
    for start in range(0, len(ids), _CHUNK_SIZE):
        chunk = ids[start:start + _CHUNK_SIZE]
        grants += db.query(AccessGrantDb).filter(
            AccessGrantDb.entity_type == entity_type, AccessGrantDb.entity_id.in_(chunk),
            AccessGrantDb.status == AccessGrantStatus.ACTIVE.value,
        ).all()
        requests += db.query(AccessGrantRequestDb).filter(
            AccessGrantRequestDb.entity_type == entity_type, AccessGrantRequestDb.entity_id.in_(chunk),
            AccessGrantRequestDb.status == AccessGrantRequestStatus.PENDING.value,
        ).all()
    if not grants and not requests:
        return {ACCESS_GRANTS_ENDED: 0, ACCESS_REQUESTS_CANCELLED: 0}
    manager = _access_grants_manager(AccessGrantsManager)
    for grant in grants:
        grant.status = AccessGrantStatus.REVOKED.value
        grant.revoked_at = now
        grant.revoked_by = by
        grant.revocation_reason = reason
    for request in requests:
        request.status = AccessGrantRequestStatus.CANCELLED.value
        request.handled_at = now
        request.handled_by = by
        request.admin_message = reason
        manager.close_request_workflows(db, request.id, closed_by=by)
    db.flush()

    bind = db.get_bind()
    grant_ids = [g.id for g in grants]
    request_ids = [r.id for r in requests]

    def after() -> None:
        # In a session of its own: a commit on ``db`` inside an after-commit callback would re-enter the
        # callback runner. The grants were revoked in the delete's transaction; this tells the grantees
        # (the on_revoke workflows, or a notification) as a manual revoke does.
        with Session(bind=bind, expire_on_commit=False) as session:
            for grant_id in grant_ids:
                try:
                    grant = session.get(AccessGrantDb, grant_id)
                    if grant is not None and grant.status == AccessGrantStatus.REVOKED.value:
                        manager._notify_grant_revoked(session, grant, reason)
                except Exception:
                    logger.warning("Revocation of access grant %s after a delete failed", grant_id, exc_info=True)
            for request_id in request_ids:
                try:
                    request = session.get(AccessGrantRequestDb, request_id)
                    if request is not None:
                        manager._mark_request_notifications_handled(session, request)
                except Exception:
                    logger.warning("Could not mark access request %s handled", request_id, exc_info=True)
            try:
                session.commit()
            except Exception:
                session.rollback()
                logger.warning("Could not record the revocations after a delete", exc_info=True)
    run_after_commit(db, after)
    return {ACCESS_GRANTS_ENDED: len(grants), ACCESS_REQUESTS_CANCELLED: len(requests)}


def _access_grants_manager(cls):
    """With the app's notifications manager when registered (the fallback when no on_revoke workflow runs)."""
    try:
        from src.common.app_state import get_app_state_manager
        return cls(notifications_manager=get_app_state_manager("notifications_manager"))
    except Exception:
        return cls()


def _forget_links_after_commit(db: Session, links: List[Tuple[str, str, str]]) -> None:
    """Take the removed links out of the in-memory knowledge graph once ``db`` commits (kept on a rollback)."""
    if not links:
        return

    def forget() -> None:
        try:
            from src.common.app_state import get_app_state_manager
            manager = get_app_state_manager("semantic_models_manager")
        except Exception:
            manager = None
        if manager is not None:
            manager.forget_entity_semantic_links(links)
    run_after_commit(db, forget)


def remove_entity_rows(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    metadata_manager: Optional[MetadataManager] = None,
    user: Optional[str] = None,
) -> Tuple[Dict[str, int], List[str]]:
    """``remove_entities_rows`` for one entity."""
    return remove_entities_rows(
        db, entity_type=entity_type, entity_ids=[entity_id], metadata_manager=metadata_manager, user=user,
    )


def remove_entities_data(
    db: Session,
    *,
    entity_type: str,
    entity_ids: Iterable,
    ws: Optional[WorkspaceClient] = None,
    metadata_manager: Optional[MetadataManager] = None,
    user: Optional[str] = None,
) -> Dict[str, int]:
    """Delete the entities' rows in ``db``'s transaction and their document files after the commit.

    The files are kept if the transaction rolls back. Returns the rows removed per kind.
    """
    manager = metadata_manager or MetadataManager()
    removed, paths = remove_entities_rows(
        db, entity_type=entity_type, entity_ids=entity_ids, metadata_manager=manager, user=user,
    )
    manager.delete_document_files_after_commit(db, paths, ws)
    return removed


def remove_entity_data(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    ws: Optional[WorkspaceClient] = None,
    metadata_manager: Optional[MetadataManager] = None,
    user: Optional[str] = None,
) -> Dict[str, int]:
    """``remove_entities_data`` for one entity."""
    return remove_entities_data(
        db, entity_type=entity_type, entity_ids=[entity_id], ws=ws, metadata_manager=metadata_manager, user=user,
    )


def move_entity_data(db: Session, *, entity_type: str, from_id: str, to_id: str) -> Dict[str, int]:
    """Re-key an entity's rows to another id of the same kind, in ``db``'s transaction.

    For an entity that is recreated under a new id (a concept migrated to
    another collection) before its old id is deleted: its notes, links,
    documents (the files stay where they are), cost items and tags go with it
    instead of being deleted with the old id. Returns the rows moved per kind.
    Compliance values keep their entity type (a concept's stay ``ontology_concept``).
    """
    moved = {}
    for key, model in _TABLES:
        of_type = _type_filter(key, model, entity_type)
        unique = _UNIQUE_PER_ENTITY.get(key)
        if unique is not None:
            # The target already has this row (same subscriber, same tag, same compliance field): the
            # source's copy goes.
            column = getattr(model, unique)
            have = [v for (v,) in db.query(column).filter(of_type, model.entity_id == str(to_id)).all()]
            if have:
                db.query(model).filter(
                    of_type, model.entity_id == str(from_id), column.in_(have),
                ).delete(synchronize_session=False)
        moved[key] = db.query(model).filter(
            of_type, model.entity_id == str(from_id),
        ).update({model.entity_id: str(to_id)}, synchronize_session=False)
    moved[SEMANTIC_LINKS] = _move_semantic_links(db, entity_type, str(from_id), str(to_id))
    return moved


def _move_semantic_links(db: Session, entity_type: str, from_id: str, to_id: str) -> int:
    """Re-key an entity's semantic links and their triples; the in-memory graph follows once ``db`` commits."""
    def links(entity_id: str) -> Set[str]:
        return {iri for (iri,) in db.query(EntitySemanticLinkDb.iri).filter(
            EntitySemanticLinkDb.entity_type == entity_type, EntitySemanticLinkDb.entity_id == entity_id).all()}

    iris = links(from_id)
    if not iris:
        return 0
    old_subject, new_subject = f"urn:ontos:{entity_type}:{from_id}", f"urn:ontos:{entity_type}:{to_id}"
    triples = db.query(RdfTripleDb).filter(RdfTripleDb.predicate_uri == _LINK_PREDICATE,
                                           RdfTripleDb.context_name == _LINK_CONTEXT)
    # The target already links the same IRI (unique per entity): the source's link and triple go.
    duplicate = list(iris & links(to_id))
    if duplicate:
        db.query(EntitySemanticLinkDb).filter(
            EntitySemanticLinkDb.entity_type == entity_type, EntitySemanticLinkDb.entity_id == from_id,
            EntitySemanticLinkDb.iri.in_(duplicate)).delete(synchronize_session=False)
    have = [v for (v,) in triples.with_entities(RdfTripleDb.object_value).filter(
        RdfTripleDb.subject_uri == new_subject).all()]
    if have:
        triples.filter(RdfTripleDb.subject_uri == old_subject, RdfTripleDb.object_value.in_(have)).delete(
            synchronize_session=False)
    db.query(EntitySemanticLinkDb).filter(
        EntitySemanticLinkDb.entity_type == entity_type, EntitySemanticLinkDb.entity_id == from_id,
    ).update({EntitySemanticLinkDb.entity_id: to_id}, synchronize_session=False)
    # source_identifier names the entity the link triple came from (add_entity_semantic_link_to_graph).
    triples.filter(RdfTripleDb.subject_uri == old_subject).update(
        {RdfTripleDb.subject_uri: new_subject, RdfTripleDb.source_identifier: f"{entity_type}:{to_id}"},
        synchronize_session=False)
    old = [(entity_type, from_id, iri) for iri in sorted(iris)]
    new = [(entity_type, to_id, iri) for iri in sorted(iris)]

    def apply() -> None:
        try:
            from src.common.app_state import get_app_state_manager
            manager = get_app_state_manager("semantic_models_manager")
        except Exception:
            manager = None
        if manager is not None:
            manager.forget_entity_semantic_links(old)
            manager.learn_entity_semantic_links(new)
    run_after_commit(db, apply)
    return len(iris) - len(duplicate)
