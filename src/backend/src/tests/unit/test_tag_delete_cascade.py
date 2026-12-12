"""Deleting a tag that still has assignments removes the assignments in the same
transaction (#1539).

``entity_tag_associations.tag_id`` has no ``ON DELETE`` clause, so on PostgreSQL the
bare tag delete was refused by the foreign key and the route answered 500. SQLite
doesn't enforce the foreign key, so there the delete used to succeed and leave the
assignments behind. Both must end with no assignment for the tag, and the search
entries of the entities that lost it are rebuilt.

The PostgreSQL case runs when ``ONTOS_TEST_PG_DSN`` names a throwaway database
(a ``postgresql+psycopg2://`` URL); it makes and drops its own schema.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src.common.database import Base
from src.controller.tags_manager import TagsManager
from src.db_models.change_log import ChangeLogDb
from src.db_models.tags import EntityTagAssociationDb, TagDb
from src.repositories.tags_repository import seed_default_tags
from src.tests.unit.test_assign_tag_step_transaction import pg_session  # noqa: F401 (fixture)

PG_DSN = os.environ.get('ONTOS_TEST_PG_DSN')
USER = 'pat@example.com'


def _assign(db, tag_id, entity_id, entity_type='data_product'):
    TagsManager().add_tag_to_entity(
        db, entity_id=entity_id, entity_type=entity_type, tag_id=tag_id,
        assigned_value=None, user_email=USER,
    )


def _delete_case(db, monkeypatch):
    """Tag assigned to two entities; delete it; check the rows and the refresh."""
    tag = seed_default_tags(db)[0]
    db.commit()
    entity_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    for entity_id in entity_ids:
        _assign(db, tag.id, entity_id)
    db.commit()

    refreshed = []
    monkeypatch.setattr(
        TagsManager, '_refresh_tagged_search_entries',
        lambda _self, _db, affected: refreshed.extend(affected),
    )

    assert TagsManager().delete_tag(db, tag_id=tag.id, user_email=USER) is True

    assert db.query(TagDb).filter_by(id=tag.id).count() == 0
    assert db.query(EntityTagAssociationDb).filter_by(tag_id=tag.id).count() == 0
    # (entity_id, entity_type) rows of the assignments the delete removed
    assert sorted(refreshed) == sorted((e, 'data_product') for e in entity_ids)

    # Each entity that lost the tag gets a TAG_REMOVE, attributed to the deleting user,
    # committed with the delete (#1539).
    removed = db.query(ChangeLogDb).filter(ChangeLogDb.action == 'TAG_REMOVE').all()
    assert sorted((r.entity_id, r.entity_type, r.username) for r in removed) == sorted(
        (e, 'data_product', USER) for e in entity_ids
    )


def test_delete_tag_with_assignments_removes_them_sqlite(db_session, monkeypatch):
    _delete_case(db_session, monkeypatch)


@pytest.mark.skipif(not PG_DSN, reason='ONTOS_TEST_PG_DSN not set; needs a live PostgreSQL')
def test_delete_tag_with_assignments_removes_them_postgres(pg_session, monkeypatch):
    _delete_case(pg_session, monkeypatch)


def test_delete_tag_with_assignments_leaves_no_orphan_rows_on_pg_fk(pg_session, monkeypatch):
    """The FK itself: a bare delete must be refused on PostgreSQL, so the manager has to
    remove the assignments first (not rely on SQLite's missing enforcement)."""
    if not PG_DSN:
        pytest.skip('ONTOS_TEST_PG_DSN not set')
    tag = seed_default_tags(pg_session)[0]
    pg_session.commit()
    _assign(pg_session, tag.id, str(uuid.uuid4()))
    pg_session.commit()
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        pg_session.execute(text('DELETE FROM tags WHERE id = :id'), {'id': tag.id})
    pg_session.rollback()
