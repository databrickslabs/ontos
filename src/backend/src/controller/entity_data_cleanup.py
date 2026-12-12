"""Remove (or move) what an entity stores in the polymorphic tables when it is deleted.

This is the one cleanup path every delete shares (#1384, #1431, #1483). Rows keyed
by ``(entity_type, entity_id)`` have no foreign key to the entity, so each delete
calls ``remove_entity_data`` (or ``remove_entities_data`` for many ids), inside
the delete's transaction: product (and personal-draft discard), contract, domain
(and its cascade-deleted children), asset, compliance policy, concept and
collection. A new entity kind needs one call in its delete path.

What each table gets on delete:

- removed: notes, links, documents (their files after the commit), attachments,
  cost items, tag assignments (#1431); comments, ratings and the timeline (rating
  and timeline entries are comment rows), entity subscriptions, quality items,
  maturity snapshots and semantic links (#1483). A contract's schema and property
  links (``data_contract_schema`` / ``data_contract_property``, keyed
  ``{contractId}#...``) go with it. Semantic links also leave the knowledge
  graph: their ``rdf_triples`` rows in the transaction, the in-memory graph once
  it commits.
- kept on purpose: the change log (the history).
- kept, not decided yet (#1483): access grant requests and grants, agreements and
  agreement wizard sessions (keep for audit, or close / cancel), term mapping
  suggestions and entity relationships. Domain assignments are removed by the
  managers with ``remove_all_for_entity``. MDM source links point at contracts by
  a foreign key, not by this key. Data product subscriptions cascade by their
  foreign key.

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
from typing import Dict, Iterable, List, Optional, Set, Tuple

from databricks.sdk import WorkspaceClient
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from src.common.after_commit import run_after_commit
from src.common.logging import get_logger
from src.controller.metadata_manager import MetadataManager
from src.db_models.comments import CommentDb
from src.db_models.costs import CostItemDb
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
from src.db_models.tags import EntityTagAssociationDb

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
)
# Tables unique per (entity, column): a move drops the source's row when the target has one.
_UNIQUE_PER_ENTITY = {"subscriptions": "subscriber_email", "tags": "tag_id"}
# Semantic links: also in the knowledge graph (see _remove_semantic_links).
SEMANTIC_LINKS = "semantic_links"
_LINK_CONTEXT = "urn:semantic-links"
_LINK_PREDICATE = "http://ontos.app/ontology#semanticAssignment"
# A contract's schemas and properties carry links of their own, keyed under the contract's id.
_CHILD_LINK_TYPES = {"data_contract": ("data_contract_schema", "data_contract_property")}
# Keeps each IN list well under the bind-parameter limits of Postgres and SQLite.
_CHUNK_SIZE = 500


def _unique_ids(entity_ids: Iterable) -> List[str]:
    return list(dict.fromkeys(str(entity_id) for entity_id in entity_ids if entity_id))


def remove_entities_rows(
    db: Session,
    *,
    entity_type: str,
    entity_ids: Iterable,
    metadata_manager: Optional[MetadataManager] = None,
) -> Tuple[Dict[str, int], List[str]]:
    """Delete the rows of these entities in ``db``'s transaction (no commit).

    Returns the rows removed per kind and the volume paths of the removed
    uploaded documents. Callers that delete inside a savepoint queue the paths
    with ``MetadataManager.delete_document_files_after_commit`` once the
    savepoint is released, so a rolled-back savepoint keeps the files.
    Imported Markdown documents are left out of the paths (their path is the
    user's source file); ``MetadataManager.release_imported_documents`` takes
    them out of search after the commit and frees their files' stored text.
    """
    ids = _unique_ids(entity_ids)
    removed = {key: 0 for key, _ in _TABLES}
    removed[SEMANTIC_LINKS] = 0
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
                model.entity_type == entity_type, model.entity_id.in_(chunk),
            ).delete(synchronize_session=False)
        links += _remove_semantic_links(db, entity_type, chunk)
    removed[SEMANTIC_LINKS] = len(links)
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
    for entity_id in ids:
        longer = [cid for (cid,) in db.query(DataContractDb.id).filter(
            DataContractDb.id.like(_like_prefix(entity_id) + "%", escape="\\")).all()]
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
                owner = next(i for i in chunk if row.entity_id.startswith(i + "#"))
                # Not the deleted contract's when a longer contract id owns it.
                if not any(row.entity_id.startswith(o + "#") for o in owners.get(owner, [])):
                    rows.append(row)
    if not rows:
        return []
    link_ids = list({r.id for r in rows})
    for start in range(0, len(link_ids), _CHUNK_SIZE):
        db.query(EntitySemanticLinkDb).filter(
            EntitySemanticLinkDb.id.in_(link_ids[start:start + _CHUNK_SIZE])).delete(synchronize_session=False)
    links = list(dict.fromkeys((r.entity_type, r.entity_id, r.iri) for r in rows))
    subjects = list({f"urn:ontos:{t}:{i}" for t, i, _ in links})
    for start in range(0, len(subjects), _CHUNK_SIZE):
        db.query(RdfTripleDb).filter(
            RdfTripleDb.subject_uri.in_(subjects[start:start + _CHUNK_SIZE]),
            RdfTripleDb.predicate_uri == _LINK_PREDICATE,
            RdfTripleDb.context_name == _LINK_CONTEXT,
        ).delete(synchronize_session=False)
    return links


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
) -> Tuple[Dict[str, int], List[str]]:
    """``remove_entities_rows`` for one entity."""
    return remove_entities_rows(
        db, entity_type=entity_type, entity_ids=[entity_id], metadata_manager=metadata_manager,
    )


def remove_entities_data(
    db: Session,
    *,
    entity_type: str,
    entity_ids: Iterable,
    ws: Optional[WorkspaceClient] = None,
    metadata_manager: Optional[MetadataManager] = None,
) -> Dict[str, int]:
    """Delete the entities' rows in ``db``'s transaction and their document files after the commit.

    The files are kept if the transaction rolls back. Returns the rows removed per kind.
    """
    manager = metadata_manager or MetadataManager()
    removed, paths = remove_entities_rows(
        db, entity_type=entity_type, entity_ids=entity_ids, metadata_manager=manager,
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
) -> Dict[str, int]:
    """``remove_entities_data`` for one entity."""
    return remove_entities_data(
        db, entity_type=entity_type, entity_ids=[entity_id], ws=ws, metadata_manager=metadata_manager,
    )


def move_entity_data(db: Session, *, entity_type: str, from_id: str, to_id: str) -> Dict[str, int]:
    """Re-key an entity's rows to another id of the same kind, in ``db``'s transaction.

    For an entity that is recreated under a new id (a concept migrated to
    another collection) before its old id is deleted: its notes, links,
    documents (the files stay where they are), cost items and tags go with it
    instead of being deleted with the old id. Returns the rows moved per kind.
    """
    moved = {}
    for key, model in _TABLES:
        unique = _UNIQUE_PER_ENTITY.get(key)
        if unique is not None:
            # The target already has this row (same subscriber, same tag): the source's copy goes.
            column = getattr(model, unique)
            have = [v for (v,) in db.query(column).filter(
                model.entity_type == entity_type, model.entity_id == str(to_id)).all()]
            if have:
                db.query(model).filter(
                    model.entity_type == entity_type, model.entity_id == str(from_id), column.in_(have),
                ).delete(synchronize_session=False)
        moved[key] = db.query(model).filter(
            model.entity_type == entity_type, model.entity_id == str(from_id),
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
    return len(iris)
