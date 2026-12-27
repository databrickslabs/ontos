"""A slow SDK identity lookup must not block unrelated coroutine work."""
import asyncio
import time
from types import SimpleNamespace

import pytest
from starlette.requests import Request
from src.common import authorization
from src.models.users import UserInfo


@pytest.mark.asyncio
async def test_obo_lookup_keeps_event_loop_responsive(monkeypatch):
    user = UserInfo(email='reader@example.com', username='reader', user='Reader', ip=None, groups=['readers'])
    def slow_lookup(**kwargs):
        time.sleep(.2)
        return user
    monkeypatch.setattr(authorization, '_try_resolve_test_override', lambda *a, **kw: None)
    monkeypatch.setattr(authorization, 'get_obo_workspace_client', lambda *a: object())
    request = Request({'type': 'http', 'headers': [(b'x-forwarded-access-token', b'local-test')]})
    lookup = asyncio.create_task(authorization.get_user_details_from_sdk(
        request, settings=SimpleNamespace(ENV='DEPLOY', MOCK_USER_DETAILS=False),
        manager=SimpleNamespace(get_current_user=slow_lookup)))
    await asyncio.sleep(.02)
    assert not lookup.done()
    assert await lookup == user
