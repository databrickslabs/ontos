"""Deleting an entity removes what is stored for it in the polymorphic tables (#1431, #1483).

Notes, links, documents, attachments and cost items are keyed by
``(entity_type, entity_id)``. Only the asset delete removed them; every other
kind left them behind, so an entity created later with the same id (an
imported product or contract keeping its id, a concept IRI) showed the old
metadata. Shared library records are not the deleted entity's and stay.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from src.controller.compliance_manager import ComplianceManager
from src.controller.data_contracts_manager import DataContractsManager
from src.controller.data_domains_manager import DataDomainManager
from src.controller.data_products_manager import DataProductsManager
from src.controller.entity_data_cleanup import remove_entity_data
from src.controller.metadata_manager import SHARED_ENTITY_ID
from src.db_models.change_log import ChangeLogDb
from src.db_models.comments import CommentDb
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.costs import CostItemDb
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_products import DataProductDb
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
from src.db_models.tags import EntityTagAssociationDb, TagDb
from src.models.data_domains import DataDomainCreate
from src.repositories.data_domain_repository import data_domain_repo
from src.repositories.tags_repository import tag_namespace_repo

KINDS = (RichTextMetadataDb, LinkMetadataDb, DocumentMetadataDb, MetadataAttachmentDb, CostItemDb,
         EntityTagAssociationDb, CommentDb, EntitySubscriptionDb, QualityItemDb, MaturitySnapshotDb,
         EntitySemanticLinkDb)
SEEDED = len(KINDS)  # one row of each kind per entity
LINK_IRI = "http://example.com/ontology#Customer"
LINK_PREDICATE = "http://ontos.app/ontology#semanticAssignment"


def _seed(db: Session, entity_type: str, entity_id: str, shared_note_id: str) -> None:
    """One row of each kind for the entity, plus an attachment of a shared note."""
    db.add(RichTextMetadataDb(entity_type=entity_type, entity_id=entity_id, title="n", content_markdown="c"))
    db.add(LinkMetadataDb(entity_type=entity_type, entity_id=entity_id, title="l", url="https://example.com"))
    db.add(DocumentMetadataDb(
        entity_type=entity_type, entity_id=entity_id, title="d",
        original_filename="f.txt", storage_path=f"/Volumes/x/uploads/{entity_type}/{entity_id}/f.txt",
    ))
    db.add(MetadataAttachmentDb(
        entity_type=entity_type, entity_id=entity_id, asset_type="rich_text", asset_id=shared_note_id,
    ))
    db.add(CostItemDb(
        entity_type=entity_type, entity_id=entity_id, cost_center="STORAGE",
        amount_cents=100, currency="USD", start_month=date(2026, 10, 1),
    ))
    namespace = tag_namespace_repo.get_or_create_default_namespace(db, user_email="admin@example.com")
    tag = TagDb(name=f"t_{uuid.uuid4().hex[:8]}", namespace_id=namespace.id, status="active")
    db.add(tag)
    db.flush()
    db.add(EntityTagAssociationDb(tag_id=tag.id, entity_type=entity_type, entity_id=entity_id, assigned_by="u"))
    # #1483: comments (the timeline too), subscriptions, quality, maturity, semantic links (+ their triple).
    db.add(CommentDb(entity_type=entity_type, entity_id=entity_id, comment="hello", created_by="u"))
    db.add(EntitySubscriptionDb(entity_type=entity_type, entity_id=entity_id, subscriber_email="sub@example.com"))
    db.add(QualityItemDb(entity_type=entity_type, entity_id=entity_id, dimension="accuracy", score_percent=90.0))
    db.add(MaturitySnapshotDb(entity_type=entity_type, entity_id=entity_id, total_levels=3))
    db.add(EntitySemanticLinkDb(entity_type=entity_type, entity_id=entity_id, iri=LINK_IRI))
    db.add(RdfTripleDb(subject_uri=f"urn:ontos:{entity_type}:{entity_id}", predicate_uri=LINK_PREDICATE,
                       object_value=LINK_IRI, context_name="urn:semantic-links"))
    db.commit()


def _triples(db: Session, entity_type: str, entity_id: str) -> int:
    return db.query(RdfTripleDb).filter(RdfTripleDb.subject_uri == f"urn:ontos:{entity_type}:{entity_id}").count()


def _count(db: Session, entity_type: str, entity_id: str) -> int:
    return sum(
        db.query(model).filter(model.entity_type == entity_type, model.entity_id == entity_id).count()
        for model in KINDS
    )


@pytest.fixture
def shared_note(db_session):
    note = RichTextMetadataDb(
        entity_type="data_domain", entity_id=SHARED_ENTITY_ID, title="shared",
        content_markdown="c", is_shared=True,
    )
    db_session.add(note)
    db_session.commit()
    return note


@pytest.fixture
def no_file_deletes(monkeypatch):
    """Record the document paths queued for deletion instead of touching a volume."""
    queued = []
    from src.controller import metadata_manager as mm

    monkeypatch.setattr(
        mm.MetadataManager, "delete_document_files_after_commit",
        lambda self, db, paths, ws=None: queued.extend(paths),
    )
    return queued


def _assert_cleaned(db, entity_type, entity_id, shared_note, queued):
    assert _count(db, entity_type, entity_id) == 0
    assert _triples(db, entity_type, entity_id) == 0, "the link's triple leaves the graph store too"
    assert db.get(RichTextMetadataDb, shared_note.id) is not None, "shared library note must stay"
    assert queued == [f"/Volumes/x/uploads/{entity_type}/{entity_id}/f.txt"]


class TestHelper:
    def test_removes_every_kind_and_reports_counts(self, db_session, shared_note, no_file_deletes):
        _seed(db_session, "data_product", "p1", str(shared_note.id))
        _seed(db_session, "data_product", "p2", str(shared_note.id))

        removed = remove_entity_data(db_session, entity_type="data_product", entity_id="p1")
        db_session.commit()

        assert removed == {
            "rich_texts": 1, "links": 1, "documents": 1, "attachments": 1, "cost_items": 1, "tags": 1,
            "comments": 1, "subscriptions": 1, "quality_items": 1, "maturity_snapshots": 1, "semantic_links": 1,
        }
        _assert_cleaned(db_session, "data_product", "p1", shared_note, no_file_deletes)
        assert _count(db_session, "data_product", "p2") == SEEDED, "other entities keep theirs"
        assert _triples(db_session, "data_product", "p2") == 1

    def test_batches_many_ids(self, db_session, shared_note, no_file_deletes):
        from src.controller.entity_data_cleanup import remove_entities_data
        ids = [f"c{i}" for i in range(3)]
        for entity_id in ids:
            _seed(db_session, "concept", entity_id, str(shared_note.id))

        removed = remove_entities_data(db_session, entity_type="concept", entity_ids=ids + [ids[0], None])
        db_session.commit()

        assert removed["rich_texts"] == 3 and removed["tags"] == 3
        assert all(_count(db_session, "concept", entity_id) == 0 for entity_id in ids)
        assert len(no_file_deletes) == 3

    def test_move_rekeys_the_rows(self, db_session, shared_note):
        from src.controller.entity_data_cleanup import move_entity_data
        _seed(db_session, "concept", "old", str(shared_note.id))

        moved = move_entity_data(db_session, entity_type="concept", from_id="old", to_id="new")
        db_session.commit()

        assert sum(moved.values()) == SEEDED
        assert _count(db_session, "concept", "old") == 0
        assert _count(db_session, "concept", "new") == SEEDED
        assert _triples(db_session, "concept", "old") == 0 and _triples(db_session, "concept", "new") == 1


class TestDeletePaths:
    def test_product_delete(self, db_session, shared_note, no_file_deletes):
        pid = str(uuid.uuid4())
        db_session.add(DataProductDb(id=pid, status="draft", name="P"))
        db_session.commit()
        _seed(db_session, "data_product", pid, str(shared_note.id))

        assert DataProductsManager(db=db_session).delete_product(pid, user="u") is True

        _assert_cleaned(db_session, "data_product", pid, shared_note, no_file_deletes)

    def test_draft_discard(self, db_session, shared_note, no_file_deletes):
        pid = str(uuid.uuid4())
        db_session.add(DataProductDb(id=pid, status="draft", name="Draft", draft_owner_id="u"))
        db_session.commit()
        _seed(db_session, "data_product", pid, str(shared_note.id))

        assert DataProductsManager(db=db_session).discard_personal_draft(db_session, pid, "u") is True

        _assert_cleaned(db_session, "data_product", pid, shared_note, no_file_deletes)

    def test_contract_delete(self, db_session, shared_note, no_file_deletes):
        cid = str(uuid.uuid4())
        db_session.add(DataContractDb(id=cid, name="C", version="1.0.0", status="draft", created_by="u"))
        db_session.commit()
        _seed(db_session, "data_contract", cid, str(shared_note.id))

        DataContractsManager(data_dir=Path("/tmp")).delete_contract_from_db(db_session, cid, current_user="u")
        db_session.commit()

        _assert_cleaned(db_session, "data_contract", cid, shared_note, no_file_deletes)

    def test_domain_delete_cleans_cascaded_children(self, db_session, shared_note, no_file_deletes):
        parent = data_domain_repo.create(db=db_session, obj_in=DataDomainCreate(name="Parent"))
        db_session.commit()
        child = data_domain_repo.create(db=db_session, obj_in=DataDomainCreate(name="Child", parent_id=parent.id))
        db_session.commit()
        for did in (str(parent.id), str(child.id)):
            _seed(db_session, "data_domain", did, str(shared_note.id))

        DataDomainManager(repository=data_domain_repo).delete_domain(db_session, parent.id, "u")
        db_session.commit()

        for did in (str(parent.id), str(child.id)):
            assert _count(db_session, "data_domain", did) == 0
        assert db_session.get(RichTextMetadataDb, shared_note.id) is not None
        assert len(no_file_deletes) == 2

    def test_compliance_policy_delete(self, db_session, shared_note, no_file_deletes):
        pol = CompliancePolicyDb(id=str(uuid.uuid4()), name="Pol", rule="MATCH (o:Object) ASSERT true")
        db_session.add(pol)
        db_session.commit()
        _seed(db_session, "compliance_policy", pol.id, str(shared_note.id))

        assert ComplianceManager().delete_policy(db_session, pol.id, current_user="u") is True

        _assert_cleaned(db_session, "compliance_policy", pol.id, shared_note, no_file_deletes)

    def test_cleanup_does_not_commit(self, db_session, shared_note, no_file_deletes):
        """The rows go with the delete's transaction: rolled back, they are all still there."""
        _seed(db_session, "data_product", "p9", str(shared_note.id))

        savepoint = db_session.begin_nested()
        remove_entity_data(db_session, entity_type="data_product", entity_id="p9")
        assert _count(db_session, "data_product", "p9") == 0
        savepoint.rollback()

        assert _count(db_session, "data_product", "p9") == SEEDED
        assert _triples(db_session, "data_product", "p9") == 1


