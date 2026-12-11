"""GET /api/workflows/for-trigger/{type} answers 200 null when nothing is configured (#1729).

"No active workflow declares this trigger" is a normal state for the approval
wizard (the frontend goes direct), so it must not be a 404 that the browser
logs as a failed request. Unknown trigger types still answer 400.
"""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

import src.routes.workflows_routes as workflows_routes


class _Manager:
    def __init__(self, workflow=None):
        self._workflow = workflow
        self.calls = []

    def get_workflow_by_trigger_type(self, trigger_type, entity_type=None):
        self.calls.append((trigger_type, entity_type))
        return self._workflow


@pytest.fixture
def allow_permission(monkeypatch):
    async def _allow(*args, **kwargs):
        return None

    monkeypatch.setattr(workflows_routes, "enforce_wizard_permission", _allow)


def _call(manager, trigger_type="for_approval_response"):
    return asyncio.run(
        workflows_routes.get_workflow_for_trigger(
            request=MagicMock(),
            trigger_type=trigger_type,
            entity_type=None,
            manager=manager,
            user_details=MagicMock(),
        )
    )


def test_returns_none_when_no_active_workflow_declares_trigger(allow_permission):
    manager = _Manager(workflow=None)

    result = _call(manager)

    assert result is None
    assert manager.calls == [("for_approval_response", None)]


def test_returns_workflow_when_configured(allow_permission):
    sentinel = object()
    manager = _Manager(workflow=sentinel)

    assert _call(manager) is sentinel


def test_unknown_trigger_type_is_still_400(allow_permission):
    manager = _Manager(workflow=None)

    with pytest.raises(HTTPException) as exc:
        _call(manager, trigger_type="not_a_trigger")

    assert exc.value.status_code == 400
    assert manager.calls == []
