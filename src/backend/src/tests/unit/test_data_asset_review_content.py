"""What a reviewer sees of a function or notebook, and the notifications sent
when no workflow handles a review.

Function definitions were read from ``FunctionInfo.definition`` (the field is
``routine_definition``) and notebooks exported with a ``workspace.export_notebook``
the SDK doesn't have, so neither ever showed. The direct-notification fallbacks
called ``create_notification`` without its session and built a notification
with a field it doesn't have, so nobody was told.
"""
import asyncio
import base64
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from databricks.sdk.errors import DatabricksError
from databricks.sdk.service.catalog import FunctionInfoRoutineBody
from databricks.sdk.service.workspace import Language, ObjectType

from src.controller.data_asset_reviews_manager import DataAssetReviewManager
from src.models.data_asset_reviews import (
    AssetType,
    DataAssetReviewRequestCreate,
    DataAssetReviewRequestUpdateStatus,
    ReviewRequestStatus,
)
from src.models.notifications import Notification

SETTINGS = 'src.controller.data_asset_reviews_manager.get_settings'
TRIGGERS = 'src.common.workflow_triggers.get_trigger_registry'
NOTIFICATION_REPO_CREATE = 'src.controller.data_asset_reviews_manager.notification_repo.create'
NOW = datetime(2026, 10, 26)


def _manager(ws=None, notifications=None, db=None):
    return DataAssetReviewManager(
        db=db or MagicMock(), ws_client=ws, notifications_manager=notifications or MagicMock(),
    )


def _definition(manager, fqn, asset_type):
    with patch(SETTINGS, return_value=SimpleNamespace(APP_DEMO_MODE=False)):
        return asyncio.run(manager.get_asset_definition_with_language(fqn, asset_type))


def test_sql_function_shows_its_body_as_sql():
    ws = MagicMock()
    ws.functions.get.return_value = SimpleNamespace(
        routine_definition='SELECT x + 1', routine_body=FunctionInfoRoutineBody.SQL, external_language=None,
    )

    assert _definition(_manager(ws), 'main.s.add_one', AssetType.FUNCTION) == ('SELECT x + 1', 'sql')


def test_python_function_shows_its_body_as_python():
    ws = MagicMock()
    ws.functions.get.return_value = SimpleNamespace(
        routine_definition='return x + 1', routine_body=FunctionInfoRoutineBody.EXTERNAL, external_language='Python',
    )

    assert _definition(_manager(ws), 'main.s.add_one', AssetType.FUNCTION) == ('return x + 1', 'python')


def _export(source: bytes, file_type):
    return SimpleNamespace(content=base64.b64encode(source).decode(), file_type=file_type)


def test_notebook_is_exported_as_source_in_its_language():
    ws = MagicMock()
    ws.workspace.export.return_value = _export(b'SELECT 1', 'sql')

    assert _definition(_manager(ws), '/Users/a@x.com/nb', AssetType.NOTEBOOK) == ('SELECT 1', 'sql')
    ws.workspace.get_status.assert_not_called()


def test_notebook_of_an_unknown_file_type_shows_without_a_language():
    ws = MagicMock()
    ws.workspace.export.return_value = _export(b'print(1)', None)

    assert _definition(_manager(ws), '/Users/a@x.com/nb', AssetType.NOTEBOOK) == ('print(1)', None)


def test_view_definition_keeps_its_plain_text_api():
    ws = MagicMock()
    ws.tables.get.return_value = SimpleNamespace(view_definition='SELECT * FROM t')
    manager = _manager(ws)

    with patch(SETTINGS, return_value=SimpleNamespace(APP_DEMO_MODE=False)):
        assert asyncio.run(manager.get_asset_definition('main.s.v', AssetType.VIEW)) == 'SELECT * FROM t'


def test_workspace_path_of_a_notebook_is_reviewed_as_a_notebook():
    ws = MagicMock()
    ws.workspace.get_status.return_value = SimpleNamespace(object_type=ObjectType.NOTEBOOK, language=Language.PYTHON)

    assert _manager(ws)._determine_asset_type('/Workspace/Shared/etl') == AssetType.NOTEBOOK
    ws.tables.get.assert_not_called()


def test_workspace_path_is_a_notebook_without_a_workspace_client():
    assert _manager(ws=None)._determine_asset_type('/Workspace/Shared/etl') == AssetType.NOTEBOOK