def test_deleting_a_missing_product_touches_nothing(db_session, shared_note, no_file_deletes):
    """Orphaned rows under an id with no product stay until a real delete; nothing is queued on the session."""
    _seed(db_session, "data_product", "ghost", str(shared_note.id))

    assert DataProductsManager(db=db_session).delete_product("ghost", user="u") is False

    assert _count(db_session, "data_product", "ghost") == SEEDED
    assert no_file_deletes == []


class TestIssue1483:
    """The per-entity tables #1482 left out: comments, subscriptions, quality, maturity, semantic links."""

    def test_a_contract_takes_its_schema_and_property_links_along(self, db_session, shared_note, no_file_deletes):
        cid = str(uuid.uuid4())
        other = str(uuid.uuid4())
        db_session.add(DataContractDb(id=cid, name="C", version="1.0.0", status="draft", created_by="u"))
        db_session.commit()
        _seed(db_session, "data_contract", cid, str(shared_note.id))
        for entity_type, entity_id in (("data_contract_schema", f"{cid}#orders"),
                                       ("data_contract_property", f"{cid}#orders#id"),
                                       ("data_contract_schema", f"{other}#orders")):
            db_session.add(EntitySemanticLinkDb(entity_type=entity_type, entity_id=entity_id, iri=LINK_IRI))
        db_session.commit()

        DataContractsManager(data_dir=Path("/tmp")).delete_contract_from_db(db_session, cid, current_user="u")
        db_session.commit()

        _assert_cleaned(db_session, "data_contract", cid, shared_note, no_file_deletes)
        left = {(r.entity_type, r.entity_id) for r in db_session.query(EntitySemanticLinkDb).all()}
        assert left == {("data_contract_schema", f"{other}#orders")}, "only another contract's link stays"

    def test_the_change_log_is_kept(self, db_session, shared_note, no_file_deletes):
        pid = str(uuid.uuid4())
        db_session.add(DataProductDb(id=pid, status="draft", name="P"))
        db_session.add(ChangeLogDb(entity_type="data_product", entity_id=pid, action="CREATE", username="u"))
        db_session.commit()
        _seed(db_session, "data_product", pid, str(shared_note.id))

        assert DataProductsManager(db=db_session).delete_product(pid, user="u") is True

        import json
        entries = {c.action: c for c in db_session.query(ChangeLogDb).filter(ChangeLogDb.entity_id == pid).all()}
        assert {"CREATE", "DELETE"} <= set(entries), "the history stays"
        removed = json.loads(entries["DELETE"].details_json)["removed"]
        assert removed["comments"] == 1 and removed["semantic_links"] == 1, "the delete entry keeps the counts"

    def test_the_domain_delete_entry_sums_the_counts_of_its_children(self, db_session, shared_note, no_file_deletes):
        import json
        parent = data_domain_repo.create(db=db_session, obj_in=DataDomainCreate(name="P1483"))
        db_session.commit()
        child = data_domain_repo.create(db=db_session, obj_in=DataDomainCreate(name="C1483", parent_id=parent.id))
        db_session.commit()
        for did in (str(parent.id), str(child.id)):
            _seed(db_session, "data_domain", did, str(shared_note.id))

        DataDomainManager(repository=data_domain_repo).delete_domain(db_session, parent.id, "u")
        db_session.commit()

        entry = db_session.query(ChangeLogDb).filter(ChangeLogDb.entity_id == str(parent.id),
                                                     ChangeLogDb.action == "DELETE").one()
        details = json.loads(entry.details_json)
        assert details["removed"]["comments"] == 2 and details["domains_deleted"] == 2

    def test_the_in_memory_graph_forgets_the_links_only_after_the_commit(self, db_session, shared_note,
                                                                           no_file_deletes, monkeypatch):
        from unittest.mock import MagicMock

        from src.common import app_state

        graph = MagicMock()
        monkeypatch.setattr(app_state, "get_app_state_manager",
                            lambda name: graph if name == "semantic_models_manager" else None)
        _seed(db_session, "data_product", "p1", str(shared_note.id))
        _seed(db_session, "data_product", "p2", str(shared_note.id))

        savepoint = db_session.begin_nested()
        remove_entity_data(db_session, entity_type="data_product", entity_id="p2")
        savepoint.rollback()
        remove_entity_data(db_session, entity_type="data_product", entity_id="p1")
        graph.forget_entity_semantic_links.assert_not_called()
        db_session.commit()

        graph.forget_entity_semantic_links.assert_called_once_with([("data_product", "p1", LINK_IRI)])
        assert _count(db_session, "data_product", "p2") == SEEDED, "the rolled-back delete keeps everything"

    def test_a_moved_concept_keeps_its_links_in_the_graph(self, db_session, shared_note, monkeypatch):
        from unittest.mock import MagicMock

        from src.common import app_state
        from src.controller.entity_data_cleanup import move_entity_data

        graph = MagicMock()
        monkeypatch.setattr(app_state, "get_app_state_manager",
                            lambda name: graph if name == "semantic_models_manager" else None)
        _seed(db_session, "concept", "old", str(shared_note.id))

        move_entity_data(db_session, entity_type="concept", from_id="old", to_id="new")
        db_session.commit()

        graph.forget_entity_semantic_links.assert_called_once_with([("concept", "old", LINK_IRI)])
        graph.learn_entity_semantic_links.assert_called_once_with([("concept", "new", LINK_IRI)])

    def test_a_move_onto_an_entity_with_the_same_rows_keeps_one_of_each(self, db_session, shared_note):
        """Isaac review: subscriptions, tags, links and triples are unique per entity; a move onto an id that
        already has them must not raise. Moved triples name their new entity (source_identifier)."""
        from src.controller.entity_data_cleanup import move_entity_data
        _seed(db_session, "concept", "old", str(shared_note.id))
        old_tag = db_session.query(EntityTagAssociationDb).filter(EntityTagAssociationDb.entity_id == "old").one()
        db_session.add(EntitySubscriptionDb(entity_type="concept", entity_id="new", subscriber_email="sub@example.com"))
        db_session.add(EntityTagAssociationDb(tag_id=old_tag.tag_id, entity_type="concept", entity_id="new",
                                              assigned_by="u"))
        db_session.add(EntitySemanticLinkDb(entity_type="concept", entity_id="new", iri=LINK_IRI))
        db_session.add(RdfTripleDb(subject_uri="urn:ontos:concept:new", predicate_uri=LINK_PREDICATE,
                                   object_value=LINK_IRI, context_name="urn:semantic-links"))
        db_session.add(RdfTripleDb(subject_uri="urn:ontos:concept:old", predicate_uri=LINK_PREDICATE,
                                   object_value="http://example.com/o#Other", context_name="urn:semantic-links",
                                   source_identifier="concept:old"))
        db_session.add(EntitySemanticLinkDb(entity_type="concept", entity_id="old", iri="http://example.com/o#Other"))
        db_session.commit()

        move_entity_data(db_session, entity_type="concept", from_id="old", to_id="new")
        db_session.commit()

        assert _count(db_session, "concept", "old") == 0
        def n(model):
            return db_session.query(model).filter(model.entity_type == "concept", model.entity_id == "new").count()
        assert n(EntitySubscriptionDb) == 1 and n(EntityTagAssociationDb) == 1 and n(EntitySemanticLinkDb) == 2
        moved = db_session.query(RdfTripleDb).filter(RdfTripleDb.subject_uri == "urn:ontos:concept:new").all()
        assert sorted(t.object_value for t in moved) == ["http://example.com/o#Other", LINK_IRI]
        assert {t.source_identifier for t in moved if t.object_value.endswith("Other")} == {"concept:new"}

    def test_a_contract_whose_id_prefixes_another_keeps_the_other_contracts_links(self, db_session, shared_note,
                                                                                   no_file_deletes):
        """Isaac review: links are keyed ``{contractId}#...``; deleting contract ``A`` must not take contract
        ``A#x``'s schema links (``A#x#orders``)."""
        short, longer = f"c-{uuid.uuid4().hex[:6]}", None
        longer = f"{short}#x"
        for cid in (short, longer):
            db_session.add(DataContractDb(id=cid, name=cid, version="1.0.0", status="draft", created_by="u"))
        db_session.add(EntitySemanticLinkDb(entity_type="data_contract_schema", entity_id=f"{short}#orders", iri=LINK_IRI))
        db_session.add(EntitySemanticLinkDb(entity_type="data_contract_schema", entity_id=f"{longer}#orders", iri=LINK_IRI))
        db_session.commit()

        remove_entity_data(db_session, entity_type="data_contract", entity_id=short)
        db_session.commit()

        left = [r.entity_id for r in db_session.query(EntitySemanticLinkDb).all()]
        assert left == [f"{longer}#orders"]

    def test_many_contracts_at_once_stay_within_the_bind_limits(self, db_session, no_file_deletes):
        from src.controller.entity_data_cleanup import remove_entities_data
        ids = [f"k{i}" for i in range(450)]
        for cid in ids[:3]:
            db_session.add(EntitySemanticLinkDb(entity_type="data_contract_property", entity_id=f"{cid}#s#p", iri=LINK_IRI))
        db_session.commit()

        removed = remove_entities_data(db_session, entity_type="data_contract", entity_ids=ids)
        db_session.commit()

        assert removed["semantic_links"] == 3
