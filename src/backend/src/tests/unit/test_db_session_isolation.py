"""A row a test commits for real doesn't reach the next test.

``db_session.rollback()`` ends the fixture's transaction, so a commit after it
is written to the shared in-memory database. The root ``db_session`` fixture
counts such commits and empties the tables after the test: before, a ChangeLogDb
row of ``test_asset_delete_cleanup`` broke ``test_change_log_repository``'s
counts in a serial run. The two tests run in file order; under xdist the second
may run on another worker, and then it passes either way.
"""
from src.db_models.change_log import ChangeLogDb
from src.repositories.change_log_repository import ChangeLogRepository


def test_a_commit_after_a_rollback_writes_for_real(db_session):
    db_session.query(ChangeLogDb).count()  # the session joins the test's transaction
    db_session.rollback()  # and ends it
    db_session.add(ChangeLogDb(entity_type='asset', entity_id='leak', action='other'))
    db_session.commit()

    # Not undone by a later rollback: it is in the database
    db_session.rollback()
    assert db_session.query(ChangeLogDb).filter_by(entity_id='leak').count() == 1


def test_the_next_test_starts_on_an_empty_database(db_session):
    assert db_session.query(ChangeLogDb).count() == 0
    assert ChangeLogRepository().count(db_session) == 0
