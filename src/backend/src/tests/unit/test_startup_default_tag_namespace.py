"""Startup commits the default tag namespace it creates (#1502 review).

The namespace helper only flushes (its request callers commit with their own work). The
startup session is its own transaction, so without a commit a fresh database loses the
namespace when the session closes, and demo SQL that looks the namespace up gets NULL.
"""
from unittest.mock import MagicMock

from src.utils.startup_tasks import ensure_default_tag_namespace


def test_the_default_namespace_is_committed_on_its_own_session():
    db = MagicMock()
    tags_manager = MagicMock()

    ensure_default_tag_namespace(db, tags_manager)

    tags_manager.get_or_create_default_namespace.assert_called_once_with(
        db, user_email='system@startup.ucapp',
    )
    db.commit.assert_called_once_with()


def test_a_product_import_commits_the_default_namespace_before_the_products(db_session):
    # Created only with a flush, the namespace would go with a failed product's rollback
    from unittest.mock import MagicMock

    from src.controller.data_products_manager import DataProductsManager
    from src.controller.tags_manager import TagsManager
    from src.db_models.tags import TagNamespaceDb

    db_session.query(TagNamespaceDb).filter(TagNamespaceDb.name == 'default').delete()
    db_session.flush()
    manager = DataProductsManager(db=db_session, notifications_manager=MagicMock(), tags_manager=TagsManager())

    manager._ensure_default_tag_namespace([('p.yaml', [{'name': 'p', 'tags': ['pii']}], None)], 'alice@example.com')
    db_session.rollback()

    assert db_session.query(TagNamespaceDb).filter(TagNamespaceDb.name == 'default').count() == 1
