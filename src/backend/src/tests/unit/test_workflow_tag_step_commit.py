"""The workflow Assign Tag and Remove Tag steps flush their write and leave the commit to the run (#1502 review).

Each step used to commit on its own, so a tag write of an asset was committed without the
run, and the asset's search entry was not refreshed. Now the step flushes, and the asset's
search entry is refreshed once the run commits; a run that rolls back leaves it as it was.
"""
import uuid
from types import SimpleNamespace

import pytest

from src.common.workflow_executor import AssignTagStepHandler, RemoveTagStepHandler, StepContext
from src.controller.tags_manager import TagsManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.tags import EntityTagAssociationDb, TagDb, TagNamespaceDb


@pytest.fixture
def asset(db_session):
    asset_type = AssetTypeDb(name=f'Type {uuid.uuid4().hex[:8]}', category='data')
    db_session.add(asset_type)
    db_session.flush()
    row = AssetDb(name=f'asset_{uuid.uuid4().hex[:8]}', asset_type_id=asset_type.id, platform='databricks')
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def pii(db_session):
    namespace = TagNamespaceDb(name='default', description='Default system namespace')
    db_session.add(namespace)
    db_session.flush()
    tag = TagDb(name=f'pii_{uuid.uuid4().hex[:6]}', namespace_id=namespace.id, status='active')
    db_session.add(tag)
    db_session.flush()
    return tag


@pytest.fixture
def refreshed(monkeypatch):
    """Records the asset ids whose search entry the tag writes refresh."""
    calls = []
    monkeypatch.setattr(TagsManager, '_refresh_asset_search', lambda self, db, ids: calls.append(list(ids)))
    return calls


@pytest.fixture
def no_commit(db_session, monkeypatch):
    """A commit by the step would be a failure: the run commits, not the step."""
    def refuse():
        raise AssertionError('the tag step committed on its own')
    monkeypatch.setattr(db_session, 'commit', refuse)


def _context(asset, trigger=None):
    return StepContext(
        entity={'id': str(asset.id), 'tags': []}, entity_type='asset', entity_id=str(asset.id),
        entity_name=asset.name, user_email='alice@example.com', trigger_context=trigger,
        execution_id=str(uuid.uuid4()), workflow_id=str(uuid.uuid4()), workflow_name='wf',
        step_results={},
    )


def test_assign_step_flushes_and_refreshes_the_asset_entry_without_committing(
    db_session, asset, pii, refreshed, no_commit,
):
    handler = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None})

    result = handler.execute(_context(asset))

    assert result.passed, result.error
    assoc = db_session.query(EntityTagAssociationDb).filter_by(entity_id=str(asset.id), tag_id=pii.id).one()
    assert assoc is not None
    # Not yet: the run hasn't committed
    assert refreshed == []


def test_assign_step_refreshes_the_asset_entry_when_the_run_commits(db_session, asset, pii, refreshed):
    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(_context(asset))
    assert result.passed, result.error
    assert refreshed == []

    db_session.commit()

    assert refreshed == [[str(asset.id)]]


def test_a_run_that_rolls_back_leaves_the_asset_entry_alone(db_session, asset, pii, refreshed):
    db_session.commit()  # the fixtures' rows stay; only the run's write is rolled back
    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(_context(asset))
    assert result.passed, result.error

    db_session.rollback()
    db_session.commit()

    assert refreshed == []


def test_remove_step_flushes_and_refreshes_the_asset_entry_without_committing(
    db_session, asset, pii, refreshed, monkeypatch,
):
    TagsManager().add_tag_to_entity(
        db_session, entity_id=str(asset.id), entity_type='asset', tag_id=pii.id,
        assigned_value=None, user_email='alice@example.com', commit=False,
    )
    db_session.flush()
    refreshed.clear()
    monkeypatch.setattr(db_session, 'commit', lambda: (_ for _ in ()).throw(
        AssertionError('the tag step committed on its own')))
    handler = RemoveTagStepHandler(db_session, {'key': pii.name})

    result = handler.execute(_context(asset))

    assert result.passed, result.error
    assert db_session.query(EntityTagAssociationDb).filter_by(entity_id=str(asset.id), tag_id=pii.id).count() == 0
    assert refreshed == []
    monkeypatch.setattr(db_session, 'commit', type(db_session).commit.__get__(db_session))

    db_session.commit()

    assert refreshed == [[str(asset.id)]]


def test_a_savepoint_rolled_back_later_keeps_the_pending_refresh(db_session, asset, pii, refreshed):
    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(_context(asset))
    assert result.passed, result.error

    # A later savepoint in the same run fails and is rolled back; the run still commits
    try:
        with db_session.begin_nested():
            raise RuntimeError('a later step failed')
    except RuntimeError:
        pass
    db_session.commit()

    assert refreshed == [[str(asset.id)]]


def test_a_savepoint_released_later_waits_for_the_run_commit(db_session, asset, pii, refreshed):
    """SQLAlchemy dispatches after_commit on a savepoint release too. The rows aren't
    committed then, so the refresh waits for the run's own commit."""
    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(_context(asset))
    assert result.passed, result.error

    # A later step writes in its own savepoint, which is released
    with db_session.begin_nested():
        db_session.add(TagDb(name=f'later_{uuid.uuid4().hex[:6]}', namespace_id=pii.namespace_id, status='active'))
    assert refreshed == []

    db_session.commit()

    assert refreshed == [[str(asset.id)]]


def test_a_dataset_context_tags_the_asset(db_session, asset, pii, refreshed):
    """``dataset`` is the legacy name of an asset (merged into assets): the tag lands where
    the asset page and its search entry read it, and the entry is refreshed."""
    context = _context(asset)
    context.entity_type = 'dataset'

    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(context)
    assert result.passed, result.error
    db_session.commit()

    rows = db_session.query(EntityTagAssociationDb).filter_by(entity_id=str(asset.id), tag_id=pii.id).all()
    assert [r.entity_type for r in rows] == ['asset']
    assert refreshed == [[str(asset.id)]]

    result = RemoveTagStepHandler(db_session, {'key': pii.name}).execute(context)
    assert result.passed, result.error
    db_session.commit()

    assert db_session.query(EntityTagAssociationDb).filter_by(entity_id=str(asset.id), tag_id=pii.id).count() == 0
    assert refreshed == [[str(asset.id)], [str(asset.id)]]
