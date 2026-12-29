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
            "compliance_values": 0, "wizard_sessions": 0, "term_mappings": 0, "relationships": 0,
            "access_grants_ended": 0, "access_requests_cancelled": 0,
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

    def test_contract_draft_discard(self, db_session, shared_note, no_file_deletes):
        """A discarded contract draft takes its rows along, as a contract delete does;
        a contract created later with the same id starts with none of them."""
        from src.db_models.domain_associations import EntityDomainAssociationDb

        domain = data_domain_repo.create(db=db_session, obj_in=DataDomainCreate(name="Draft domain"))
        cid = str(uuid.uuid4())
        db_session.add(DataContractDb(id=cid, name="Draft", version="1.0.0", status="draft",
                                      created_by="u", draft_owner_id="u"))
        db_session.add(EntityDomainAssociationDb(domain_id=domain.id, entity_type="data_contract", entity_id=cid))
        db_session.commit()
        _seed(db_session, "data_contract", cid, str(shared_note.id))
        assert _count(db_session, "data_contract", cid) == SEEDED

        assert DataContractsManager(data_dir=Path("/tmp")).discard_personal_draft(db_session, cid, "u") is True

        assert db_session.get(DataContractDb, cid) is None
        _assert_cleaned(db_session, "data_contract", cid, shared_note, no_file_deletes)
        assert db_session.query(EntityDomainAssociationDb).filter(
            EntityDomainAssociationDb.entity_type == "data_contract",
            EntityDomainAssociationDb.entity_id == cid,
        ).count() == 0

        db_session.add(DataContractDb(id=cid, name="Again", version="1.0.0", status="draft", created_by="v"))
        db_session.commit()
        assert _count(db_session, "data_contract", cid) == 0, "a new contract with the same id inherits nothing"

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

    def test_no_ids_gives_every_count_key(self, db_session):
        """Isaac review: the counts have the same keys whether or not there are ids."""
        from src.controller.entity_data_cleanup import remove_entities_data
        empty = remove_entities_data(db_session, entity_type="data_product", entity_ids=[])
        one = remove_entities_data(db_session, entity_type="data_product", entity_ids=["nope"])
        assert set(empty) == set(one) and all(v == 0 for v in empty.values())

    def test_a_link_triple_without_its_link_row_goes_too(self, db_session, no_file_deletes):
        """Isaac review: a stray link triple of the deleted entity must not be inherited by a new one."""
        db_session.add(RdfTripleDb(subject_uri="urn:ontos:data_product:stray", predicate_uri=LINK_PREDICATE,
                                   object_value=LINK_IRI, context_name="urn:semantic-links"))
        db_session.commit()

        remove_entity_data(db_session, entity_type="data_product", entity_id="stray")
        db_session.commit()

        assert _triples(db_session, "data_product", "stray") == 0

    def test_a_child_id_matching_only_by_case_is_left_alone(self, db_session, no_file_deletes):
        """Isaac review: SQLite's LIKE ignores the case; a schema link of ``a`` must not break deleting ``A``."""
        db_session.add(EntitySemanticLinkDb(entity_type="data_contract_schema", entity_id="ab#orders", iri=LINK_IRI))
        db_session.commit()

        remove_entity_data(db_session, entity_type="data_contract", entity_id="AB")
        db_session.commit()

        assert [r.entity_id for r in db_session.query(EntitySemanticLinkDb).all()] == ["ab#orders"]

    def test_the_link_move_count_leaves_out_dropped_duplicates(self, db_session):
        """Isaac review: a link the target already has is dropped, not moved, as for the other kinds."""
        from src.controller.entity_data_cleanup import move_entity_data
        for entity_id in ("old", "new"):
            db_session.add(EntitySemanticLinkDb(entity_type="concept", entity_id=entity_id, iri=LINK_IRI))
        db_session.add(EntitySemanticLinkDb(entity_type="concept", entity_id="old", iri="http://example.com/o#Other"))
        db_session.commit()

        moved = move_entity_data(db_session, entity_type="concept", from_id="old", to_id="new")

        assert moved["semantic_links"] == 1


# ------------------------------------------------- #1483 decisions: wizard sessions, term mappings, relationships, access

def _workflow(db: Session) -> str:
    from src.db_models.process_workflows import ProcessWorkflowDb
    wf = ProcessWorkflowDb(name=f"wf {uuid.uuid4().hex[:6]}", trigger_config="{}")
    db.add(wf)
    db.flush()
    return wf.id


