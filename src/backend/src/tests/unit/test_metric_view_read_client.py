"""Reading a metric view follows the Schema Importer's token policy (#1853).

Without the user's token, the read uses the app's own client where
``sp_fallback_allowed`` allows it (ENV=LOCAL, OBO_ALLOW_SP_FALLBACK) and is refused
otherwise. Writes to Unity Catalog (``_user_workspace_client``) stay refused.
"""
from types import SimpleNamespace

import pytest

from src.common.api_errors import UserTokenRequiredError
from src.routes import assets_routes


def _request(token=None):
    headers = {'x-forwarded-access-token': token} if token else {}
    return SimpleNamespace(headers=headers)


@pytest.fixture
def obo(monkeypatch):
    calls = []

    def fake_obo(request, *args, **kwargs):
        calls.append(request)
        return 'client'
    monkeypatch.setattr(assets_routes, 'get_obo_workspace_client', fake_obo)
    return calls


def _settings(monkeypatch, env='PROD', fallback=False):
    monkeypatch.setattr(assets_routes, 'get_settings',
                        lambda: SimpleNamespace(ENV=env, OBO_ALLOW_SP_FALLBACK=fallback))


def test_without_the_token_a_read_is_refused_by_default(monkeypatch, obo):
    _settings(monkeypatch)
    with pytest.raises(UserTokenRequiredError):
        assets_routes._metric_view_read_client(_request())
    assert obo == []


@pytest.mark.parametrize('env,fallback', [('LOCAL', False), ('PROD', True)])
def test_without_the_token_a_read_falls_back_where_allowed(monkeypatch, obo, env, fallback):
    _settings(monkeypatch, env=env, fallback=fallback)
    assert assets_routes._metric_view_read_client(_request()) == 'client'
    assert len(obo) == 1


def test_with_the_token_the_users_client_is_used(monkeypatch, obo):
    _settings(monkeypatch)
    assert assets_routes._metric_view_read_client(_request('tok')) == 'client'


def test_writes_stay_refused_without_the_token_even_locally(monkeypatch, obo):
    _settings(monkeypatch, env='LOCAL')
    with pytest.raises(UserTokenRequiredError):
        assets_routes._user_workspace_client(_request())
    assert obo == []
