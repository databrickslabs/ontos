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


def _asset_event_context(asset, entity_type, entity_id, payload):
    """A table/view/metric view event of the asset (maturity change, metric view change
    request): its id is the table's UC name (maturity) or the asset id (metric view)."""
    trigger = SimpleNamespace(entity_data=dict(payload), trigger_type='on_maturity_change')
    return StepContext(
        entity=dict(payload), entity_type=entity_type, entity_id=entity_id,
        entity_name=asset.name, user_email='alice@example.com', trigger_context=trigger,
        execution_id=str(uuid.uuid4()), workflow_id=str(uuid.uuid4()), workflow_name='wf',
        step_results={},
    )


@pytest.mark.parametrize('entity_type', ['table', 'view', 'metric_view'])
def test_an_asset_event_with_the_asset_id_tags_the_asset(db_session, asset, pii, refreshed, entity_type):
    """A maturity event fires with the UC name as its id and the asset id in the payload:
    the tag goes on the asset, where its page and search entry read it."""
    context = _asset_event_context(
        asset, entity_type, 'main.sales.orders',
        {'asset_id': str(asset.id), 'uc_table_name': 'main.sales.orders'},
    )

    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': 'yes'}).execute(context)
    assert result.passed, result.error
    db_session.commit()

    rows = db_session.query(EntityTagAssociationDb).filter_by(tag_id=pii.id).all()
    assert [(r.entity_type, r.entity_id, r.assigned_value) for r in rows] == [('asset', str(asset.id), 'yes')]
    assert refreshed == [[str(asset.id)]]
    assert context.entity['tags'] == {pii.name: 'yes'}

    result = RemoveTagStepHandler(db_session, {'key': pii.name}).execute(context)
    assert result.passed, result.error
    db_session.commit()

    assert db_session.query(EntityTagAssociationDb).filter_by(tag_id=pii.id).count() == 0
    assert refreshed == [[str(asset.id)], [str(asset.id)]]


def test_a_key_only_assign_on_an_asset_event_sees_the_asset_tag(db_session, asset, pii, refreshed):
    """The already-assigned check reads the asset's tags too: no second row, no change."""
    TagsManager().add_tag_to_entity(
        db_session, entity_id=str(asset.id), entity_type='asset', tag_id=pii.id,
        assigned_value='kept', user_email='alice@example.com', commit=False,
    )
    db_session.commit()
    refreshed.clear()
    context = _asset_event_context(asset, 'table', 'main.sales.orders', {'asset_id': str(asset.id)})

    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(context)
    assert result.passed, result.error
    db_session.commit()

    assert db_session.query(EntityTagAssociationDb).filter_by(tag_id=pii.id).count() == 1
    assert context.entity['tags'] == {pii.name: 'kept'}
    assert refreshed == []


def test_an_asset_event_records_the_asset_in_a_deferred_write(db_session, asset, pii):
    context = _asset_event_context(asset, 'view', 'main.sales.v', {'asset_id': str(asset.id)})
    context.trigger_context.trigger_type = 'before_update'

    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(context)
    assert result.passed, result.error

    deferred = result.data['deferred_tag_write']
    assert (deferred['entity_type'], deferred['entity_id']) == ('asset', str(asset.id))


@pytest.mark.parametrize('payload', [{}, {'asset_id': 'not-a-uuid'}, {'asset_id': None}])
def test_a_table_event_without_an_asset_id_keeps_its_own_entity(db_session, asset, pii, refreshed, payload):
    """A self-service table event has no asset: its tags stay under the table's UC name."""
    context = _asset_event_context(asset, 'table', 'main.sandbox.new_table', payload)

    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(context)
    assert result.passed, result.error
    db_session.commit()

    rows = db_session.query(EntityTagAssociationDb).filter_by(tag_id=pii.id).all()
    assert [(r.entity_type, r.entity_id) for r in rows] == [('table', 'main.sandbox.new_table')]
    assert refreshed == []


def test_other_entity_types_keep_their_own_entity_with_an_asset_id(db_session, asset, pii):
    """Only the asset event types move: a contract's payload naming an asset stays on the contract."""
    contract_id = str(uuid.uuid4())
    context = _asset_event_context(asset, 'data_contract', contract_id, {'asset_id': str(asset.id)})

    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(context)
    assert result.passed, result.error
    db_session.commit()

    rows = db_session.query(EntityTagAssociationDb).filter_by(tag_id=pii.id).all()
    assert [(r.entity_type, r.entity_id) for r in rows] == [('data_contract', contract_id)]


def test_an_invalid_trigger_asset_id_falls_back_to_the_context_one(db_session, asset, pii):
    context = _asset_event_context(asset, 'table', 'main.sales.orders', {'asset_id': str(asset.id)})
    context.trigger_context.entity_data = {'asset_id': 'not-a-uuid'}

    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(context)
    assert result.passed, result.error

    rows = db_session.query(EntityTagAssociationDb).filter_by(tag_id=pii.id).all()
    assert [(r.entity_type, r.entity_id) for r in rows] == [('asset', str(asset.id))]


def test_an_asset_id_of_no_stored_asset_keeps_the_event_entity(db_session, asset, pii, refreshed):
    """The asset was deleted before the step ran (a request decided later): no tag on
    an asset nobody can open; it stays under the event's entity."""
    gone = str(uuid.uuid4())
    context = _asset_event_context(asset, 'metric_view', gone, {'asset_id': gone})

    result = AssignTagStepHandler(db_session, {'key': pii.name, 'value': None}).execute(context)
    assert result.passed, result.error
    db_session.commit()

    rows = db_session.query(EntityTagAssociationDb).filter_by(tag_id=pii.id).all()
    assert [(r.entity_type, r.entity_id) for r in rows] == [('metric_view', gone)]
    assert refreshed == []


def test_a_deferred_asset_tag_write_refreshes_the_asset_entry_on_commit(db_session, asset, pii, refreshed):
    from src.common.workflow_executor import apply_deferred_tag_writes

    step = SimpleNamespace(passed=True, result_data={'deferred_tag_write': {
        'action': 'assign', 'seq': 0, 'entity_type': 'asset', 'entity_id': str(asset.id),
        'tag_id': str(pii.id), 'assigned_value': None,
    }})
    execution = SimpleNamespace(step_executions=[step])

    assert apply_deferred_tag_writes(db_session, [execution], 'alice@example.com') == 1
    assert refreshed == []
    db_session.commit()

    assert refreshed == [[str(asset.id)]]
