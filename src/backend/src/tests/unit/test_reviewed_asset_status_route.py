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
)
from src.routes.data_asset_reviews_routes import update_reviewed_asset_status


def _save(manager):
    return update_reviewed_asset_status(
        request=SimpleNamespace(client=None),
        request_id='r1',
        asset_id='a1',
        asset_update=ReviewedAssetUpdate(status=ReviewedAssetStatus.APPROVED, comments='Looks good'),
        db=MagicMock(),
        audit_manager=MagicMock(),
        audit_user=SimpleNamespace(username='rev@x.com'),
        manager=manager,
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
    manager.get_review_request.return_value = object()

    with pytest.raises(HTTPException) as raised:
        _save(manager)

    assert raised.value.status_code == 404