def _suggestion(db: Session, entity_type: str, entity_id: str):
    from src.db_models.term_mappings import MappingApplyRunDb, MappingSuggestionDb
    run = MappingApplyRunDb()
    db.add(run)
    db.flush()
    row = MappingSuggestionDb(run_id=run.id, source_entity_type=entity_type, source_entity_id=entity_id,
                              suggestion_kind="entity_assignment", target_concept_iri=LINK_IRI)
    db.add(row)
    return row


def _relationship(db: Session, source, target, kind="relatedTo"):
    from src.db_models.entity_relationships import EntityRelationshipDb
    row = EntityRelationshipDb(source_type=source[0], source_id=source[1], target_type=target[0], target_id=target[1],
                               relationship_type=kind)
    db.add(row)
    return row


class TestIssue1483Decisions:
    """Lars's decisions on #1483: wizard sessions, term mappings and relationships of the entity are removed;
    access grants and requests are ended (revoked / cancelled, the rows kept as the audit), never deleted."""

    def test_product_delete_removes_sessions_mappings_and_relationships(self, db_session, no_file_deletes):
        from src.db_models.agreement_wizard_sessions import AgreementWizardSessionDb
        from src.db_models.data_products import OutputPortDb
        from src.db_models.entity_relationships import EntityRelationshipDb
        from src.db_models.term_mappings import MappingSuggestionDb

        pid, other = str(uuid.uuid4()), str(uuid.uuid4())
        db_session.add(DataProductDb(id=pid, status="draft", name="P"))
        db_session.add(DataProductDb(id=other, status="draft", name="Q"))
        db_session.flush()
        port = OutputPortDb(product_id=pid, name="orders", version="1.0.0")
        db_session.add(port)
        db_session.flush()
        wf = _workflow(db_session)
        for entity_id in (pid, other):
            db_session.add(AgreementWizardSessionDb(workflow_id=wf, entity_type="data_product", entity_id=entity_id))
            _suggestion(db_session, "data_product", entity_id)
        _relationship(db_session, ("DataProduct", pid), ("DataDomain", "d1"))
        _relationship(db_session, ("DataDomain", "d1"), ("DataProduct", pid), kind="contains")
        _relationship(db_session, ("OutputPort", str(port.id)), ("Table", str(uuid.uuid4())))
        kept = _relationship(db_session, ("DataProduct", other), ("DataDomain", "d1"))
        db_session.commit()

        assert DataProductsManager(db=db_session).delete_product(pid, user="admin@example.com") is True

        assert [s.entity_id for s in db_session.query(AgreementWizardSessionDb).all()] == [other]
        assert [s.source_entity_id for s in db_session.query(MappingSuggestionDb).all()] == [other]
        assert [r.id for r in db_session.query(EntityRelationshipDb).all()] == [kept.id]
        import json
        entry = db_session.query(ChangeLogDb).filter(ChangeLogDb.entity_id == pid, ChangeLogDb.action == "DELETE").one()
        removed = json.loads(entry.details_json)["removed"]
        assert (removed["wizard_sessions"], removed["term_mappings"], removed["relationships"]) == (1, 1, 3)

    def test_a_contract_takes_its_schema_mappings_but_not_a_longer_contracts(self, db_session, no_file_deletes):
        from src.controller.entity_data_cleanup import remove_entity_data
        from src.db_models.term_mappings import MappingSuggestionDb

        db_session.add(DataContractDb(id="A#x", name="other", version="1", status="draft"))
        for entity_type, entity_id in (("data_contract", "A"), ("data_contract_schema", "A#orders"),
                                       ("data_contract_property", "A#orders#id"),
                                       ("data_contract_schema", "A#x#orders")):
            _suggestion(db_session, entity_type, entity_id)
        db_session.commit()

        removed = remove_entity_data(db_session, entity_type="data_contract", entity_id="A")
        db_session.commit()

        assert removed["term_mappings"] == 3
        assert [s.source_entity_id for s in db_session.query(MappingSuggestionDb).all()] == ["A#x#orders"]

    def test_an_asset_takes_its_relationships_under_its_own_type(self, db_session, no_file_deletes):
        from src.controller.entity_data_cleanup import remove_entity_data
        from src.db_models.assets import AssetDb, AssetTypeDb
        from src.db_models.entity_relationships import EntityRelationshipDb

        asset_type = AssetTypeDb(name=f"Metric View {uuid.uuid4().hex[:4]}", category="data")
        db_session.add(asset_type)
        db_session.flush()
        asset = AssetDb(name="mv", asset_type_id=asset_type.id, platform="databricks")
        db_session.add(asset)
        db_session.flush()
        aid, typed = str(asset.id), asset_type.name.replace(" ", "")
        _relationship(db_session, ("DataProduct", "p1"), (typed, aid), kind="hasDataset")
        _relationship(db_session, (asset_type.name, aid), ("Table", str(uuid.uuid4())))  # stored without spaces
        kept = [_relationship(db_session, ("DataProduct", aid), ("DataDomain", "d1")),  # a product's, same id
                _relationship(db_session, ("System", aid), ("DataDomain", "d1"))]  # another type, same id
        gone = str(uuid.uuid4())  # an asset already gone: any non-dedicated type
        _relationship(db_session, ("Table", gone), ("DataDomain", "d1"))
        db_session.commit()

        assert remove_entity_data(db_session, entity_type="asset", entity_id=aid)["relationships"] == 2
        assert remove_entity_data(db_session, entity_type="asset", entity_id=gone)["relationships"] == 1
        db_session.commit()
        assert sorted(str(r.id) for r in db_session.query(EntityRelationshipDb).all()) == sorted(str(k.id) for k in kept)

    def test_an_asset_whose_type_name_is_blank_still_takes_its_relationships(self, db_session, no_file_deletes):
        """Isaac review: a type name with no letters left (blank) falls back to any non-dedicated type."""
        from src.db_models.assets import AssetDb, AssetTypeDb
        from src.db_models.entity_relationships import EntityRelationshipDb

        asset_type = AssetTypeDb(name="   ", category="data")
        db_session.add(asset_type)
        db_session.flush()
        asset = AssetDb(name="blank", asset_type_id=asset_type.id, platform="databricks")
        db_session.add(asset)
        db_session.flush()
        aid = str(asset.id)
        _relationship(db_session, ("Table", aid), ("DataDomain", "d1"))
        db_session.commit()

        assert remove_entity_data(db_session, entity_type="asset", entity_id=aid)["relationships"] == 1
        db_session.commit()
        assert db_session.query(EntityRelationshipDb).count() == 0

    def test_nested_contract_ids_deleted_together_take_all_their_children(self, db_session, no_file_deletes):
        from src.controller.entity_data_cleanup import remove_entities_data
        from src.db_models.term_mappings import MappingSuggestionDb

        for cid in ("N", "N#x"):
            db_session.add(DataContractDb(id=cid, name=cid, version="1", status="draft"))
        for entity_id in ("N#orders", "N#x#orders"):
            _suggestion(db_session, "data_contract_schema", entity_id)
            db_session.add(EntitySemanticLinkDb(entity_type="data_contract_schema", entity_id=entity_id, iri=LINK_IRI))
        db_session.commit()

        removed = remove_entities_data(db_session, entity_type="data_contract", entity_ids=["N", "N#x"])
        db_session.commit()
        assert removed["term_mappings"] == 2 and removed["semantic_links"] == 2
        assert db_session.query(MappingSuggestionDb).count() == 0

    def test_access_is_ended_not_deleted_and_revoked_after_the_commit(self, db_session, no_file_deletes, monkeypatch):
        from datetime import datetime, timedelta, timezone

        from src.controller.access_grants_manager import AccessGrantsManager
        from src.controller.entity_data_cleanup import remove_entity_data
        from src.db_models.access_grants import AccessGrantDb, AccessGrantRequestDb

        revoked, closed = [], []
        monkeypatch.setattr(AccessGrantsManager, "_notify_grant_revoked",
                            lambda self, db, grant, reason=None: revoked.append((grant.grantee_email, reason)))
        monkeypatch.setattr(AccessGrantsManager, "close_request_workflows",
                            lambda self, db, request_id, closed_by=None, except_execution=None: closed.append(
                                (str(request_id), closed_by)) or [])
        later = datetime.now(timezone.utc) + timedelta(days=30)
        pid = str(uuid.uuid4())

        def grant(email, status="active", entity_id=pid):
            db_session.add(AccessGrantDb(grantee_email=email, entity_type="data_product", entity_id=entity_id,
                                         expires_at=later, status=status))

        def request(email, status="pending"):
            row = AccessGrantRequestDb(requester_email=email, entity_type="data_product", entity_id=pid,
                                       requested_duration_days=30, status=status)
            db_session.add(row)
            return row

        grant("ana@example.com")
        grant("old@example.com", status="revoked")
        grant("bob@example.com", entity_id=str(uuid.uuid4()))  # another product's
        pending = request("cid@example.com")
        request("dan@example.com", status="approved")
        db_session.commit()

        removed = remove_entity_data(db_session, entity_type="data_product", entity_id=pid, user="admin@example.com")
        assert removed["access_grants_ended"] == 1 and removed["access_requests_cancelled"] == 1
        assert revoked == [], "the revocation runs only once the delete commits"
        assert closed == [(str(pending.id), "admin@example.com")]
        db_session.commit()

        assert revoked == [("ana@example.com", "The data product was deleted")]
        rows = {g.grantee_email: g for g in db_session.query(AccessGrantDb).all()}
        assert len(rows) == 3, "grants are never deleted"
        assert rows["ana@example.com"].status == "revoked" and rows["ana@example.com"].revoked_by == "admin@example.com"
        assert rows["ana@example.com"].revocation_reason == "The data product was deleted"
        assert rows["bob@example.com"].status == "active"
        reqs = {r.requester_email: r for r in db_session.query(AccessGrantRequestDb).all()}
        assert reqs["cid@example.com"].status == "cancelled" and reqs["cid@example.com"].handled_by == "admin@example.com"
        assert reqs["dan@example.com"].status == "approved"

    def test_a_rolled_back_delete_keeps_the_access(self, db_session, no_file_deletes, monkeypatch):
        from datetime import datetime, timedelta, timezone

        from src.controller.access_grants_manager import AccessGrantsManager
        from src.controller.entity_data_cleanup import remove_entity_data
        from src.db_models.access_grants import AccessGrantDb

        revoked = []
        monkeypatch.setattr(AccessGrantsManager, "_notify_grant_revoked",
                            lambda self, db, grant, reason=None: revoked.append(grant.id))
        pid = str(uuid.uuid4())
        db_session.add(AccessGrantDb(grantee_email="ana@example.com", entity_type="data_product", entity_id=pid,
                                     expires_at=datetime.now(timezone.utc) + timedelta(days=3), status="active"))
        db_session.commit()
        savepoint = db_session.begin_nested()  # a delete that fails after the cleanup (as in an asset cascade)
        remove_entity_data(db_session, entity_type="data_product", entity_id=pid)
        savepoint.rollback()
        db_session.commit()
        assert revoked == []
        assert db_session.query(AccessGrantDb).one().status == "active"


