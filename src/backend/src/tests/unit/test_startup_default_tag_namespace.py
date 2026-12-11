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
