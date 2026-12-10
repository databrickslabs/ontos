"""A review request is approved once every asset in it is approved (#181).

Approving the last asset moves the request to APPROVED through the same path
as a reviewer setting the status, so the status-change workflows fire.
"""
from unittest.mock import MagicMock, patch

import pytest

from src.controller.data_asset_reviews_manager import DataAssetReviewManager
from src.db_models.data_asset_reviews import DataAssetReviewRequestDb
from src.models.data_asset_reviews import (
    DataAssetReviewRequestCreate,
    DataAssetReviewRequestUpdateStatus,
    ReviewedAssetStatus,
    ReviewedAssetUpdate,
    ReviewRequestStatus,
)

TRIGGERS = 'src.common.workflow_triggers.get_trigger_registry'


@pytest.fixture
def registry():
    registry = MagicMock()
    registry.on_request_review.return_value = ['execution']
    registry.on_status_change.return_value = ['execution']
    with patch(TRIGGERS, return_value=registry):
        yield registry


def _review(db_session, fqns):
    manager = DataAssetReviewManager(db=db_session, ws_client=None, notifications_manager=MagicMock())
    created = manager.create_review_request(DataAssetReviewRequestCreate(
        requester_email='req@x.com', reviewer_email='rev@x.com', asset_fqns=fqns,
    ), db=db_session)
    return manager, created.id, [a.id for a in created.assets]


def _decide(manager, request_id, asset_id, status):
    manager.update_reviewed_asset_status(request_id, asset_id, ReviewedAssetUpdate(status=status))


def _request_status(db_session, request_id):
    status = db_session.get(DataAssetReviewRequestDb, request_id).status
    return getattr(status, 'value', status)


def test_approving_the_last_asset_approves_the_request(db_session, registry):
    manager, request_id, (first, second) = _review(db_session, ['product:p-1', 'contract:c-1'])

    _decide(manager, request_id, first, ReviewedAssetStatus.APPROVED)
    assert _request_status(db_session, request_id) == ReviewRequestStatus.QUEUED.value
    registry.on_status_change.assert_not_called()

    _decide(manager, request_id, second, ReviewedAssetStatus.APPROVED)
    assert _request_status(db_session, request_id) == ReviewRequestStatus.APPROVED.value
    change = registry.on_status_change.call_args.kwargs
    assert (change['from_status'], change['to_status']) == ('queued', 'approved')


def test_a_single_asset_review_is_approved_with_its_asset(db_session, registry):
    manager, request_id, (only,) = _review(db_session, ['product:p-1'])

    _decide(manager, request_id, only, ReviewedAssetStatus.APPROVED)

    assert _request_status(db_session, request_id) == ReviewRequestStatus.APPROVED.value


@pytest.mark.parametrize('other', [ReviewedAssetStatus.REJECTED, ReviewedAssetStatus.NEEDS_CLARIFICATION])
def test_a_request_with_an_asset_not_approved_stays_open(db_session, registry, other):
    manager, request_id, (first, second) = _review(db_session, ['product:p-1', 'contract:c-1'])

    _decide(manager, request_id, first, other)
    _decide(manager, request_id, second, ReviewedAssetStatus.APPROVED)

    assert _request_status(db_session, request_id) == ReviewRequestStatus.QUEUED.value
    registry.on_status_change.assert_not_called()


@pytest.mark.parametrize('decided', [
    ReviewRequestStatus.CANCELLED, ReviewRequestStatus.DENIED, ReviewRequestStatus.NEEDS_REVIEW,
])
def test_a_request_the_reviewer_decided_is_left_alone(db_session, registry, decided):
    manager, request_id, (only,) = _review(db_session, ['product:p-1'])
    manager.update_review_request_status(request_id, DataAssetReviewRequestUpdateStatus(status=decided))
    registry.on_status_change.reset_mock()

    _decide(manager, request_id, only, ReviewedAssetStatus.APPROVED)

    assert _request_status(db_session, request_id) == decided.value
    registry.on_status_change.assert_not_called()


def test_a_request_in_review_is_approved_with_its_last_asset(db_session, registry):
    manager, request_id, (only,) = _review(db_session, ['product:p-1'])
    manager.update_review_request_status(
        request_id, DataAssetReviewRequestUpdateStatus(status=ReviewRequestStatus.IN_REVIEW),
    )

    _decide(manager, request_id, only, ReviewedAssetStatus.APPROVED)

    assert _request_status(db_session, request_id) == ReviewRequestStatus.APPROVED.value


def test_a_failed_approval_keeps_the_asset_decision(db_session, registry):
    manager, request_id, (only,) = _review(db_session, ['product:p-1'])

    with patch.object(manager, 'update_review_request_status', side_effect=RuntimeError('workflow store down')):
        _decide(manager, request_id, only, ReviewedAssetStatus.APPROVED)
    db_session.flush()

    asset = manager.get_reviewed_asset(request_id, only)
    assert asset.status == ReviewedAssetStatus.APPROVED
    assert _request_status(db_session, request_id) == ReviewRequestStatus.QUEUED.value