# --- Compliance template values (#731) -------------------------------------------------
# No foreign key to the entity: left behind, a deleted entity's values keep the field and
# template locked (409). They are stored under the template's entity type, which for some
# kinds isn't the delete's name for them.

def _compliance_value(db, template_type: str, entity_id: str, *, field=None, value="gold"):
    from src.db_models.compliance_templates import (
        ComplianceTemplateDb, ComplianceTemplateFieldDb, ComplianceTemplateValueDb,
    )
    if field is None:
        template = ComplianceTemplateDb(name=f"T {uuid.uuid4().hex[:6]}", entity_type=template_type)
        db.add(template)
        db.flush()
        field = ComplianceTemplateFieldDb(template_id=template.id, key="tier", label="Tier", reference_id="tier",
                                          value_type="string")
        db.add(field)
        db.flush()
    db.add(ComplianceTemplateValueDb(field_id=field.id, entity_type=template_type, entity_id=entity_id,
                                     value=value))
    db.commit()
    return field


def _compliance_values(db, entity_id: str) -> list:
    from src.db_models.compliance_templates import ComplianceTemplateValueDb
    return [(v.entity_type, v.value) for v in db.query(ComplianceTemplateValueDb).filter(
        ComplianceTemplateValueDb.entity_id == entity_id).all()]


