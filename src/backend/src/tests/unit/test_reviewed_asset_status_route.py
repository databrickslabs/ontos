"""Saving a reviewed asset's decision in the review editor.

The route called the manager with ``asset_update=``, a keyword its
``update_reviewed_asset_status`` doesn't take, so every save from the editor
(tables, views, functions, notebooks, metric views) raised a ``TypeError`` and
answered 500.
"""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi import HTTPException

from src.controller.data_asset_reviews_manager import DataAssetReviewManager
from src.models.data_asset_reviews import (
    AssetType,
    ReviewedAsset,
    ReviewedAssetStatus,
    ReviewedAssetUpdate,
    ReviewRequestStatus,
)
from src.routes.data_asset_reviews_routes import update_reviewed_asset_status


def _save(manager, audit_manager=None):
    return update_reviewed_asset_status(
        request=SimpleNamespace(client=None),
        request_id='r1',
        asset_id='a1',
        asset_update=ReviewedAssetUpdate(status=ReviewedAssetStatus.APPROVED, comments='Looks good'),
        db=MagicMock(),
        audit_manager=audit_manager or MagicMock(),
        audit_user=SimpleNamespace(username='rev@x.com'),
        manager=manager,
    )


def _saved_asset():
    return ReviewedAsset(
        id='a1', asset_fqn='main.s.t', asset_type=AssetType.TABLE,
        status=ReviewedAssetStatus.APPROVED, comments='Looks good', updated_at=datetime(2026, 12, 10),
    )


def test_saving_an_asset_decision_reaches_the_manager():
    # autospec: a keyword the manager doesn't take fails as it would in the app
    manager = create_autospec(DataAssetReviewManager, instance=True)
    saved = ReviewedAsset(
        id='a1', asset_fqn='main.s.t', asset_type=AssetType.TABLE,
        status=ReviewedAssetStatus.APPROVED, comments='Looks good', updated_at=datetime(2026, 12, 10),
    )
    manager.update_reviewed_asset_status.return_value = saved

    assert _save(manager) is saved
    update = manager.update_reviewed_asset_status.call_args.kwargs['update_data']
    assert update.status == ReviewedAssetStatus.APPROVED
    assert update.comments == 'Looks good'


def test_an_unknown_asset_is_not_found():
    manager = create_autospec(DataAssetReviewManager, instance=True)
    manager.update_reviewed_asset_status.return_value = None
    manager.get_review_request.return_value = SimpleNamespace(status=ReviewRequestStatus.QUEUED)

    with pytest.raises(HTTPException) as raised:
        _save(manager)

    assert raised.value.status_code == 404


def test_the_audit_entry_records_a_request_approved_with_its_last_asset():
    manager = create_autospec(DataAssetReviewManager, instance=True)
    manager.update_reviewed_asset_status.return_value = _saved_asset()
    manager.get_review_request.side_effect = [
        SimpleNamespace(status=ReviewRequestStatus.QUEUED),
        SimpleNamespace(status=ReviewRequestStatus.APPROVED),
    ]
    audit = MagicMock()

    _save(manager, audit)

    details = audit.log_action.call_args.kwargs['details']
    assert details['request_status_change'] == {'from': 'queued', 'to': 'approved', 'automatic': True}


def test_the_audit_entry_has_no_request_change_when_the_request_stays_open():
    manager = create_autospec(DataAssetReviewManager, instance=True)
    manager.update_reviewed_asset_status.return_value = _saved_asset()
    manager.get_review_request.return_value = SimpleNamespace(status=ReviewRequestStatus.QUEUED)
    audit = MagicMock()

    _save(manager, audit)

    assert 'request_status_change' not in audit.log_action.call_args.kwargs['details']