@pytest.mark.parametrize('error', [DatabricksError('not found or forbidden'), ConnectionError('reset')])
def test_workspace_path_stays_a_notebook_when_the_lookup_fails(error):
    ws = MagicMock()
    ws.workspace.get_status.side_effect = error

    assert _manager(ws)._determine_asset_type('/Workspace/Shared/etl') == AssetType.NOTEBOOK


def test_workspace_paths_are_typed_with_the_users_client():
    manager = _manager()

    assert manager.reads_catalog(['/Users/alice@x.com/secret'])
    assert manager.reads_catalog(['main.s.t'])
    assert not manager.reads_catalog(['/Volumes/main/s/v/file.csv', 'product:p-1'])


def test_other_workspace_object_is_not_taken_for_a_table():
    ws = MagicMock()
    ws.workspace.get_status.return_value = SimpleNamespace(object_type=ObjectType.FILE, language=None)

    assert _manager(ws)._determine_asset_type('/Workspace/Shared/readme.md') == AssetType.OTHER


def _stored_review(status='queued'):
    asset = SimpleNamespace(
        id='a1', asset_fqn='main.s.t', asset_type='table', status='pending', comments=None, updated_at=NOW,
    )
    return SimpleNamespace(
        id='r1', requester_email='req@x.com', reviewer_email='rev@x.com', title=None,
        status=status, notes=None, created_at=NOW, updated_at=NOW, assets=[asset],
    )


def test_reviewer_is_notified_when_no_workflow_handles_a_new_review():
    db = MagicMock()
    manager = _manager(ws=None, db=db)
    registry = MagicMock()
    registry.on_request_review.return_value = []
    stored = _stored_review()

    with patch.object(manager._repo, 'create_with_assets', return_value=stored), \
            patch(TRIGGERS, return_value=registry), \
            patch(NOTIFICATION_REPO_CREATE) as create:
        manager.create_review_request(DataAssetReviewRequestCreate(
            requester_email='req@x.com', reviewer_email='rev@x.com', asset_fqns=['main.s.t'],
        ))

    create.assert_called_once()
    notification = create.call_args.kwargs['obj_in']
    assert isinstance(notification, Notification)
    assert notification.recipient == 'rev@x.com'
    assert create.call_args.kwargs['db'] is db
    db.begin_nested.assert_called_once()


def test_requester_is_notified_of_the_decision_when_no_workflow_handles_it():
    db = MagicMock()
    notifications = MagicMock()
    manager = _manager(ws=None, notifications=notifications, db=db)
    registry = MagicMock()
    registry.on_status_change.return_value = []
    decided = _stored_review(status=ReviewRequestStatus.APPROVED)

    with patch.object(manager._repo, 'get', return_value=_stored_review()), \
            patch.object(manager._repo, 'update_request_status', return_value=decided), \
            patch(TRIGGERS, return_value=registry), \
            patch(NOTIFICATION_REPO_CREATE) as create:
        manager.update_review_request_status(
            'r1', DataAssetReviewRequestUpdateStatus(status=ReviewRequestStatus.APPROVED),
        )

    create.assert_called_once()
    assert create.call_args.kwargs['obj_in'].recipient == 'req@x.com'
    assert create.call_args.kwargs['db'] is db
    db.begin_nested.assert_called_once()


def test_a_failed_notification_does_not_lose_the_review(db_session):
    from src.db_models.data_asset_reviews import DataAssetReviewRequestDb
    from src.db_models.notifications import NotificationDb

    manager = DataAssetReviewManager(db=db_session, ws_client=None, notifications_manager=MagicMock())
    registry = MagicMock()
    registry.on_request_review.return_value = []

    def failing_insert(db, obj_in):
        # The insert fails in the database, as a constraint violation would
        db.add(NotificationDb())
        db.flush()

    with patch(TRIGGERS, return_value=registry), \
            patch(NOTIFICATION_REPO_CREATE, side_effect=failing_insert):
        created = manager.create_review_request(DataAssetReviewRequestCreate(
            requester_email='req@x.com', reviewer_email='rev@x.com', asset_fqns=['product:p-1'],
        ), db=db_session)
    db_session.flush()

    assert db_session.get(DataAssetReviewRequestDb, created.id) is not None