class TestComplianceValues:
    def test_a_product_delete_takes_its_values_and_unlocks_the_field(self, db_session, no_file_deletes):
        from src.controller.compliance_templates_manager import ComplianceTemplatesManager
        from src.db_models.compliance_templates import ComplianceTemplateValueDb
        pid, other = str(uuid.uuid4()), str(uuid.uuid4())
        db_session.add(DataProductDb(id=pid, status="draft", name="P"))
        db_session.commit()
        field = _compliance_value(db_session, "data_product", pid)
        _compliance_value(db_session, "data_product", other, field=field, value="silver")  # another product's
        _compliance_value(db_session, "data_contract", pid)  # another kind with the same id stays

        assert DataProductsManager(db=db_session).delete_product(pid, user="u") is True

        assert _compliance_values(db_session, pid) == [("data_contract", "gold")]
        assert _compliance_values(db_session, other) == [("data_product", "silver")]
        db_session.query(ComplianceTemplateValueDb).filter(ComplianceTemplateValueDb.entity_id == other).delete()
        ComplianceTemplatesManager().delete_field(db_session, field_id=field.id)  # no 409 any more

    def test_a_contract_delete_takes_its_values(self, db_session, no_file_deletes):
        cid = str(uuid.uuid4())
        db_session.add(DataContractDb(id=cid, name="C", version="1.0.0", status="draft", created_by="u"))
        db_session.commit()
        _compliance_value(db_session, "data_contract", cid)

        DataContractsManager(data_dir=Path("/tmp")).delete_contract_from_db(db_session, cid, current_user="u")
        db_session.commit()

        assert _compliance_values(db_session, cid) == []

    def test_a_domain_delete_takes_the_values_stored_under_domain(self, db_session, no_file_deletes):
        domain = data_domain_repo.create(db=db_session, obj_in=DataDomainCreate(name="Compliance domain"))
        db_session.commit()
        did = str(domain.id)
        _compliance_value(db_session, "domain", did)

        DataDomainManager(repository=data_domain_repo).delete_domain(db_session, domain.id, "u")
        db_session.commit()

        assert _compliance_values(db_session, did) == []

    @pytest.mark.parametrize("template_type", ["table", "view", "metric_view"])
    def test_an_asset_delete_takes_the_values_stored_under_its_asset_type(self, db_session, no_file_deletes,
                                                                         template_type):
        from src.controller.entity_data_cleanup import remove_entity_rows
        aid = str(uuid.uuid4())
        _compliance_value(db_session, template_type, aid)
        _compliance_value(db_session, "data_product", aid)  # a product with the same id keeps its own

        removed, _ = remove_entity_rows(db_session, entity_type="asset", entity_id=aid)
        db_session.commit()

        assert removed["compliance_values"] == 1
        assert _compliance_values(db_session, aid) == [("data_product", "gold")]

    def test_a_concept_delete_takes_the_values_stored_under_ontology_concept(self, db_session, no_file_deletes):
        iri = "http://example.com/c#gone"
        _compliance_value(db_session, "ontology_concept", iri)

        assert remove_entity_data(db_session, entity_type="concept", entity_id=iri)["compliance_values"] == 1
        db_session.commit()

        assert _compliance_values(db_session, iri) == []

    def test_a_move_rekeys_the_values_and_keeps_the_targets_own(self, db_session):
        from src.controller.entity_data_cleanup import move_entity_data
        old, new = "http://example.com/c#old", "http://example.com/c#new"
        tier = _compliance_value(db_session, "ontology_concept", old, value="from-old")
        _compliance_value(db_session, "ontology_concept", new, field=tier, value="target's")  # same field
        _compliance_value(db_session, "ontology_concept", old, value="moved")  # another field

        moved = move_entity_data(db_session, entity_type="concept", from_id=old, to_id=new)
        db_session.commit()

        assert moved["compliance_values"] == 1
        assert _compliance_values(db_session, old) == []
        assert sorted(_compliance_values(db_session, new)) == [("ontology_concept", "moved"),
                                                               ("ontology_concept", "target's")]


