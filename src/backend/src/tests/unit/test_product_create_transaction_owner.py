"""Who ends the transaction of a product create (#1386).

A single create commits once, in the caller's session. On the import path
(``commit=False``) nothing ``create_product`` calls commits or rolls back the
session: the import owns the transaction and isolates each product in a
savepoint.
"""
import uuid

import pytest
import yaml
from sqlalchemy.orm import Session

from src.controller.data_products_manager import DataProductsManager
from src.controller.tags_manager import TagsManager
from src.db_models.change_log import ChangeLogDb
from src.db_models.data_domains import DataDomain
from src.db_models.data_products import DataProductDb
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.db_models.tags import EntityTagAssociationDb, TagNamespaceDb
from src.models.tags import AssignedTagCreate


def _odps(name: str, **extra) -> dict:
    return {
        "apiVersion": "v1.0.0", "kind": "DataProduct", "name": name, "version": "1.0.0",
        "status": "draft", "productType": "sourceAligned", "owner": "test@example.com",
        **extra,
    }


@pytest.fixture
def commits(db_session, monkeypatch):
    """The commits of the test's session."""
    calls = []
    real = db_session.commit

    def counting():
        calls.append(1)
        return real()

    monkeypatch.setattr(db_session, "commit", counting)
    return calls


class _ReadOnlySession:
    """A manager session that may only be read: a write through it is a write
    outside the caller's transaction."""

    _WRITES = {"add", "add_all", "delete", "flush", "commit", "rollback", "begin_nested"}

    def __init__(self, session: Session):
        self._session = session

    def __getattr__(self, name):
        if name in self._WRITES:
            raise AssertionError(f"{name}() on the manager's own session")
        return getattr(self._session, name)


def _entity_rows(db_session, model, entity_id):
    return db_session.query(model).filter(model.entity_id == str(entity_id)).all()


def test_create_without_commit_commits_nothing(db_session, commits):
    """Tags (with the default namespace they need), the change log and an
    auto-created domain are all left to the caller's transaction."""
    assert db_session.query(TagNamespaceDb).count() == 0
    manager = DataProductsManager(db=db_session, tags_manager=TagsManager())

    created = manager.create_product(
        _odps("P A", tags=["imported-tag"], domain="New Domain"), user="a@b.com",
        create_missing_domains=True, create_missing_type=True, commit=False,
    )

    assert commits == []
    assert len(_entity_rows(db_session, EntityTagAssociationDb, created.id)) == 1
    actions = {row.action for row in _entity_rows(db_session, ChangeLogDb, created.id)}
    assert actions == {"CREATE", "TAGS_SET"}
    domain = db_session.query(DataDomain).filter(DataDomain.name == "New Domain").one()
    links = _entity_rows(db_session, EntityDomainAssociationDb, created.id)
    assert [link.domain_id for link in links] == [domain.id]


@pytest.mark.usefixtures("seeded_product_types")
def test_a_single_create_commits_once_in_the_callers_session(db_session, commits):
    """The tags go to the caller's session with the product, not to the
    manager's own, and the create commits once."""
    manager = DataProductsManager(
        db=_ReadOnlySession(db_session), tags_manager=TagsManager(),
    )
    TagsManager().get_or_create_default_namespace(db_session, user_email="a@b.com")
    commits.clear()

    created = manager.create_product(
        _odps("P A", tags=["single-tag"]), db=db_session, user="a@b.com",
    )

    assert commits == [1]
    assert [t.tag_name for t in created.tags] == ["single-tag"]
    assert len(_entity_rows(db_session, EntityTagAssociationDb, created.id)) == 1
    actions = {row.action for row in _entity_rows(db_session, ChangeLogDb, created.id)}
    assert actions == {"CREATE", "TAGS_SET"}


def test_tags_set_without_commit_creates_the_default_namespace_without_commit(
    db_session, commits,
):
    assert db_session.query(TagNamespaceDb).count() == 0

    TagsManager().set_tags_for_entity(
        db_session, entity_id=str(uuid.uuid4()), entity_type="data_product",
        tags=[AssignedTagCreate(tag_fqn="t1")], user_email="a@b.com", commit=False,
    )

    assert commits == []
    assert db_session.query(TagNamespaceDb).count() == 1


def test_a_domain_that_fails_to_be_created_leaves_the_product(db_session, monkeypatch):
    """The failed flush of an auto-created domain is rolled back on its own: the
    product is imported without that domain, and the next one with its own."""
    from src.controller.domain_export_adapter import domain_export_adapter

    real = domain_export_adapter.domain_repo.create

    def create(db, *, obj_in):
        if obj_in.name == "Broken":
            db.add(DataDomain(id=str(uuid.uuid4()), name=None, created_by="x"))
            db.flush()
        return real(db, obj_in=obj_in)

    monkeypatch.setattr(domain_export_adapter.domain_repo, "create", create)
    manager = DataProductsManager(db=db_session, tags_manager=TagsManager())
    content = yaml.safe_dump([_odps("P A", domain="Broken"), _odps("P B", domain="Fine")])

    result = manager.create_products_from_files(
        [("p.yaml", content.encode("utf-8"))], user="a@b.com", create_missing_domains=True,
    )

    assert [i.status for i in result.items] == ["created", "created"]
    a_id, b_id = (i.entity_id for i in result.items)
    assert _entity_rows(db_session, EntityDomainAssociationDb, a_id) == []
    assert len(_entity_rows(db_session, EntityDomainAssociationDb, b_id)) == 1
    names = sorted(n for (n,) in db_session.query(DataDomain.name))
    assert names == ["Fine"]
    assert sorted(n for (n,) in db_session.query(DataProductDb.name)) == ["P A", "P B"]
