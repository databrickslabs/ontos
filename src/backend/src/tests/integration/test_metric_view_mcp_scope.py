"""An ``assets:read`` MCP token reaches the metric view tools through /api/mcp (#2107)."""
import pytest

from src.controller.mcp_tokens_manager import MCPTokensManager
from src.controller.search_manager import SearchManager
from src.db_models.mcp_tokens import MCPTokenDb
from src.tests.integration.test_mcp_keyless_route import (  # noqa: F401
    _clean_mcp_state, _rpc, mcp_client,
)
from src.tests.integration.test_metric_view_context_routes import VIEW, _make_asset


@pytest.fixture
def assets_key(db_session):
    db_session.query(MCPTokenDb).delete()
    token = MCPTokensManager(db_session).generate_token('assets-reader', ['assets:read'])
    db_session.commit()
    return token.token


def _get_metric_view(client, key, asset):
    resp = _rpc(client, 'tools/call', headers={'X-API-Key': key}, params={
        'name': 'get_metric_view', 'arguments': {'id': str(asset.id)}})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_an_assets_read_token_gets_a_view_of_a_published_product(
    mcp_client, db_session, assets_key, monkeypatch
):
    asset = _make_asset(db_session)
    monkeypatch.setattr(SearchManager, 'readable_asset_ids',
                        lambda self, *a, **k: {str(asset.id)})

    payload = _get_metric_view(mcp_client, assets_key, asset)

    assert 'error' not in payload, payload
    assert VIEW in payload['result']['content'][0]['text']


def test_an_assets_read_token_gets_nothing_of_an_unlinked_view(
    mcp_client, db_session, assets_key, monkeypatch
):
    asset = _make_asset(db_session)
    monkeypatch.setattr(SearchManager, 'readable_asset_ids', lambda self, *a, **k: set())

    payload = _get_metric_view(mcp_client, assets_key, asset)

    assert VIEW not in str(payload)