def test_nested_property_cleanup_removes_links_metadata_and_suggestions_only_for_owner(db_session, no_file_deletes):
    from src.utils.semantic_property_identity import property_entity_id
    from src.db_models.term_mappings import MappingSuggestionDb
    ids = ['c_%', 'c_OTHER']
    paths = [property_entity_id(cid, 's#/%', ['payload', 'id/#%.']) for cid in ids]
    for entity_id in paths:
        db_session.add(EntitySemanticLinkDb(entity_type='data_contract_property', entity_id=entity_id, iri=LINK_IRI))
        db_session.add(RichTextMetadataDb(entity_type='data_contract_property', entity_id=entity_id,
                                         title='Property notes', content_markdown='Notes', created_by='u'))
        _suggestion(db_session, 'data_contract_property', entity_id)
    db_session.commit()
    removed = remove_entity_data(db_session, entity_type='data_contract', entity_id=ids[0])
    db_session.commit()
    assert removed['semantic_links'] == 1
    assert removed['term_mappings'] == 1
    assert [row.entity_id for row in db_session.query(EntitySemanticLinkDb).all()] == paths[1:]
    assert [row.entity_id for row in db_session.query(RichTextMetadataDb).all()] == paths[1:]
    assert [row.source_entity_id for row in db_session.query(MappingSuggestionDb).all()] == paths[1:]
